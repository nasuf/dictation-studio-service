"""AI video insights for a user: what they may see depends on their AI access (payments/entitlements.py).

Insights are generated on demand: the first user to open a video in an explanation language starts the
generation in the background, and others on that transcript version share the result. The rows fill in batch by
batch, so the client polls while the status is 'generating'. Explanations are in Chinese or English;
Traditional Chinese is converted from the Chinese ones (OpenCC), with no extra generation.
Trial users see the first TRIAL_ANALYZED_SENTENCES sentences and the overviews of the videos they unlocked.
The glossary reuses the analyzed words to explain the words in a user's missed-words notebook.
"""
import json
import logging
import re
import threading
from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from config import VISIBILITY_PUBLIC
from content import repository as content_repository
from content import tags
from content.difficulty import transcript_hash
from content.errors import ContentError
from content.transcript_versions import for_learner, learner_hashes
from insights import generator, repository, summary
from payments import entitlements

logger = logging.getLogger(__name__)

TRADITIONAL = 'zhTraditional'
# Generations started per hour across the site, so a script walking every video can't run up the bill
GENERATIONS_PER_HOUR = 60
# The fields written in the explanation language; the rest (word, lemma, ipa, reading, example) quote the video
_EXPLANATION_FIELDS = ('summary', 'topics', 'reason', 'listening_tips', 'meaning', 'translation', 'note', 'pos')


def output_language(ui_language):
    """The explanation language for an interface language: English for English, Chinese otherwise."""
    return 'en' if ui_language == 'en' else 'zh'


@lru_cache(maxsize=1)
def _to_traditional():
    import opencc
    return opencc.OpenCC('s2t').convert


def to_traditional(value, key=None):
    """A copy of an insight (overview, sentence, glossary entry) with its explanations in Traditional Chinese."""
    if isinstance(value, dict):
        return {k: to_traditional(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [to_traditional(v, key) for v in value]
    if isinstance(value, str) and key in _EXPLANATION_FIELDS:
        return _to_traditional()(value)
    return value


def _spawn(work):
    """Run work in the background (tests replace this to run it inline)."""
    threading.Thread(target=work, daemon=True, name='insight-generation').start()


def generate_claimed(claim: repository.Generation, title, transcript, language):
    """Run one claimed version, whether requested by a learner or the explicit batch job."""
    try:
        result = generator.generate(
            title, transcript, language, claim.output_language,
            on_progress=lambda overview, sentences: repository.save_progress(claim, overview, sentences))
        saved = repository.finish_generation(claim, result['model'], result['overview'], result['sentences'],
                                             result['usage'])
    except Exception:
        repository.fail_generation(claim)
        raise
    # Tags belong to the whole video. An old version or a superseded worker must not set them.
    if saved:
        current = content_repository.get_video_field(claim.channel_id, claim.video_id, 'transcript')
        if current and transcript_hash(current) == claim.transcript_hash:
            tags.tag_if_untagged(claim.channel_id, claim.video_id, title, result['overview'])
    return result


def _generate(claim, title, transcript, language):
    try:
        result = generate_claimed(claim, title, transcript, language)
        logger.info(f"Generated {claim.output_language} insights for {claim.channel_id}/{claim.video_id}: "
                    f"{result['usage']}")
    except Exception as e:
        logger.error(f"Generating {claim.output_language} insights for {claim.channel_id}/{claim.video_id} failed: "
                     f"{type(e).__name__}: {e}")


def _may_generate(email, video):
    """Public videos for anyone signed in, private ones for admins, within the hourly cap."""
    if video.get('visibility') != VISIBILITY_PUBLIC and not entitlements.is_admin(email):
        return False
    if repository.count_generations_since(timedelta(hours=1)) >= GENERATIONS_PER_HOUR:
        logger.warning("Hourly insight generation cap reached")
        return False
    return True


def _settled(insight):
    """True if a row needs no new generation: finished, still being generated, or failed a moment ago."""
    age = datetime.now(timezone.utc) - insight['updated_at']
    if insight['status'] == 'generating':
        return age < repository.STALE_GENERATION
    if insight['status'] == 'failed':
        return age < repository.RETRY_FAILED_AFTER
    return True


def _current_insight(email, channel_id, video_id, out):
    """The insight row for the learner's transcript version, starting its generation if there is none.
    None when the video can't have insights (unsupported language, no transcript, cap reached)."""
    video = content_repository.get_video(channel_id, video_id)
    if not video:
        raise ContentError("Video not found", 404)
    video = for_learner(email, channel_id, video_id, video)
    transcript_json = video.get('transcript')
    language = (content_repository.get_channel(channel_id) or {}).get('language')
    if not transcript_json or language not in generator.SUPPORTED_LANGUAGES:
        return None
    current = transcript_hash(transcript_json)
    insight = repository.get_insight(channel_id, video_id, out, current)
    if insight and _settled(insight):
        return insight
    if not _may_generate(email, video):
        return insight
    transcript = json.loads(transcript_json)
    if not transcript:
        return None
    claim = repository.claim_generation(channel_id, video_id, out, current, language)
    if claim is not None:
        title = video.get('title') or video_id
        _spawn(lambda: _generate(claim, title, transcript, language))
    # Read back: our claim, or whichever generation got there first
    return repository.get_insight(channel_id, video_id, out, current)


def get_video_insights(email, channel_id, video_id, ui_language='zh', unlock_overview=False):
    out = output_language(ui_language)
    insight = _current_insight(email, channel_id, video_id, out)
    if not insight:
        return {'status': 'unavailable'}
    if insight['status'] == 'failed':
        return {'status': 'failed'}

    full_access = entitlements.has_ai(email)
    overview_access = entitlements.overview_access(email, channel_id, video_id, unlock=unlock_overview,
                                                   full_access=full_access)
    sentences = insight['sentences']
    sentence_limit = -1 if full_access else entitlements.TRIAL_ANALYZED_SENTENCES
    if not full_access:
        sentences = sentences[:sentence_limit] + [None] * max(0, len(sentences) - sentence_limit)
    overview = insight['overview'] if overview_access['allowed'] else None
    if ui_language == TRADITIONAL:
        overview, sentences = to_traditional(overview), to_traditional(sentences)
    return {
        'status': insight['status'],
        'access': {'full': full_access, 'overview': overview_access, 'sentenceLimit': sentence_limit},
        'overview': overview,
        'sentences': sentences,
        'transcriptVersion': insight['transcript_hash'],
        'language': insight['language'],
        'outputLanguage': out,
        'generatedAt': int(insight['created_at'].timestamp() * 1000),
    }


MAX_GLOSSARY_WORDS = 1000


def _normalize(word):
    return re.sub(r"^[^\w]+|[^\w]+$", "", word).lower()


def _pick_entry(word, rows):
    """Prefer occurrences of the exact form, then the most common meaning among them."""
    exact = [r for r in rows if r['word'] == word]
    rows = exact or rows
    meaning, _ = Counter(r['entry'].get('meaning') for r in rows).most_common(1)[0]
    entry = next(r['entry'] for r in rows if r['entry'].get('meaning') == meaning)
    return {k: entry[k] for k in ('lemma', 'pos', 'ipa', 'reading', 'meaning') if entry.get(k)}


def get_glossary(email, words, ui_language='zh'):
    """Meanings for the notebook words that appear among the words analyzed in the user's explanation
    language, keyed by the word as sent. Without full AI access TRIAL_GLOSSARY_WORDS words are explained in
    all, the first ones found, and stay explained; the rest are 'locked'."""
    out = output_language(ui_language)
    requested = [(w, _normalize(w)) for w in words[:MAX_GLOSSARY_WORDS] if isinstance(w, str) and _normalize(w)]
    rows = repository.find_words(sorted({n for _, n in requested}), out) if requested else []
    versions = learner_hashes(email, {(r['channel_id'], r['video_id']) for r in rows})
    by_key = {}
    for row in rows:
        if versions.get((row['channel_id'], row['video_id'])) != row['transcript_hash']:
            continue
        by_key.setdefault(row['word'], []).append(row)
        if row['lemma'] and row['lemma'] != row['word']:
            by_key.setdefault(row['lemma'], []).append(row)

    full_access = entitlements.has_ai(email)
    limit = -1 if full_access else entitlements.TRIAL_GLOSSARY_WORDS
    if not full_access:
        found = list(dict.fromkeys(n for _, n in requested if n in by_key))
        allowed = entitlements.glossary_access(email, found)
    entries, locked = {}, []
    for original, normalized in requested:
        if normalized not in by_key or original in entries or original in locked:
            continue
        if full_access or normalized in allowed:
            entry = _pick_entry(normalized, by_key[normalized])
            entries[original] = to_traditional(entry) if ui_language == TRADITIONAL else entry
        else:
            locked.append(original)
    return {'access': {'full': full_access, 'wordLimit': limit}, 'entries': entries, 'locked': locked}


SUMMARY_KIND = 'dictation_summary'


class SummaryQuotaError(Exception):
    def __init__(self, quota):
        super().__init__("Dictation summary quota used up")
        self.quota = quota


def summarize_dictation(email, channel_id, video_id, wrong, weak_points, ui_language, mistakes=None):
    """The AI-written summary of one attempt, counting one use of the dictation-summary quota.
    Raises SummaryQuotaError when the quota is used up."""
    video = content_repository.get_video(channel_id, video_id)
    if not video:
        raise ContentError("Video not found", 404)
    quota = entitlements.ai_quota(email, SUMMARY_KIND)
    if not quota['canProceed']:
        raise SummaryQuotaError(quota)
    try:
        grade = json.loads(video.get('difficulty') or 'null')
    except json.JSONDecodeError:
        grade = None
    level = ((grade or {}).get('grade') or {}).get('level')
    mistakes = mistakes or {}
    result = summary.generate_dictation_summary(video.get('title', ''), level, wrong, weak_points, ui_language,
                                                left_out=mistakes.get('left_out'),
                                                written_wrong=mistakes.get('written_wrong'),
                                                weak_points_left_out=mistakes.get('weak_points_left_out'))
    entitlements.record_ai_usage(email, SUMMARY_KIND)
    quota = {**quota, 'used': quota['used'] + 1, 'canProceed': quota['used'] + 1 < quota['limit']}
    return {'summary': result['summary'], 'tips': result['tips'], 'encouragement': result['encouragement'],
            'quota': quota}
