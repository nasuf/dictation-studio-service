"""AI video insights for a user: what they may see depends on their AI access (payments/entitlements.py).

Insights are generated in advance by jobs/generate_insights.py and shared by all users.
Trial users see the first TRIAL_ANALYZED_SENTENCES sentences and the overviews of the videos they unlocked.
The glossary reuses the analyzed words to explain the words in a user's missed-words notebook.
"""
import json
import logging
import re
from collections import Counter

from content import repository as content_repository
from content.difficulty import transcript_hash
from content.errors import ContentError
from insights import repository, summary
from payments import entitlements

logger = logging.getLogger(__name__)


def _current_insight(channel_id, video_id):
    """The stored insight if it was generated from the video's current transcript, else None."""
    transcript_json = content_repository.get_video_field(channel_id, video_id, 'transcript')
    if transcript_json is None:
        raise ContentError("Video not found", 404)
    insight = repository.get_insight(channel_id, video_id)
    if not insight or insight['transcript_hash'] != transcript_hash(transcript_json):
        return None
    return insight


def get_video_insights(email, channel_id, video_id, unlock_overview=False):
    insight = _current_insight(channel_id, video_id)
    if not insight:
        return {'status': 'unavailable'}

    full_access = entitlements.has_ai(email)
    overview_access = entitlements.overview_access(email, channel_id, video_id, unlock=unlock_overview,
                                                   full_access=full_access)
    sentences = insight['sentences']
    sentence_limit = -1 if full_access else entitlements.TRIAL_ANALYZED_SENTENCES
    if not full_access:
        sentences = sentences[:sentence_limit] + [None] * max(0, len(sentences) - sentence_limit)
    return {
        'status': 'ready',
        'access': {'full': full_access, 'overview': overview_access, 'sentenceLimit': sentence_limit},
        'overview': insight['overview'] if overview_access['allowed'] else None,
        'sentences': sentences,
        'language': insight['language'],
        'generatedAt': int(insight['created_at'].timestamp() * 1000),
    }


MAX_GLOSSARY_WORDS = 1000


def _normalize(word):
    return re.sub(r"^[^\w]+|[^\w]+$", "", word).lower()


def _pick_entry(word, rows):
    """Prefer occurrences of the exact form, then the most common meaning among them."""
    exact = [r for r in rows if r['word'] == word]
    rows = exact or rows
    meaning, _ = Counter(r['entry'].get('meaning_zh') for r in rows).most_common(1)[0]
    entry = next(r['entry'] for r in rows if r['entry'].get('meaning_zh') == meaning)
    return {k: entry[k] for k in ('lemma', 'pos', 'ipa', 'reading', 'meaning_zh') if entry.get(k)}


def get_glossary(email, words):
    """Meanings for the notebook words that appear among the analyzed words, keyed by the word as sent.
    Without full AI access only the first TRIAL_GLOSSARY_WORDS found words are explained; the rest are 'locked'."""
    requested = [(w, _normalize(w)) for w in words[:MAX_GLOSSARY_WORDS] if isinstance(w, str) and _normalize(w)]
    rows = repository.find_words(sorted({n for _, n in requested})) if requested else []
    by_key = {}
    for row in rows:
        by_key.setdefault(row['word'], []).append(row)
        if row['lemma'] and row['lemma'] != row['word']:
            by_key.setdefault(row['lemma'], []).append(row)

    full_access = entitlements.has_ai(email)
    limit = -1 if full_access else entitlements.TRIAL_GLOSSARY_WORDS
    entries, locked = {}, []
    for original, normalized in requested:
        if normalized not in by_key or original in entries or original in locked:
            continue
        if full_access or len(entries) < limit:
            entries[original] = _pick_entry(normalized, by_key[normalized])
        else:
            locked.append(original)
    return {'access': {'full': full_access, 'wordLimit': limit}, 'entries': entries, 'locked': locked}


SUMMARY_KIND = 'dictation_summary'


class SummaryQuotaError(Exception):
    def __init__(self, quota):
        super().__init__("Dictation summary quota used up")
        self.quota = quota


def summarize_dictation(email, channel_id, video_id, wrong, weak_points, ui_language):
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
    result = summary.generate_dictation_summary(video.get('title', ''), level, wrong, weak_points, ui_language)
    entitlements.record_ai_usage(email, SUMMARY_KIND)
    quota = {**quota, 'used': quota['used'] + 1, 'canProceed': quota['used'] + 1 < quota['limit']}
    return {'summary': result['summary'], 'tips': result['tips'], 'encouragement': result['encouragement'],
            'quota': quota}
