"""AI video insights for a user: what they may see depends on their AI access (payments/entitlements.py).

Insights are generated in advance by jobs/generate_insights.py and shared by all users.
Trial users see the first TRIAL_ANALYZED_SENTENCES sentences and the overviews of the videos they unlocked.
"""
import logging

from content import repository as content_repository
from content.difficulty import transcript_hash
from content.errors import ContentError
from insights import repository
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
