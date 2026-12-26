"""Redis access for the content package: channel and video hashes, the channel's video
list, transcript filters, and the user progress entries that reference videos."""
import json
from itertools import batched

from config import CHANNEL_PREFIX, TRANSCRIPT_FILTERS_PREFIX, USER_PREFIX, VIDEO_PREFIX
from core.redis_manager import RedisManager
from content.errors import ContentError

redis_manager = RedisManager()
redis_resource_client = redis_manager.get_resource_client()
redis_user_client = redis_manager.get_user_client()


def _scan(pattern):
    """Matching keys. SCAN walks every key in the database, so take big steps."""
    return redis_resource_client.scan_iter(pattern, count=1000)


def _read(keys, size, command):
    """(key, reply) for every key, `size` commands to a round trip. `command` queues one on a pipeline."""
    for batch in batched(keys, size):
        with redis_resource_client.pipeline(transaction=False) as pipe:
            for key in batch:
                command(pipe, key)
            yield from zip(batch, pipe.execute(), strict=True)


def _channel_key(channel_id):
    return f"{CHANNEL_PREFIX}{channel_id}"


def _video_key(channel_id, video_id):
    return f"{VIDEO_PREFIX}{channel_id}:{video_id}"


# Channels

def channel_exists(channel_id):
    return bool(redis_resource_client.exists(_channel_key(channel_id)))


def get_channel(channel_id):
    return redis_resource_client.hgetall(_channel_key(channel_id))


def save_channel(channel_id, channel_info):
    redis_resource_client.hset(_channel_key(channel_id), mapping=channel_info)


def iter_channels():
    """Yield (channel_id, channel hash) for every channel."""
    for key, channel in _read(_scan(f"{CHANNEL_PREFIX}*"), 100, lambda pipe, key: pipe.hgetall(key)):
        yield key.replace(CHANNEL_PREFIX, ''), channel


def _update_channel_video_list(channel_id, update):
    """Atomically read-modify-write the channel's 'videos' JSON list.

    Uses WATCH/MULTI so concurrent uploads (threads or gunicorn workers) can't overwrite each other.
    `update` gets the current list and returns the new one, or None to leave it unchanged.
    """
    channel_key = _channel_key(channel_id)

    def txn(pipe):
        videos_json = pipe.hget(channel_key, 'videos')
        try:
            videos_list = json.loads(videos_json) if videos_json else []
        except Exception:
            videos_list = []
        new_list = update(videos_list)
        if new_list is not None:
            pipe.multi()
            pipe.hset(channel_key, 'videos', json.dumps(new_list))
    redis_resource_client.transaction(txn, channel_key)


def add_video_to_channel_list(channel_id, video_id):
    _update_channel_video_list(channel_id, lambda videos: None if video_id in videos else videos + [video_id])


def remove_video_from_channel_list(channel_id, video_id):
    _update_channel_video_list(channel_id, lambda videos: [v for v in videos if v != video_id] if video_id in videos else None)


# Videos

def video_exists(channel_id, video_id):
    return bool(redis_resource_client.exists(_video_key(channel_id, video_id)))


def get_video(channel_id, video_id):
    return redis_resource_client.hgetall(_video_key(channel_id, video_id))


def get_video_field(channel_id, video_id, field):
    return redis_resource_client.hget(_video_key(channel_id, video_id), field)


def save_video(channel_id, video_id, mapping, *, create=False):
    """A public video and its channel become visible in the same Redis transaction."""
    vk, ck = _video_key(channel_id, video_id), _channel_key(channel_id)
    publish = mapping.get('visibility') == 'public'

    def txn(pipe):
        exists = pipe.exists(vk)
        if create and exists:
            raise ContentError("Video already exists", 409)
        if not create and not exists:
            raise ContentError("Video not found", 404)
        if (publish or create) and not pipe.exists(ck):
            raise ContentError("Channel not found", 404)
        make_public = publish and pipe.hget(ck, 'visibility') != 'public'
        if create:
            videos = json.loads(pipe.hget(ck, 'videos') or '[]')
        pipe.multi()
        pipe.hset(vk, mapping=mapping)
        if make_public:
            pipe.hset(ck, 'visibility', 'public')
        if create and video_id not in videos:
            pipe.hset(ck, 'videos', json.dumps([*videos, video_id]))

    redis_resource_client.transaction(txn, vk, ck)


def set_video_field(channel_id, video_id, field, value):
    redis_resource_client.hset(_video_key(channel_id, video_id), field, value)


def delete_video_field(channel_id, video_id, field):
    redis_resource_client.hdel(_video_key(channel_id, video_id), field)


def delete_video(channel_id, video_id):
    from content.transcript_versions import keys
    redis_resource_client.delete(_video_key(channel_id, video_id), *keys(channel_id, video_id))


def iter_channel_videos(channel_id):
    """Yield (video_id, video hash) for every video in the channel."""
    for key, video in _read(_scan(f"{VIDEO_PREFIX}{channel_id}:*"), 10, lambda pipe, key: pipe.hgetall(key)):
        yield key.split(':')[-1], video


def iter_video_fields(channel_ids, fields):
    """Yield (channel_id, video_id, {field: value}) for every video of the channels, absent fields left out.

    One pass over the database whatever the number of channels: reading them one by one with
    iter_channel_videos walks every key once per channel and loads every transcript.
    """
    wanted = set(channel_ids)
    keys = (key for key in _scan(f"{VIDEO_PREFIX}*") if key.split(':')[1] in wanted)
    for key, values in _read(keys, 200, lambda pipe, key: pipe.hmget(key, fields)):
        _, channel_id, video_id = key.split(':')
        yield channel_id, video_id, {f: v for f, v in zip(fields, values, strict=True) if v is not None}


def iter_all_videos():
    """Yield (channel_id, video hash) for every video. Keys are video:<channel_id>:<video_id>."""
    for key in redis_resource_client.scan_iter(f"{VIDEO_PREFIX}*"):
        yield key.split(':')[1], redis_resource_client.hgetall(key)


# Transcript filters

def get_filters(channel_id):
    filters_json = redis_resource_client.get(f"{TRANSCRIPT_FILTERS_PREFIX}{channel_id}")
    return json.loads(filters_json) if filters_json else None


def save_filters(channel_id, filters):
    redis_resource_client.set(f"{TRANSCRIPT_FILTERS_PREFIX}{channel_id}", json.dumps(filters))


# User progress (user DB)

def remove_progress_for_video(channel_id, video_id):
    """Drop the video from every user's dictation_progress. Returns the emails that changed."""
    progress_key = f"{channel_id}:{video_id}"
    changed = []
    for user_key in redis_user_client.scan_iter(f"{USER_PREFIX}*"):
        raw = redis_user_client.hget(user_key, 'dictation_progress')
        if not raw:
            continue
        dictation_progress = json.loads(raw)
        if progress_key in dictation_progress:
            del dictation_progress[progress_key]
            redis_user_client.hset(user_key, 'dictation_progress', json.dumps(dictation_progress))
            changed.append(user_key)
    return changed
