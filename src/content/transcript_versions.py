"""Immutable caption editions. The video hash holds the current edition for new learners.

The first pre-edit JSON string is the legacy edition for already started exercises.
A learner's ordinary inputs, retellings and insights all use one stable row sequence.
Neither publishing nor reading an old edition rewrites any progress records.
"""
import hashlib
import json
import time
from itertools import batched

from config import TRANSCRIPT_BINDINGS_PREFIX, TRANSCRIPT_HISTORY_PREFIX
from content import refinement, repository
from content.difficulty import transcript_hash
from content.errors import ContentError


def keys(channel_id: str, video_id: str) -> tuple[str, str]:
    suffix = f"{channel_id}:{video_id}"
    return TRANSCRIPT_HISTORY_PREFIX + suffix, TRANSCRIPT_BINDINGS_PREFIX + suffix


def _learner(email: str) -> str:
    return hashlib.sha256(email.encode()).hexdigest()


def _progress(email: str) -> dict:
    data = repository.redis_user_client.hget(repository.USER_PREFIX + email, 'dictation_progress')
    try:
        progress = json.loads(data or '{}')
    except ValueError as exc:
        raise ContentError("Saved exercise history unavailable", 409) from exc
    if not isinstance(progress, dict):
        raise ContentError("Saved exercise history unavailable", 409)
    return progress


def _known_edition(progress: dict, key: str, binding: str | None) -> str | None:
    """A saved exercise can recover its binding after a partial Redis restore."""
    record = progress.get(key, {})
    if not isinstance(record, dict):
        raise ContentError("Saved exercise history unavailable", 409)
    if 'transcriptVersion' not in record:
        return binding
    saved = record['transcriptVersion']
    if not isinstance(saved, str) or not saved or (binding is not None and saved != binding):
        raise ContentError("Saved transcript edition conflict", 409)
    return saved


def for_learner(email: str, channel_id: str, video_id: str, video: dict, *,
                bind: bool = True, expected: str | None = None, legacy_save: bool = False,
                semantic_session: dict | None = None) -> dict:
    """Resolve from the server's binding, never from a client-selected archive key.

    First use wins, including concurrent tabs and a publication during a load. Reading
    the glossary (bind=False) must not start a new exercise. The initial edition also
    covers old, already-open tabs submitting without an edition for the first time.
    Semantic endpoints pass their already loaded session ({} if absent) to avoid a second lookup.
    """
    raw = video.get('transcript')
    if not raw:
        if expected is not None:
            raise ContentError("Transcript unavailable", 409)
        return video
    current = transcript_hash(raw)
    history, bindings = keys(channel_id, video_id)
    client = repository.redis_resource_client
    identity = _learner(email)
    with client.pipeline() as pipe:
        first, binding = pipe.hget(history, 'first').hget(bindings, identity).execute()
    progress = _progress(email)
    record_key = f'{channel_id}:{video_id}'
    selected = _known_edition(progress, record_key, binding)
    if not selected and first and semantic_session is None:
        from insights import semantic_repository
        semantic_session = semantic_repository.get_session(email, channel_id, video_id)
    if semantic_session and semantic_session['transcript_hash'] is not None:
        saved = semantic_session['transcript_hash']
        if not saved or (selected and selected != saved):
            raise ContentError("Saved retelling belongs to a different transcript edition", 409)
        selected = saved
    if not selected:
        # A legacy session or even a zero-percent opening predates the version field.
        legacy = legacy_save or record_key in progress or semantic_session
        selected = first if first and legacy else current
    if expected is not None and selected != expected:
        raise ContentError("Transcript changed. Reopen this exercise.", 409)
    if selected != current:
        archived = client.hget(history, selected)
        if not archived or transcript_hash(archived) != selected:
            raise ContentError("Saved transcript edition unavailable", 409)
        video = {**video, 'transcript': archived}
    # Recover only after validating the archive. A concurrent tab may have bound
    # a different edition while we were reading progress or semantic history.
    if bind and not binding and not client.hsetnx(bindings, identity, selected):
        if client.hget(bindings, identity) != selected:
            raise ContentError("Transcript changed. Reopen this exercise.", 409)
    return video


def publish(channel_id: str, video_id: str, raw: str, *, previous: str, source: str,
            keep_original: bool = False, restore: bool = False, machine: bool = False,
            expected_record: dict | None = None) -> str:
    """Compare and publish one complete JSON string. Preserve all unrelated fields."""
    rows = json.loads(raw)
    if not isinstance(rows, list) or not rows:
        raise ContentError("Transcript data is required", 400)
    changed = raw != previous and rows != json.loads(previous)
    resource = repository.redis_resource_client
    vk = repository._video_key(channel_id, video_id)
    history, _ = keys(channel_id, video_id)
    new = transcript_hash(raw)
    old = transcript_hash(previous)
    if new == old and previous != raw:
        raise ContentError("Transcript identifier conflict", 409)

    def txn(pipe):
        record = pipe.hgetall(vk)
        if not record:
            raise ContentError("Video not found", 404)
        if record.get('transcript') != previous or (expected_record is not None and record != expected_record):
            raise ContentError("Transcript changed. Reload before editing.", 409)
        if machine and record.get('auto_transcript') != previous:
            raise ContentError("Manual revision exists", 409)
        prior, next_value, first = pipe.hmget(history, [old, new, 'first'])
        if (prior is not None and prior != previous) or (next_value is not None and next_value != raw):
            raise ContentError("Immutable transcript edition conflict", 409)
        if first and prior is None:
            raise ContentError("Untracked current transcript", 409)
        now = max(int(record.get('updated_at') or 0) + 1, int(time.time() * 1000))
        fields = {'transcript': raw, 'updated_at': str(now)}
        if changed:
            fields.update(refinement.changed_origin(record, source, machine), is_refined='false')
        if keep_original and 'original_transcript' not in record:
            fields['original_transcript'] = previous
        if machine:
            fields['auto_transcript'] = raw
        pipe.multi()
        pipe.hsetnx(history, 'first', old)
        pipe.hsetnx(history, old, previous)
        pipe.hsetnx(history, new, raw)
        pipe.hsetnx(history, 'meta:' + old, json.dumps({'source': 'legacy', 'time': record.get('updated_at')}))
        pipe.hsetnx(history, 'meta:' + new, json.dumps({'source': source, 'time': str(now)}))
        pipe.hset(vk, mapping=fields)
        if changed:
            pipe.hdel(vk, 'refined_at', 'difficulty')  # graded again when a list next needs it
        if restore:
            pipe.hdel(vk, 'original_transcript')

    resource.transaction(txn, vk, history)
    return new


def versions(channel_id: str, video_id: str) -> dict:
    video = repository.get_video(channel_id, video_id)
    if not video or not video.get('transcript'):
        raise ContentError("Video not found", 404)
    active = transcript_hash(video['transcript'])
    history, _ = keys(channel_id, video_id)
    data = repository.redis_resource_client.hgetall(history)
    data.setdefault(active, video['transcript'])
    editions = []
    for version, raw in data.items():
        if version == 'first' or version.startswith('meta:'):
            continue
        meta = json.loads(data.get('meta:' + version, '{}'))
        editions.append({'version': version, 'rows': len(json.loads(raw)), 'source': meta.get('source', 'legacy'),
                         'time': meta.get('time'), 'active': version == active})
    return {'current': active, 'editions': sorted(editions, key=lambda x: int(x['time'] or 0), reverse=True)}


def activate(channel_id: str, video_id: str, version: str, expected: str) -> str:
    video = repository.get_video(channel_id, video_id)
    if not video or not video.get('transcript'):
        raise ContentError("Video not found", 404)
    if not expected or transcript_hash(video['transcript']) != expected:
        raise ContentError("Transcript changed. Reload before switching.", 409)
    history, _ = keys(channel_id, video_id)
    raw = repository.redis_resource_client.hget(history, version)
    if not raw or transcript_hash(raw) != version:
        raise ContentError("Transcript version not found", 404)
    return publish(channel_id, video_id, raw, previous=video['transcript'], source='restore')


def learner_hashes(email: str, videos: set[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """Read-only version selection for glossary matches across many videos.

    Mirror for_learner(bind=False) with bounded Redis batches and at most one
    semantic history query. Omit absent or broken editions instead of falling
    back to the wrong explanation. Never create bindings from a glossary lookup.
    """
    if not videos:
        return {}
    try:
        progress = _progress(email)
    except ContentError:
        return {}
    client = repository.redis_resource_client
    identity = _learner(email)
    current, selected, unbound = {}, {}, {}
    for batch in batched(videos, 64):
        with client.pipeline() as pipe:
            for key in batch:
                history, bindings = keys(*key)
                pipe.hget(repository._video_key(*key), 'transcript').hget(history, 'first').hget(bindings, identity)
            results = batched(pipe.execute(), 3)
        for key, (raw, first, binding) in zip(batch, results, strict=True):
            if not raw:
                continue
            record_key = f'{key[0]}:{key[1]}'
            try:
                known = _known_edition(progress, record_key, binding)
            except ContentError:
                continue
            current[key] = transcript_hash(raw)
            selected[key] = known or current[key]
            if not known and first:
                if record_key in progress:
                    selected[key] = first
                unbound[key] = first

    if unbound:
        from insights import semantic_repository
        sessions = semantic_repository.session_editions(email)
        for key, first in unbound.items():
            if key in sessions:
                selected[key] = first if sessions[key] is None else sessions[key]

    archived = [key for key, version in selected.items() if version != current[key]]
    for batch in batched(archived, 64):
        with client.pipeline() as pipe:
            for key in batch:
                pipe.hget(keys(*key)[0], selected[key])
            for key, raw in zip(batch, pipe.execute(), strict=True):
                if not raw or transcript_hash(raw) != selected[key]:
                    del selected[key]
    return selected
