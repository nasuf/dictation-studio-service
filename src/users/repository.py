"""Redis access for the users package: the user hash, plus the channel/video/attachment
keys in the resource DB that user features read or create."""
import json

from config import ATTACHMENT_PREFIX, CHANNEL_PREFIX, USER_PREFIX, VIDEO_PREFIX
from core.redis_manager import RedisManager

redis_manager = RedisManager()
redis_user_client = redis_manager.get_user_client()
redis_resource_client = redis_manager.get_resource_client()


def _user_key(email):
    return f"{USER_PREFIX}{email}"


# User hash

def get_user_data(email):
    """The raw user hash (all values are strings), {} if the user doesn't exist."""
    return redis_user_client.hgetall(_user_key(email))


def get_public_user_info(email):
    """The user hash with JSON fields decoded and the password removed."""
    info = {}
    for k, v in get_user_data(email).items():
        if k == 'password':
            continue
        try:
            info[k] = json.loads(v)
        except json.JSONDecodeError:
            info[k] = v
    return info


def set_field(email, field, value):
    redis_user_client.hset(_user_key(email), field, value)


def set_json_field(email, field, value):
    redis_user_client.hset(_user_key(email), field, json.dumps(value))


def iter_users():
    """Yield (email, raw user hash) for every user."""
    for key in redis_user_client.scan_iter(f"{USER_PREFIX}*"):
        yield key.replace(USER_PREFIX, ''), redis_user_client.hgetall(key)


# Channels and videos (resource DB)

def channel_exists(channel_id):
    return bool(redis_resource_client.exists(f"{CHANNEL_PREFIX}{channel_id}"))


def video_exists(channel_id, video_id):
    return bool(redis_resource_client.exists(f"{VIDEO_PREFIX}{channel_id}:{video_id}"))


def get_channel(channel_id):
    return redis_resource_client.hgetall(f"{CHANNEL_PREFIX}{channel_id}")


def get_video(channel_id, video_id):
    return redis_resource_client.hgetall(f"{VIDEO_PREFIX}{channel_id}:{video_id}")


def iter_channel_video_ids(channel_id):
    for key in redis_resource_client.scan_iter(f"{VIDEO_PREFIX}{channel_id}:*"):
        yield key.split(':')[-1]


def save_channel(channel_id, channel_info):
    redis_resource_client.hset(f"{CHANNEL_PREFIX}{channel_id}", mapping=channel_info)


# Feedback attachments (resource DB, stored as data URLs)

def save_attachment(attachment_id, data_url):
    redis_resource_client.set(f"{ATTACHMENT_PREFIX}{attachment_id}", data_url)


def get_attachment(attachment_id):
    return redis_resource_client.get(f"{ATTACHMENT_PREFIX}{attachment_id}")
