"""Read-only, bounded recommendations from measured skills and existing public subtitles."""

import json
from itertools import batched, islice, zip_longest
from statistics import median_low

from config import CHANNEL_PREFIX, VISIBILITY_PUBLIC
from content import repository as videos
from core import db
from insights import coach, semantic_skills
from users import repository as users

_MAX_CHANNELS = 24
_MAX_PER_CHANNEL = 24
_MAX_VIDEOS = 48
_MAX_LINES = 120
_LIMIT = 3


def _list(raw: str | None) -> list:
    try:
        data = json.loads(raw or '[]')
        return data if isinstance(data, list) else []
    except (TypeError, ValueError):
        return []


def _seen(email: str, sources: list[dict]) -> set[str] | None:
    raw = users.redis_user_client.hget(users._user_key(email), 'dictation_progress')
    try:
        progress = json.loads(raw or '{}')
    except (TypeError, ValueError):
        return None
    if not isinstance(progress, dict):
        return None
    seen = {s['video_id'] for s in sources}
    seen.update(key.split(':', 1)[1] for key in progress if ':' in key)
    # A clip from a second channel is still the same YouTube video.
    with db.connection() as conn:
        rows = conn.execute(
            """
            select distinct video_id from ai.coach_attempts where email=%(email)s
            union select video_id from ai.semantic_sessions where email=%(email)s
            union select video_id from ai.listening_saved where email=%(email)s
            union select video_id from ai.listening_retries where email=%(email)s
            """,
            {'email': email},
        ).fetchall()
    seen.update(r['video_id'] for r in rows)
    return seen


def _candidates(language: str, sources: list[dict], seen: set[str]) -> list[dict]:
    """Scan a few recent channels plus a bounded sample. Interleave channels to diversify the shortlist."""
    client = videos.redis_resource_client
    known = [s['channel_id'] for s in reversed(sources[-5:])]
    keys = islice(client.scan_iter(match=f'{CHANNEL_PREFIX}*'), _MAX_CHANNELS)
    channels = list(dict.fromkeys(known + [key[len(CHANNEL_PREFIX) :] for key in keys]))[:_MAX_CHANNELS]
    with client.pipeline() as pipe:
        for ch in channels:
            pipe.hmget(videos._channel_key(ch), 'visibility', 'language', 'videos', 'name', 'image_url')
        records = pipe.execute()
    lists, about = [], {}
    for ch, (visibility, lang, raw_ids, name, image) in zip(channels, records, strict=True):
        if visibility != VISIBILITY_PUBLIC or lang != language:
            continue
        ids = [
            (ch, vid)
            for vid in reversed(_list(raw_ids)[-_MAX_PER_CHANNEL:])
            if isinstance(vid, str) and vid and vid not in seen
        ]
        if ids:
            about[ch] = dict(channelName=name or '', channelImage=image or '')
            lists.append(ids)
    selected = [pair for group in zip_longest(*lists) for pair in group if pair][:_MAX_VIDEOS]
    candidates = []
    for batch in batched(selected, 8):
        with client.pipeline() as pipe:
            for ch, vid in batch:
                pipe.hmget(
                    videos._video_key(ch, vid), 'visibility', 'title', 'language', 'difficulty', 'transcript'
                )
            rows = pipe.execute()
        for (ch, vid), (visible, title, lang, difficulty, raw) in zip(batch, rows, strict=True):
            if visible != VISIBILITY_PUBLIC or (lang and lang != language) or not raw or len(raw) > 1_000_000:
                continue
            lines = [
                row
                for row in _list(raw)[:_MAX_LINES]
                if isinstance(row, dict) and isinstance(row.get('transcript'), str) and row['transcript'].strip()
            ]
            if not lines:
                continue
            candidates.append(
                dict(
                    channelId=ch,
                    **about[ch],
                    videoId=vid,
                    title=title or vid,
                    lines=lines,
                    level=coach.level_of({'difficulty': difficulty}),
                )
            )
    return candidates


def _baseline(sources: list[dict]) -> int | None:
    """A learner's recent actual material anchors a recommendation when no comparison is available."""
    with videos.redis_resource_client.pipeline() as pipe:
        for source in sources[-5:]:
            pipe.hget(videos._video_key(source['channel_id'], source['video_id']), 'difficulty')
        grades = [coach.level_of({'difficulty': raw}) for raw in pipe.execute()]
    known = [level for level in grades if level is not None]
    return median_low(known) if known else None


def _target(content: dict, mode: str, baseline: int | None) -> int | None:
    # Only compare two windows of the same difficulty. Never infer progress from saved snapshots.
    metrics = content['semantic'] if mode == 'semantic' and content.get('semantic') else content
    comparison = metrics.get('comparison') if mode != 'combined' else None
    if not comparison:
        return baseline
    level, current = comparison['level'], comparison['current']
    delta = current - comparison['previous']
    # Reports from before the margin was measured have no 'changed'
    if not comparison.get('changed', True):
        return level
    if current >= 80 and delta >= 5:
        return min(5, level + 1)
    if current < 70 and delta <= -5:
        return max(1, level - 1)
    return level


def _matches(lines: list[dict], mode: str, skill: str | None, language: str) -> bool:
    if not skill:
        return False
    if mode == 'semantic':
        return any(semantic_skills.matches(row['transcript'], skill, language) for row in lines)
    # An observed spelling near miss cannot be asserted about an unseen clip.
    return skill in coach.SKILLS and any(coach.matches(row, skill, language) for row in lines)


def recommend(email: str, report: dict, view: str) -> dict:
    """Return up to three new videos without opening an exercise, using quota or generating content."""
    content, sources = report['content'], report['sources']
    views = content.get('views') or {}
    if views and view not in views:
        return {'items': []}
    focus = views.get(view, content).get('focus') or []
    targets = [(f.get('mode') or 'words', f['key']) for f in focus[:_LIMIT]] or [(view, None)]
    seen = _seen(email, sources)
    if seen is None:
        return {'items': []}
    candidates = _candidates(report['language'], sources, seen)
    baseline = _baseline(sources)
    items = []
    used_channels = set()
    for i in range(_LIMIT):
        if not candidates:
            break
        mode, skill = targets[i % len(targets)]
        goal = _target(content, mode, baseline)
        ranked = []
        for item in candidates:
            level = item['level']
            distance = abs(level - goal) if goal and level else 1 if goal else 0
            if distance > 1:
                continue
            hit = _matches(item['lines'], mode, skill, report['language'])
            rank = (not hit, distance, item['channelId'] in used_channels, level is None, item['videoId'])
            ranked.append((rank, item, hit))
        if not ranked:
            continue
        _, item, hit = min(ranked, key=lambda r: r[0])
        items.append({k: item[k] for k in ('channelId', 'channelName', 'channelImage', 'videoId', 'title')})
        items[-1]['mode'] = mode
        if item['level']:
            items[-1]['level'] = item['level']
        if hit:
            items[-1]['skill'] = skill
        used_channels.add(item['channelId'])
        candidates = [row for row in candidates if row['videoId'] != item['videoId']]
    return {'items': items}
