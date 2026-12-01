"""Redis access for the admin package: read-only scans of channels and videos."""
from config import CHANNEL_PREFIX, VIDEO_PREFIX
from core.redis_manager import RedisManager

redis_manager = RedisManager()
redis_resource_client = redis_manager.get_resource_client()


def count_channels():
    return sum(1 for _ in redis_resource_client.scan_iter(f"{CHANNEL_PREFIX}*"))


def count_videos():
    return sum(1 for _ in redis_resource_client.scan_iter(f"{VIDEO_PREFIX}*"))


def iter_videos():
    """Yield (key, video hash) for every video. Keys are video:<channel_id>:<video_id>."""
    for key in redis_resource_client.scan_iter(f"{VIDEO_PREFIX}*"):
        yield key, redis_resource_client.hgetall(key)


def get_channel(channel_id):
    return redis_resource_client.hgetall(f"{CHANNEL_PREFIX}{channel_id}")
