"""Semantic dictation for a user: retellings are stored as they come, scored by the AI in the background
BATCH at a time (insights/semantic.py), and summarized once at least half the video was retold.

The quota is per video ('semantic_dictation'): a video the user hasn't practised yet this way needs a use
left to start, and its first successful scoring counts the use. After that the video's scoring is free. Without
full AI access it takes one of the free videos instead (entitlements.Account). A summary counts as an AI
summary, like those of word-by-word dictation. The client polls the session while answers are being scored or the summary written.
"""
import hashlib
import json
import logging
import math
import threading
import time
from uuid import uuid4

from content import repository as content_repository
from content.errors import ContentError
from content.transcript_versions import for_learner
from content.difficulty import transcript_hash
from core import waffo
from insights import coach, coach_repository, moderation, semantic, semantic_repository as repository
from users import explanation_language as explanations
from insights.generator import GenerationError
from insights.summary import SummaryQuotaError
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


def _usable_answers(email, channel_id, video_id):
    """The answers without those the safety check blocked."""
    return [a for a in repository.get_answers(email, channel_id, video_id) if not a['blocked']]


def _level(video):
    try:
        grade = json.loads(video.get('difficulty') or 'null')
    except json.JSONDecodeError:
        return None
    return ((grade or {}).get('grade') or {}).get('level')


def _quotas(email, channel_id, video_id, session):
    """(the quota of videos as it stands, with whether this one may be practised: it was charged already, or a use is
    left; that of AI summaries)."""
    account = entitlements.Account(email, channel_id, video_id)
    quota = account.quota(QUOTA_KIND)
    charged = bool(session and session['charged']) or (account.trial and account.video_access()['allowed'])
    return ({**quota, 'videoUnlocked': charged, 'canProceed': charged or quota['canProceed']},
            account.quota('dictation_summary'))


def _summary_needed(total):
    return max(1, math.ceil(total * SUMMARY_FROM))


def get_session(email, channel_id, video_id, *, joint_view=False):
    """{answers: [{index, retelling, attempts, result, scoring, checking}], blocked, summary, quota, summaryQuota, total,
    summaryFrom}. blocked: the sentences whose retelling the safety check refused; they count as not answered."""
    video, sentences, _, session = _video(email, channel_id, video_id)
    answers = _checked_answers(email, channel_id, video_id, sentences) if session else []
    summary = None
    quota, summary_quota = _quotas(email, channel_id, video_id, session)
    if session and session['summary_status'] and (
            session['summary_status'] != 'ready' or session['summary_language'] in (None, explanations.for_email(email))):
        status = session['summary_status']
        if status == 'generating' and session['summary_stale']:
            status = 'failed'
        summary = {'status': status, 'content': session['summary'], 'scored': session['summary_scored']}
    return {
        'transcriptVersion': transcript_hash(video.get('transcript') or '[]'),
        'answers': [{'index': a['sentence_index'], 'retelling': a['retelling'], 'attempts': a['attempts'],
                     'result': a['result'], 'pairedScore': a['paired_score'],
                     'scoring': bool(a['scoring']) and a['result'] is None, 'checking': a['checking'],
                     **((a['paired_snapshot'] or {}) if joint_view else {})} for a in answers if not a['blocked']],
        'blocked': [a['sentence_index'] for a in answers if a['blocked']],
        'summary': summary,
        'quota': quota,
        'summaryQuota': summary_quota,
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


def shown_results(email, kind, results, reference):
    """{sentence_index: result} without the words of the model that the safety check refuses. The grades stay,
    and so do the quotes of the subtitles, which aren't the model's."""
    written = {i: {'feedback': r['feedback'], 'points': [p['text'] for p in r['points']]} for i, r in results.items()}
    allowed = moderation.screen_output(email, kind, list(written.values()), reference) if written else []
    shown = {}
    for (i, result), ok in zip(results.items(), allowed):
        if not ok:
            kept = moderation.clear_output(email, kind, written[i], reference)
            result = {**result, 'feedback': kept['feedback'],
                      'points': [p for p in result['points'] if p['text'] in kept['points']]}
        shown[i] = result
    return shown


def _grade(email, channel_id, video_id, claimed, sentences, video_language, explanation_language):
    """{sentence_index: result} from the model for the claimed answers ({} if the call failed). An answer is
    left out, so it stays without a score, when the safety check doesn't clear it. A sentence
    already scored for anyone keeps its meaning points, so the model only grades them instead of writing
    them again; the points it works out for a new sentence are stored for the next learner."""
    verdicts = moderation.screen(email, 'retelling', [c['retelling'] for c in claimed], patient=True)
    for c, verdict in zip(claimed, verdicts):
        if verdict.refused:
            repository.finish_check(email, channel_id, video_id, c['sentence_index'], c['retelling'], True)
    claimed = [c for c, verdict in zip(claimed, verdicts) if verdict.allowed]
    if not claimed:
        return {}
    moderation.record(email, 'semantic_scores', f'{channel_id}/{video_id}', [v for v in verdicts if v.allowed])
    known_points = repository.get_points(channel_id, video_id, explanation_language,
                                         {c['sentence_index']: c['original'] for c in claimed})
    try:
        graded, usage = semantic.score_retellings(_items(claimed, sentences, known_points), video_language,
                                                  explanation_language)
        results = shown_results(email, 'semantic_scores', graded, f'{channel_id}/{video_id}')
    except (GenerationError, ContentError) as e:
        logger.error(f"Semantic scoring failed for {channel_id}/{video_id}: {e}")
        return {}
    logger.info(f"Semantic scoring of {channel_id}/{video_id}: {len(results)}/{len(claimed)} scored, "
                f"{len(known_points)} with known points, usage {usage}")
    # The next learner is graded on all the points of a sentence or on none
    complete = {i: r for i, r in results.items() if len(r['points']) == len(graded[i]['points'])}
    try:
        repository.save_points(channel_id, video_id, explanation_language,
                               _new_points(claimed, known_points, complete))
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
    account = entitlements.Account(email, channel_id, video_id)
    trial, opened_now = account.trial, False
    while True:
        if claimed is None:
            if full_batches_only and repository.count_pending(email, channel_id, video_id) < BATCH:
                return True
            claimed = repository.claim_pending(email, channel_id, video_id, BATCH)
        if not claimed:
            return True
        indexes = [c['sentence_index'] for c in claimed]
        session = repository.get_session(email, channel_id, video_id)
        if not session or tried.issuperset(indexes):
            repository.complete_batch(email, channel_id, video_id, claimed, {}, None)
            return False
        token = None
        if not session['charged']:
            if trial:
                was_open = account.video_access()['allowed']
                is_open = was_open or entitlements.unlock_video(email, channel_id, video_id)
                opened_now = is_open and not was_open
                token = repository.reserve(email, channel_id, video_id) if is_open else None
            else:
                token = repository.reserve(email, channel_id, video_id, entitlements.AI_LIMITS[QUOTA_KIND][1], account.since)
            if not token:
                repository.complete_batch(email, channel_id, video_id, claimed, {}, None)
                return False
        tried.update(indexes)
        try:
            results = repository.find_scored(channel_id, video_id, explanation_language, claimed)
            to_grade = [c for c in claimed if c['sentence_index'] not in results]
            if to_grade:
                results.update(_grade(email, channel_id, video_id, to_grade, sentences, video_language, explanation_language))
            saved = repository.complete_batch(email, channel_id, video_id, claimed, results, token, explanation_language, trial=trial)
        except Exception:
            repository.complete_batch(email, channel_id, video_id, claimed, {}, token)
            if opened_now:
                entitlements.release_video(email, channel_id, video_id)
            raise
        if opened_now and not saved:
            entitlements.release_video(email, channel_id, video_id)
        opened_now = False
        observations = []
        for c in claimed:
            index = c['sentence_index']
            result = results.get(index)
            if result and index in saved:
                observations.append(dict(id='semantic:' + str(uuid4()), idx=index, mode='semantic', units=0,
                                         score=result['score'], skills=[], errors=[], impact=False,
                                         dimensions={k: result[k] for k in semantic.DIMENSIONS},
                                         meaning_points=result.get('points'), paired_score=c.get('paired_score'),
                                         review=c['attempts'] > 1))
        if observations:
            try:
                video = content_repository.get_video(channel_id, video_id)
                version = session.get('transcript_hash')
                if not version:
                    edition = for_learner(email, channel_id, video_id, video, bind=False, semantic_session=session)
                    version = transcript_hash(edition['transcript'])
                candidate = coach_repository.record(email, channel_id, video_id, version, video_language,
                                                    _level(video), observations)
                if candidate and any(c.get('paired_score') is None for c in claimed):
                    from insights import listening_reports
                    listening_reports.on_measurement(email, video_language)
            except Exception as exc:
                logger.warning("Could not record semantic measurements: %s", type(exc).__name__)
        claimed = None
        if not observations:
            return False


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


def _check_in_background(email, channel_id, video_id, index, retelling):
    """Off the request, as the check takes a second or more. One that is down is left to the scoring, which
    never sends the model a text that isn't cleared."""
    def work():
        blocked = False
        try:
            blocked = moderation.screen(email, 'retelling', [retelling])[0].refused
        except Exception as e:
            logger.error(f"Safety check crashed for {channel_id}/{video_id}: {type(e).__name__}: {e}")
        repository.finish_check(email, channel_id, video_id, index, retelling, blocked)
    _spawn(work)


def save_answer(email, channel_id, video_id, index, retelling, explanation_language, expected=None):
    """Store one retelling; its safety check follows in the background, and once BATCH are waiting they are
    scored there too. Returns the session."""
    video, sentences, video_language, session = _video(email, channel_id, video_id, expected=expected, saving=True)
    retelling = (retelling or '').strip()[:MAX_RETELLING]
    if not retelling:
        raise SemanticInputError("The retelling is empty")
    if not 0 <= index < len(sentences) or not sentences[index]:
        raise SemanticInputError("No such sentence")
    if session and session['transcript_hash'] is None:
        _checked_answers(email, channel_id, video_id, sentences)
    quota, _ = _quotas(email, channel_id, video_id, session)
    if not quota['canProceed']:
        raise SemanticQuotaError(quota)
    if repository.save_answer(email, channel_id, video_id, index, sentences[index], retelling, MAX_ATTEMPTS,
                              explanation_language, transcript_hash=transcript_hash(video['transcript']),
                              check=waffo.configured()) is None:
        raise SemanticInputError("This sentence was answered too many times")
    if repository.count_pending(email, channel_id, video_id) >= BATCH:
        _score_in_background(email, channel_id, video_id, sentences, video_language, explanation_language)
    result = get_session(email, channel_id, video_id)
    # Not when it was claimed for scoring just now: that checks it
    if any(a['index'] == index and a['checking'] for a in result['answers']):
        _check_in_background(email, channel_id, video_id, index, retelling)
    return result


def request_summary(email, channel_id, video_id, explanation_language):
    """Score what is left and write the overall summary in the background, once at least half the
    sentences were retold. A summary already written from the same scored sentences is kept."""
    video, sentences, video_language, session = _video(email, channel_id, video_id)
    answers = _checked_answers(email, channel_id, video_id, sentences) if session else []
    answers = [a for a in answers if not a['blocked']]
    if len(answers) < _summary_needed(len(sentences)):
        raise SemanticInputError("Retell at least half the sentences first")
    quota, summaries = _quotas(email, channel_id, video_id, session)
    if not quota['canProceed']:
        raise SemanticQuotaError(quota)
    unscored = any(a['result'] is None for a in answers)
    if session and not unscored and session['summary_status'] == 'ready' and (
            session['summary_scored'] == len(answers) and session['summary_language'] == explanation_language):
        return get_session(email, channel_id, video_id)
    if not summaries['canProceed']:
        raise SummaryQuotaError(summaries)
    started_at = repository.claim_summary(email, channel_id, video_id)
    if started_at is None:
        return get_session(email, channel_id, video_id)

    def work():
        try:
            # A simultaneous automatic batch may still own the final five answers. Never
            # summarize a partial set or send the same answers for a second round of grading.
            deadline = time.monotonic() + 55
            while True:
                current = _usable_answers(email, channel_id, video_id)
                if not any(a['scoring'] for a in current):
                    break
                if time.monotonic() >= deadline:
                    raise GenerationError('Waiting for scoring')
                time.sleep(1.5)
            if any(a['result'] is None for a in current):
                _score(email, channel_id, video_id, sentences, video_language, explanation_language, False)
                current = _usable_answers(email, channel_id, video_id)
            if (not current or any(not a['result'] for a in current)
                    or (repository.get_session(email, channel_id, video_id) or {}).get('summary_started_at') != started_at):
                raise GenerationError('Scoring incomplete or answers changed')
            scored = [{'index': a['sentence_index'], 'original': a['original'], 'retelling': a['retelling'],
                       'result': a['result']} for a in current]
            title = video.get('title') or ''
            inputs = [channel_id, video_id, transcript_hash(video['transcript']), explanation_language,
                      [(a['index'], a['retelling'], a['result']['score']) for a in scored]]
            fingerprint = 'semantic:' + hashlib.sha256(json.dumps(inputs).encode()).hexdigest()
            summary = coach_repository.report(email, fingerprint)
            if not summary:
                moderation.require_clear(email, 'semantic_summary', [a['retelling'] for a in scored], fingerprint,
                                         patient=True)
                summary, _ = semantic.generate_summary(title, _level(video), scored, len(sentences),
                                                        video_language, explanation_language)
                summary = moderation.clear_output(email, 'semantic_summary', summary, fingerprint, ('summary',))
            repository.save_summary(email, channel_id, video_id, started_at, summary, len(scored),
                                    explanation_language, title, fingerprint, trial=not entitlements.has_ai(email))
        except Exception as e:
            logger.error(f"Semantic summary failed for {channel_id}/{video_id}: {type(e).__name__}: {e}")
            repository.fail_summary(email, channel_id, video_id, started_at)
    _spawn(work)
    return get_session(email, channel_id, video_id)


def seen_indexes(email: str, channel: str, video: str, version: str) -> set[int]:
    from users import repository as users
    progress = json.loads(users.get_user_data(email).get('dictation_progress') or '{}')
    typed = progress.get(f'{channel}:{video}', {}).get('userInput') or {}
    saved = {int(i) for i in typed if str(i).isdigit()} if isinstance(typed, dict) else set()
    return saved | repository.word_indexes(email, channel, video, version)


def joint(email: str, channel: str, video_id: str, data: dict, language: str) -> dict:
    """Sentences retold and then written word for word before the original was shown. Uses normal semantic
    grading and its per-video meter."""
    answers, version = data.get('answers'), data.get('transcriptVersion')
    retry = data.get('retry') is True
    if not isinstance(version, str) or (not retry and (not isinstance(answers, list) or not 1 <= len(answers) <= BATCH)):
        raise SemanticInputError("Invalid joint attempt")
    video, sentences, lang, session = _video(email, channel, video_id, expected=version, saving=True)
    quota, _ = _quotas(email, channel, video_id, session)
    if not quota['canProceed']:
        raise SemanticQuotaError(quota)
    seen = seen_indexes(email, channel, video_id, version)
    if retry:
        if repository.allow_retry(email, channel, video_id):
            _score_in_background(email, channel, video_id, sentences, lang, language)
        return {**get_session(email, channel, video_id, joint_view=True), 'seen': sorted(seen)}
    if session:
        seen.update(a['sentence_index'] for a in _checked_answers(email, channel, video_id, sentences))
    assert isinstance(answers, list)
    rows, events = [], []
    for answer in answers:
        if not isinstance(answer, dict) or not isinstance(answer.get('retelling'), str):
            raise SemanticInputError("Invalid joint answer")
        event = coach.clean_events([answer.get('measurement')], sentences)[0]
        idx = event['idx']
        retelling = answer['retelling'].strip()
        if idx in seen or event['review'] or idx != answer.get('index') or not 0 < len(retelling) <= MAX_RETELLING:
            raise SemanticInputError("Invalid or previously revealed joint answer")
        seen.add(idx)
        events.append(event)
        rows.append(dict(idx=idx, original=sentences[idx], retelling=retelling, score=event['score']))
    moderation.refuse_blocked(email, 'retelling', [row['retelling'] for row in rows])
    candidate = repository.save_joint(email, channel, video_id, version, lang, coach.level_of(video),
                                      language, rows, events)
    # One sentence at a time waits for a full batch, as any retelling does
    if len(rows) > 1 or repository.count_pending(email, channel, video_id) >= BATCH:
        _score_in_background(email, channel, video_id, sentences, lang, language)
    response = {**get_session(email, channel, video_id, joint_view=True), 'seen': sorted(seen)}
    if candidate:
        from insights import listening_reports
        response['reportPending'] = listening_reports.on_measurement(email, lang)
    return response
