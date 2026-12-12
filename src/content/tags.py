"""Topic tags: 2-3 per video from one fixed list, so the all-videos view can filter by topic.

The model picks them from the video's title and AI overview (or the start of its transcript when it has
none yet), and only keys from TAGS are kept. Stored on the video hash as the JSON field 'tags'; an admin
can change them, and a video that has tags is not tagged again.
"""
import json
import logging
import os

from content import repository
from insights.generator import GenerationError, _chat

logger = logging.getLogger(__name__)

# key: what the model reads to pick it. The client has the names in each interface language.
TAGS = {
    'science_tech': 'science and technology: physics, chemistry, space, engineering, inventions, computers, the internet',
    'nature_animals': 'nature and animals: wildlife, pets, plants, oceans, the environment, the climate',
    'health_body': 'health and the body: medicine, disease, sleep, exercise, nutrition, the human body',
    'mind_brain': 'the mind and the brain: psychology, emotions, habits, behaviour, memory, mental health',
    'history_culture': 'history and culture: the past, civilisations, traditions, languages, religions',
    'society_people': 'society and relationships: family, friendship, communities, social issues, politics',
    'work_business': 'work and business: jobs, careers, companies, money, the economy',
    'education_learning': 'education and learning: school, studying, learning skills, teaching',
    'daily_life': 'everyday life: routines, home, shopping, small talk, personal stories',
    'food': 'food and drink: cooking, eating, ingredients, restaurants',
    'travel_geography': 'travel and places: countries, cities, journeys, geography',
    'arts_entertainment': 'arts and entertainment: music, film, books, games, sport, art, design',
}
MIN_TAGS, MAX_TAGS = 2, 3
FIELD = 'tags'
# Of the transcript, when there is no overview to go on
EXCERPT_CHARS = 2000

TAG_SYSTEM = f"""You sort videos for an English listening library by topic. You get a video's title and a
summary of what it says. Pick the {MIN_TAGS}-{MAX_TAGS} topics below that best describe what the video is
about, most fitting first. Pick a topic only if a viewer looking for that topic would want this video;
pick {MIN_TAGS} when only {MIN_TAGS} fit well.

Topics (key: what it covers):
""" + "\n".join(f"- {key}: {about}" for key, about in TAGS.items()) + """

Reply with a JSON object: {"tags": ["key", ...]}, using only the keys above. Do not use markdown."""


def clean(value, limit=MAX_TAGS):
    """The known keys in value, in order, without repeats, at most limit."""
    tags = []
    for tag in value if isinstance(value, list) else []:
        if isinstance(tag, str) and tag in TAGS and tag not in tags:
            tags.append(tag)
    return tags[:limit]


def stored(video):
    """The tags on a video hash, [] if it has none."""
    try:
        return clean(json.loads(video.get(FIELD) or '[]'))
    except (ValueError, TypeError):
        return []


def save(channel_id, video_id, tags):
    repository.set_video_field(channel_id, video_id, FIELD, json.dumps(clean(tags)))


def _message(title, overview, transcript):
    lines = [f"Title: {title}"]
    if overview and overview.get('summary'):
        lines.append(f"Summary: {overview['summary']}")
        if overview.get('topics'):
            lines.append(f"Keywords: {', '.join(str(t) for t in overview['topics'])}")
    else:
        text = ' '.join(item.get('transcript', '') for item in transcript or [])
        lines.append(f"Start of the subtitles: {text[:EXCERPT_CHARS]}")
    return "\n".join(lines)


def pick(title, overview=None, transcript=None, api_key=None):
    """(tags, usage) for a video: its overview ({summary, topics}) if it has one, else its transcript."""
    api_key = api_key or os.getenv('DEEPSEEK_API_KEY')
    if not api_key:
        raise GenerationError("DEEPSEEK_API_KEY is not set")
    parsed, usage = _chat(api_key, TAG_SYSTEM, _message(title, overview, transcript))
    tags = clean(parsed.get('tags'))
    if len(tags) < 1:
        raise GenerationError(f"No known tags in the reply: {parsed.get('tags')}")
    return tags, usage


def tag_if_untagged(channel_id, video_id, title, overview):
    """Tag a video that has no tags yet, from the overview just generated. Never raises: tags can wait."""
    try:
        if stored(repository.get_video(channel_id, video_id) or {}):
            return
        tags, usage = pick(title, overview)
        save(channel_id, video_id, tags)
        logger.info(f"Tagged {channel_id}/{video_id} {tags}: {usage}")
    except Exception as e:
        logger.warning(f"Tagging {channel_id}/{video_id} failed: {type(e).__name__}: {e}")
