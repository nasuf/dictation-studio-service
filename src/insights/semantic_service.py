"""Semantic dictation for a user: retellings are stored as they come, scored by the AI in the background
BATCH at a time (insights/semantic.py), and summarized once at least half the video was retold.

The quota is per video ('semantic_dictation'): a video the user hasn't practised yet this way needs a use
left to start, and its first successful scoring counts the use. After that the video's scoring and its
summaries are free. The client polls the session while answers are being scored or the summary written.
"""
import json
import logging
import math
import threading

from content import repository as content_repository
from content.errors import ContentError
from content.transcript_versions import for_learner
from content.difficulty import transcript_hash
from insights import semantic, semantic_repository as repository
from insights.generator import GenerationError
from payments import entitlements

logger = logging.getLogger(__name__)

QUOTA_KIND = 'semantic_dictation'
BATCH = 5
MAX_ATTEMPTS = 3
MAX_RETELLING = 1000
# The summary can be written once this share of the sentences was retold (as in word-by-word dictation)
SUMMARY_FROM = 0.5


class SemanticQuotaError(Exception):
    def __init__(self, quota):
        super().__init__("Semantic dictation quota used up")
        self.quota = quota


class SemanticInputError(Exception):
    pass


def _spawn(work):
    """Run work in the background (tests replace this to run it inline)."""
    threading.Thread(target=work, daemon=True, name='semantic-scoring').start()


def _video(email, channel_id, video_id, *, expected=None, saving=False):
    """(video, transcript sentences, video language, existing session)."""
    video = content_repository.get_video(channel_id, video_id)
    if not video:
        raise ContentError("Video not found", 404)
    session = repository.get_session(email, channel_id, video_id)
    video = for_learner(email, channel_id, video_id, video, expected=expected,
                        legacy_save=saving and expected is None, semantic_session=session or {})
    try:
        transcript = json.loads(video.get('transcript') or '[]')
    except json.JSONDecodeError:
        transcript = []
    sentences = [str(item.get('transcript') or '').strip() if isinstance(item, dict) else '' for item in transcript]
    language = (content_repository.get_channel(channel_id) or {}).get('language') or 'en'
    return video, sentences, language, session


def _checked_answers(email, channel_id, video_id, sentences):
    """Do not display or rescore a prior answer against an unrelated subtitle."""
    answers = repository.get_answers(email, channel_id, video_id)
    for answer in answers:
        index = answer['sentence_index']
        if not 0 <= index < len(sentences) or sentences[index] != answer['original']:
            raise ContentError("Saved retelling belongs to a different transcript edition", 409)
    return answers


def _level(video):
    try:
        grade = json.loads(video.get('difficulty') or 'null')
    except json.JSONDecodeError:
        return None
    return ((grade or {}).get('grade') or {}).get('level')


def _quota(email, session):
    """The quota as it stands, with whether this video may be practised (it was charged already, or a use is left)."""
    quota = entitlements.ai_quota(email, QUOTA_KIND)
    charged = bool(session and session['charged'])
    return {**quota, 'videoUnlocked': charged, 'canProceed': charged or quota['canProceed']}


def _summary_needed(total):
    return max(1, math.ceil(total * SUMMARY_FROM))


def get_session(email, channel_id, video_id):
    """{answers: [{index, retelling, attempts, result, scoring}], summary, quota, total, summaryFrom}."""
    video, sentences, _, session = _video(email, channel_id, video_id)
    answers = _checked_answers(email, channel_id, video_id, sentences) if session else []
    summary = None
    if session and session['summary_status']:
        status = session['summary_status']
        if status == 'generating' and session['summary_stale']:
            status = 'failed'
        summary = {'status': status, 'content': session['summary'], 'scored': session['summary_scored']}
    return {
        'transcriptVersion': transcript_hash(video.get('transcript') or '[]'),
        'answers': [{'index': a['sentence_index'], 'retelling': a['retelling'], 'attempts': a['attempts'],
                     'result': a['result'], 'scoring': bool(a['scoring']) and a['result'] is None} for a in answers],
        'summary': summary,
        'quota': _quota(email, session),
        'total': len(sentences),
        'summaryFrom': _summary_needed(len(sentences)),
        'batch': BATCH,
        'maxAttempts': MAX_ATTEMPTS,
    }


def _items(claimed, sentences, known_points):
    """The claimed answers as scoring items, with the sentence's meaning points when they are known."""
    items = []
    for c in claimed:
        index = c['sentence_index']
        item = {'i': index, 'original': c['original'], 'retelling': c['retelling'],
                'before': sentences[index - 1] if index > 0 else '',
                'after': sentences[index + 1] if index + 1 < len(sentences) else ''}
        if index in known_points:
            item['points'] = known_points[index]
        items.append(item)
    return items


def _new_points(claimed, known_points, results):
    """The meaning points the model worked out for sentences that had none stored, to share them."""
    return [(c['sentence_index'], c['original'], [p['text'] for p in results[c['sentence_index']]['points']])
            for c in claimed if c['sentence_index'] in results and c['sentence_index'] not in known_points]


def _grade(channel_id, video_id, claimed, sentences, video_language, explanation_language):
    """{sentence_index: result} from the model for the claimed answers ({} if the call failed). A sentence
    already scored for anyone keeps its meaning points, so the model only grades them instead of writing
    them again; the points it works out for a new sentence are stored for the next learner."""
    known_points = repository.get_points(channel_id, video_id, explanation_language,
                                         {c['sentence_index']: c['original'] for c in claimed})
    try:
        results, usage = semantic.score_retellings(_items(claimed, sentences, known_points), video_language,
                                                   explanation_language)
    except GenerationError as e:
        logger.error(f"Semantic scoring failed for {channel_id}/{video_id}: {e}")
        return {}
    logger.info(f"Semantic scoring of {channel_id}/{video_id}: {len(results)}/{len(claimed)} scored, "
                f"{len(known_points)} with known points, usage {usage}")
    try:
        repository.save_points(channel_id, video_id, explanation_language,
                               _new_points(claimed, known_points, results))
    except Exception as e:
        logger.error(f"Saving semantic points failed for {channel_id}/{video_id}: {type(e).__name__}: {e}")
    return results


def _score(email, channel_id, video_id, sentences, video_language, explanation_language, full_batches_only,
           claimed=None):
    """Score the unscored answers BATCH at a time (only full batches when full_batches_only), starting
    with `claimed` if given; the first success charges the video. Returns whether every batch was scored.
    A sentence the model left out of its reply is tried once more in the next batch, then left for a
    later run."""
    tried = set()
    while True:
        if claimed is None:
            if full_batches_only and repository.count_pending(email, channel_id, video_id) < BATCH:
                return True
            claimed = repository.claim_pending(email, channel_id, video_id, BATCH)
        if not claimed:
            return True
        indexes = [c['sentence_index'] for c in claimed]
        # Several videos started at once may share the last use: the first to be scored takes it
        session = repository.get_session(email, channel_id, video_id)
        if tried.issuperset(indexes) or not _quota(email, session)['canProceed']:
            repository.release(email, channel_id, video_id, indexes)
            return False
        tried.update(indexes)
        # The same retelling of the same sentence already scored (often the subtitle typed back) gets
        # that score again without a model call
        results = repository.find_scored(channel_id, video_id, explanation_language, claimed)
        to_grade = [c for c in claimed if c['sentence_index'] not in results]
        if to_grade:
            results.update(_grade(channel_id, video_id, to_grade, sentences, video_language, explanation_language))
        for c in claimed:
            if c['sentence_index'] in results:
                repository.save_result(email, channel_id, video_id, c['sentence_index'], c['retelling'],
                                       results[c['sentence_index']])
        repository.release(email, channel_id, video_id, indexes)
        claimed = None
        if not results:
            return False
        if repository.mark_charged(email, channel_id, video_id):
            entitlements.record_ai_usage(email, QUOTA_KIND)


def _score_in_background(email, channel_id, video_id, sentences, video_language, explanation_language):
    """Claim a full batch now, so the session read back shows it being scored, and score in the background."""
    claimed = repository.claim_pending(email, channel_id, video_id, BATCH)
    if not claimed:
        return

    def work():
        try:
            _score(email, channel_id, video_id, sentences, video_language, explanation_language, True, claimed)
        except Exception as e:
            logger.error(f"Semantic scoring crashed for {channel_id}/{video_id}: {type(e).__name__}: {e}")
    _spawn(work)


def save_answer(email, channel_id, video_id, index, retelling, explanation_language, expected=None):
    """Store one retelling; once BATCH are waiting they are scored in the background. Returns the session."""
    video, sentences, video_language, session = _video(email, channel_id, video_id, expected=expected, saving=True)
    retelling = (retelling or '').strip()[:MAX_RETELLING]
    if not retelling:
        raise SemanticInputError("The retelling is empty")
    if not 0 <= index < len(sentences) or not sentences[index]:
        raise SemanticInputError("No such sentence")
    if session and session['transcript_hash'] is None:
        _checked_answers(email, channel_id, video_id, sentences)
    quota = _quota(email, session)
    if not quota['canProceed']:
        raise SemanticQuotaError(quota)
    if repository.save_answer(email, channel_id, video_id, index, sentences[index], retelling, MAX_ATTEMPTS,
                              explanation_language, transcript_hash=transcript_hash(video['transcript'])) is None:
        raise SemanticInputError("This sentence was answered too many times")
    if repository.count_pending(email, channel_id, video_id) >= BATCH:
        _score_in_background(email, channel_id, video_id, sentences, video_language, explanation_language)
    return get_session(email, channel_id, video_id)


def request_summary(email, channel_id, video_id, explanation_language):
    """Score what is left and write the overall summary in the background, once at least half the
    sentences were retold. A summary already written from the same scored sentences is kept."""
    video, sentences, video_language, session = _video(email, channel_id, video_id)
    answers = _checked_answers(email, channel_id, video_id, sentences) if session else []
    if len(answers) < _summary_needed(len(sentences)):
        raise SemanticInputError("Retell at least half the sentences first")
    quota = _quota(email, session)
    if not quota['canProceed']:
        raise SemanticQuotaError(quota)
    unscored = any(a['result'] is None for a in answers)
    if not unscored and session['summary_status'] == 'ready' and session['summary_scored'] == len(answers):
        return get_session(email, channel_id, video_id)
    started_at = repository.claim_summary(email, channel_id, video_id)
    if started_at is None:
        return get_session(email, channel_id, video_id)

    def work():
        try:
            _score(email, channel_id, video_id, sentences, video_language, explanation_language, False)
            scored = [{'index': a['sentence_index'], 'original': a['original'], 'retelling': a['retelling'],
                       'result': a['result']}
                      for a in repository.get_answers(email, channel_id, video_id) if a['result']]
            if not scored:
                raise GenerationError("Nothing was scored")
            summary, _ = semantic.generate_summary(video.get('title') or '', _level(video), scored, len(sentences),
                                                   video_language, explanation_language)
            repository.save_summary(email, channel_id, video_id, started_at, summary, len(scored))
        except Exception as e:
            logger.error(f"Semantic summary failed for {channel_id}/{video_id}: {type(e).__name__}: {e}")
            repository.fail_summary(email, channel_id, video_id, started_at)
    _spawn(work)
    return get_session(email, channel_id, video_id)
