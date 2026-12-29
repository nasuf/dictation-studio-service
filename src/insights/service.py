"""AI video insights for a user: what they may see depends on their AI access (payments/entitlements.py).

Insights are generated on demand: the first user to open a video in an explanation language starts the
generation in the background, and others on that transcript version share the result. The rows fill in batch by
batch, so the client polls while the status is 'generating'. Explanations are in Chinese, English, Japanese or Korean;
Traditional Chinese is converted from the Chinese ones (OpenCC), with no extra generation.
Without full AI access only the user's free videos have them (entitlements.Account).
The glossary reuses the analyzed words to explain the words in a user's missed-words notebook.
"""
import hashlib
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
from insights import coach, coach_repository, generator, guide, moderation, repository, summary, word_contexts
from insights.listening_diagnosis import CAUSES
from payments import entitlements

logger = logging.getLogger(__name__)

TRADITIONAL = 'zhTraditional'
# Generations started per hour across the site, so a script walking every video can't run up the bill
GENERATIONS_PER_HOUR = 60
# The fields written in the explanation language; the rest (word, lemma, ipa, reading, example) quote the video
_EXPLANATION_FIELDS = ('summary', 'topics', 'reason', 'listening_tips', 'meaning', 'translation', 'note', 'pos',
                       'question', 'answer', 'tip', 'contrast')


def output_language(ui_language):
    """Database key for the explanation language. Traditional Chinese reuses the Chinese cache."""
    return ui_language if ui_language in generator.OUTPUT_LANGUAGES else 'zh'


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


def output_check(row):
    """The check of the model's output for one version of a video's insights, shared by all learners."""
    reference = '/'.join(row[key] for key in ('channel_id', 'video_id', 'output_language', 'transcript_hash'))
    return lambda items: moderation.screen_output('', 'insights', items, reference)


def generate_claimed(claim: repository.Generation, title, transcript, language):
    """Run one claimed version, whether requested by a learner or the explicit batch job."""
    try:
        result = generator.generate(
            title, transcript, language, claim.output_language,
            on_progress=lambda overview, sentences: repository.save_progress(claim, overview, sentences),
            check=output_check(claim._asdict()))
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
    return entitlements.may_generate(email)


def _settled(insight):
    """True if a row needs no new generation: finished, still being generated, or failed a moment ago."""
    age = datetime.now(timezone.utc) - insight['updated_at']
    if insight['status'] == 'generating':
        return age < repository.STALE_GENERATION
    if insight['status'] == 'failed':
        return age < repository.RETRY_FAILED_AFTER
    return True


def _current_insight(email, channel_id, video_id, out, video, cached_only):
    """The insight row for the learner's transcript version, starting its generation if there is none.
    None when the video can't have insights (unsupported language, no transcript, cap reached)."""
    transcript_json = video.get('transcript')
    language = (content_repository.get_channel(channel_id) or {}).get('language')
    if not transcript_json or language not in generator.SUPPORTED_LANGUAGES:
        return None
    current = transcript_hash(transcript_json)
    insight = repository.get_insight(channel_id, video_id, out, current)
    if insight and _settled(insight):
        return insight
    if cached_only:
        # Merely browsing the library must not trigger a paid generation or its hourly quota.
        return {'status': 'idle', 'transcript_hash': current, 'language': language,
                'sentences': [], 'overview': None}
    if not _may_generate(email, video):
        return None
    transcript = json.loads(transcript_json)
    if not transcript:
        return None
    claim = repository.claim_generation(channel_id, video_id, out, current, language)
    if claim is not None:
        entitlements.record_ai_usage(email, entitlements.GENERATION_KIND)
        title = video.get('title') or video_id
        _spawn(lambda: _generate(claim, title, transcript, language))
    # Read back: our claim, or whichever generation got there first
    return repository.get_insight(channel_id, video_id, out, current)


def get_video_insights(email, channel_id, video_id, ui_language='zh', unlock_overview=False, cached_only=False):
    out = output_language(ui_language)
    video = content_repository.get_video(channel_id, video_id)
    if not video:
        raise ContentError("Video not found", 404)
    video = for_learner(email, channel_id, video_id, video, bind=not cached_only)
    account = entitlements.Account(email, channel_id, video_id)
    full_access, access = not account.trial, account.video_access()
    # A video that isn't open to the user must not set off a paid generation
    insight = _current_insight(email, channel_id, video_id, out, video,
                               cached_only or not (access['allowed'] or unlock_overview))
    if not insight:
        return {'status': 'unavailable'}
    if unlock_overview and not access['allowed']:
        entitlements.unlock_video(email, channel_id, video_id)
        access = entitlements.Account(email, channel_id, video_id).video_access()
    shown = {'full': full_access, 'overview': access, 'sentenceLimit': -1 if access['allowed'] else 0}
    if not access['allowed']:
        return {'status': 'locked', 'access': shown, 'overview': None, 'sentences': [],
                'transcriptVersion': insight['transcript_hash'], 'language': insight['language'], 'outputLanguage': out}
    if insight['status'] == 'failed':
        return {'status': 'failed'}
    overview, sentences = insight['overview'], insight['sentences']
    if overview or any(sentences):
        rows = json.loads(video['transcript'])
        if overview:
            overview = guide.enrich(overview, rows, video, insight['language'], sentences)
        # For older editions, punctuation gives conservative sense-group boundaries for free.
        sentences = [{**item, **guide.sentence_extras(item, rows[i].get('transcript', ''))}
                     if item and i < len(rows) and not item.get('chunks') else item
                     for i, item in enumerate(sentences)]
    if ui_language == TRADITIONAL:
        overview, sentences = to_traditional(overview), to_traditional(sentences)
    return {
        'status': insight['status'],
        'access': shown,
        'overview': overview,
        'sentences': sentences,
        'transcriptVersion': insight['transcript_hash'],
        'language': insight['language'],
        'outputLanguage': out,
        'generatedAt': int(insight['created_at'].timestamp() * 1000) if insight.get('created_at') else None,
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


def get_glossary(email, words, ui_language='zh', include_contexts=False):
    """Meanings for the notebook words that appear among the words analyzed in the user's explanation
    language, keyed by the word as sent. Without full AI access FREE_GLOSSARY_WORDS words are explained in
    all, the first ones found, and stay explained; the rest are 'locked'."""
    out = output_language(ui_language)
    requested = [(w, _normalize(w)) for w in words[:MAX_GLOSSARY_WORDS] if isinstance(w, str) and _normalize(w)]
    rows = repository.find_words(sorted({n for _, n in requested}), out) if requested else []
    full_access = entitlements.has_ai(email)
    saved = (repository.saved_word_contexts(email, [w for w, _ in requested], out)
             if requested and full_access and include_contexts else [])
    versions = learner_hashes(email, {(r['channel_id'], r['video_id']) for r in rows + saved})
    by_key = {}
    for row in rows:
        if versions.get((row['channel_id'], row['video_id'])) != row['transcript_hash']:
            continue
        by_key.setdefault(row['word'], []).append(row)
        if row['lemma'] and row['lemma'] != row['word']:
            by_key.setdefault(row['lemma'], []).append(row)

    limit = -1 if full_access else entitlements.FREE_GLOSSARY_WORDS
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
    result = {'access': {'full': full_access, 'wordLimit': limit}, 'entries': entries, 'locked': locked}
    if full_access and include_contexts:
        examples = word_contexts.examples(requested, by_key, saved, versions)
        for word, sources in examples.items():
            original = next((s for s in sources if s['saved']), None)
            if original:
                # A frequent dictionary sense must not silently replace the learner's actual sense.
                entries.pop(word, None)
                if original.get('meaning'):
                    entry = {k: original[k] for k in ('meaning', 'lemma', 'ipa', 'pos', 'reading', 'contrast',
                                                     'collocation') if original.get(k)}
                    entries[word] = to_traditional(entry) if ui_language == TRADITIONAL else entry
        result['contexts'] = to_traditional(examples) if ui_language == TRADITIONAL else examples
    return result


SUMMARY_KIND = 'dictation_summary'


def _evidence(data, transcript, wrong):
    """Resolve all modern clients' quoted text against the learner's immutable edition."""
    answered, accuracy = data.get('answered'), data.get('accuracy')
    if (type(answered) is not int or not 0 <= answered <= len(transcript)
            or type(accuracy) is not int or not 0 <= accuracy <= 100 or not isinstance(data.get('skills'), dict)
            or not isinstance(data.get('correctIndexes', []), list)):
        raise ContentError("Invalid report statistics", 400)
    stats = {}
    for key, value in data['skills'].items():
        if key not in summary.WEAK_POINTS or not isinstance(value, dict):
            continue
        total, errors = value.get('total'), value.get('errors')
        if type(total) is int and type(errors) is int and 0 <= errors <= total <= answered and total:
            stats[key] = dict(total=total, errors=errors)

    seen = set()

    def original(index):
        if type(index) is not int or not 0 <= index < len(transcript) or index in seen:
            raise ContentError("Invalid report index", 400)
        seen.add(index)
        return transcript[index]['transcript'][:500]

    for w in wrong:
        w['correct'] = original(w.get('index'))
    correct = [{'index': i, 'text': original(i)} for i in data.get('correctIndexes', [])[:2]]
    if len(seen) > answered:
        raise ContentError("Invalid sample size", 400)
    result = dict(answered=answered, accuracy=accuracy, skills=stats, correct=correct)
    causes, unfinished = data.get('causes'), data.get('unfinished')
    if isinstance(causes, dict):
        result['causes'] = {key: causes[key] for key in CAUSES
                            if type(causes.get(key)) is int and 0 < causes[key] <= answered}
    if type(unfinished) is int and 0 < unfinished <= answered:
        result['unfinished'] = unfinished
    return result


def summarize_dictation(email, channel_id, video_id, wrong, weak_points, ui_language, mistakes=None,
                        data=None):
    """A cached report stays readable even if the quota has since run out."""
    data = data or {}
    video = content_repository.get_video(channel_id, video_id)
    if not video:
        raise ContentError("Video not found", 404)
    video = for_learner(email, channel_id, video_id, video, expected=data.get('transcriptVersion'), bind=False)
    raw = video.get('transcript') or '[]'
    evidence = _evidence(data, json.loads(raw), wrong) if 'answered' in data else None
    mistakes = mistakes or {}
    if not wrong or (evidence and evidence['answered'] < 2):
        return {'skipped': True, 'summary': '', 'tips': [], 'encouragement': '',
                'quota': entitlements.ai_quota(email, SUMMARY_KIND)}
    answers = str(data.get('answerId', ''))
    # The digest of all answers names the attempt. Measuring it in another way must not cost a second report.
    signature = [channel_id, video_id, transcript_hash(raw), ui_language, *(
        [answers] if re.fullmatch(r'[0-9a-f]{64}', answers) else [wrong, weak_points, mistakes, evidence, answers[:80]])]
    fingerprint = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()
    cached = coach_repository.report(email, fingerprint)
    if cached or data.get('lookupOnly') is True or (data.get('automatic') is True and not entitlements.has_ai(email)):
        return {**(cached or {}), 'cached': bool(cached), 'quota': entitlements.ai_quota(email, SUMMARY_KIND)}
    token = coach_repository.acquire(email, fingerprint)
    if not token:
        partial = coach_repository.status(email, fingerprint)
        if data.get('background') is True and partial:
            return {**partial, 'quota': entitlements.ai_quota(email, SUMMARY_KIND)}
        raise ContentError("Report in progress", 409)
    try:
        quota = entitlements.ai_quota(email, SUMMARY_KIND)
        cached = coach_repository.report(email, fingerprint)
        if cached:
            return {**cached, 'quota': quota, 'cached': True}
        if not quota['canProceed']:
            raise summary.SummaryQuotaError(quota)
        title = video.get('title', '')[:300]
        # Without evidence the "correct" sentences come from the client too
        moderation.require_clear(email, SUMMARY_KIND, [w.get(key) or '' for w in wrong for key in
                                                       (('typed',) if evidence else ('typed', 'correct'))], fingerprint)

        def write(lease):
            result = summary.generate_dictation_summary(title, coach.level_of(video), wrong, weak_points, ui_language,
                                                        evidence=evidence, **mistakes)
            content = {key: result[key] for key in ('summary', 'tips', 'encouragement', 'coaching')}
            content = moderation.clear_output(email, SUMMARY_KIND, content, fingerprint, ('summary',))
            if not coach_repository.finish(email, fingerprint, channel_id, video_id, title, ui_language, content, lease,
                                           trial=not entitlements.has_ai(email)):
                raise ContentError("Report in progress", 409)
            return content

        if data.get('background') is True:
            # Model latency cannot block a synchronous web worker or a second view of this report.
            def work(lease=token):
                try:
                    write(lease)
                except Exception as exc:
                    logger.warning("Report unavailable: %s", type(exc).__name__)
                    coach_repository.release(email, lease)
            _spawn(work)
            token = None
            return {'pending': fingerprint, 'quota': quota}
        content = write(token)
        token = None
        return {**content, 'cached': False, 'quota': {**quota, 'used': quota['used'] + 1,
                                                      'canProceed': quota['used'] + 1 < quota['limit']}}
    finally:
        if token:
            coach_repository.release(email, token)


def read_report(email: str, fingerprint: str) -> dict:
    if not re.fullmatch(r'[0-9a-f]{64}', fingerprint):
        raise ContentError('Report unavailable', 404)
    status = coach_repository.status(email, fingerprint)
    if not status:
        raise ContentError('Report unavailable', 404)
    if not status.get('pending'):
        status['quota'] = entitlements.ai_quota(email, SUMMARY_KIND)
    return status
