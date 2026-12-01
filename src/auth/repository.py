"""Redis access for the auth package: the user hashes in the user DB."""
from config import USER_PREFIX
from core.redis_manager import RedisManager

redis_manager = RedisManager()
redis_user_client = redis_manager.get_user_client()


def _user_key(email):
    return f"{USER_PREFIX}{email}"


def user_exists(email):
    return bool(redis_user_client.exists(_user_key(email)))


def get_user(email):
    return redis_user_client.hgetall(_user_key(email))


def save_user(email, mapping):
    redis_user_client.hset(_user_key(email), mapping=mapping)


def set_user_field(email, field, value):
    redis_user_client.hset(_user_key(email), field, value)


def iter_users():
    """Yield the hash of every user."""
    for key in redis_user_client.scan_iter(f"{USER_PREFIX}*"):
        yield redis_user_client.hgetall(key)
