"""Optional notebook evidence. A glossary lookup never starts a video, writes progress or calls a model."""
import json
from itertools import batched

from config import VISIBILITY_PRIVATE, VISIBILITY_PUBLIC
from content import repository as videos
from content.difficulty import transcript_hash
from content.errors import ContentError
from content.transcript_versions import for_learner, keys
from insights import guide, repository
from payments import entitlements
from users.errors import UserError


def save(email: str, words: list[str], context: dict) -> str | None:
    if not isinstance(context, dict):
        raise UserError("Invalid word context", 400)
    channel, video, version = (context.get(k) for k in ('channelId', 'videoId', 'transcriptVersion'))
    items = context.get('items')
    if not all(isinstance(s, str) and s and len(s) <= 128 and ':' not in s for s in (channel, video, version)) \
            or not isinstance(items, list) or not 0 < len(items) <= 1000:
        raise UserError("Invalid word context", 400)
    record = videos.get_video(channel, video)
    channel_info = videos.get_channel(channel) or {}
    private = record.get('visibility') != VISIBILITY_PUBLIC or channel_info.get('visibility') == VISIBILITY_PRIVATE
    if not record or (private and not entitlements.is_admin(email)):
        raise UserError("Video unavailable", 404)
    try:
        edition = for_learner(email, channel, video, record, bind=False, expected=version)
    except ContentError as exc:
        raise UserError(exc.message, exc.status) from exc
    rows = json.loads(edition['transcript'])
    validated = {}
    choices = set(words)
    for item in items:
        if not isinstance(item, dict):
            raise UserError("Invalid word context", 400)
        word, idx, typed = item.get('word'), item.get('index'), item.get('typed', '')
        if not isinstance(word, str) or word not in choices or not 0 < len(word) <= 120 \
                or type(idx) is not int or not 0 <= idx < len(rows) or not isinstance(typed, str) \
                or not guide.occurrence(rows[idx].get('transcript', ''), word):
            raise UserError("Select a word from the current sentence", 400)
        validated[word, idx] = {'word': word, 'idx': idx, 'typed': typed[:1000]}
    repository.save_word_contexts(email, channel, video, version, list(validated.values()))
    return channel_info.get('language')


def _sources(selected: set[tuple], versions: dict) -> dict:
    """Read only public sources and only versions that learner_hashes already validated."""
    sources = {}
    client = videos.redis_resource_client
    for batch in batched(selected, 32):
        with client.pipeline() as pipe:
            for key in batch:
                pipe.hmget(videos._video_key(*key), 'visibility', 'title', 'transcript')
                pipe.hget(keys(*key)[0], versions[key])
                pipe.hget(videos._channel_key(key[0]), 'visibility')
            data = batched(pipe.execute(), 3)
        for key, ((visibility, title, current), archive, channel_visibility) in zip(batch, data, strict=True):
            if visibility != VISIBILITY_PUBLIC or channel_visibility == VISIBILITY_PRIVATE or not current:
                continue
            raw = current if transcript_hash(current) == versions[key] else archive
            if raw and transcript_hash(raw) == versions[key]:
                sources[key] = title or key[1], json.loads(raw)
    return sources


def examples(requested: list[tuple], by_key: dict, saved: list[dict], versions: dict) -> dict:
    """Prefer the learner's exact occurrence and include at most two other videos for transfer practice."""
    saved_by_word, candidates, selected = {}, {}, set()
    for item in saved:
        key = item['channel_id'], item['video_id']
        if versions.get(key) == item['transcript_hash']:
            saved_by_word.setdefault(item['word'], []).append(item)
    for word, normalized in requested:
        own = saved_by_word.get(word, [])
        matches = by_key.get(normalized, [])
        seen = {(item['channel_id'], item['video_id']) for item in own}
        selected.update(seen)
        candidates[word] = [(item, True) for item in own]
        others = 0
        for row in matches:
            key = row['channel_id'], row['video_id']
            if key in seen:
                continue
            selected.add(key)
            candidates[word].append((row, False))
            seen.add(key)
            others += 1
            if others == 2:
                break
    sources = _sources(selected, versions)
    result = {}
    for word, normalized in requested:
        for item, own in candidates[word]:
            key = item['channel_id'], item['video_id']
            if key not in sources:
                continue
            title, rows = sources[key]
            idx = item['sentence_index']
            if idx >= len(rows):
                continue
            source = guide.source_line(rows, idx)
            surface = word if own else item['entry'].get('word')
            if not guide.occurrence(source['example'], surface):
                continue
            detail = {**source, 'title': title, 'channelId': key[0], 'videoId': key[1],
                      'transcriptVersion': versions[key], 'saved': own, 'word': surface}
            if own:
                detail['typed'] = item['typed']
                entry = next((row['entry'] for row in by_key.get(normalized, [])
                              if (row['channel_id'], row['video_id'], row['sentence_index']) == (*key, idx)
                              and row['word'] == normalized), None)
                if not entry and item['vocabulary']:
                    terms = guide.vocabulary(item['vocabulary'], [r.get('transcript', '') for r in rows])
                    entry = next((v for v in terms if v['index'] == idx and v['word'].lower() == normalized), None)
            else:
                entry = item['entry']
            if entry:
                detail.update({k: entry[k] for k in ('meaning', 'ipa', 'pos', 'lemma', 'reading', 'contrast',
                                                     'collocation') if guide.text(entry.get(k))})
            result.setdefault(word, []).append(detail)
    return result
