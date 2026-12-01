"""Redis access for payments: user plan/quota fields, verification codes and ZPAY orders."""
import json

from config import USER_PREFIX, VERIFICATION_CODE_EXPIRE_SECONDS, VERIFICATION_CODE_PREFIX
from core.redis_manager import RedisManager

ZPAY_ORDER_PREFIX = "zpay_order:"
ZPAY_USER_ORDERS_PREFIX = "user_zpay_orders:"
ZPAY_CALLBACK_LOCK_PREFIX = "zpay_callback_lock:"

# Unpaid orders are kept long enough for a late payment to still be reconciled
PENDING_ORDER_EXPIRE_SECONDS = 86400 * 2
ORDER_LOCK_SECONDS = 30

# Delete the lock only if it still holds our token
RELEASE_LOCK_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""

redis_user_client = RedisManager().get_user_client()


def _user_key(email):
    return f"{USER_PREFIX}{email}"


def _load_json(raw, default=None):
    if raw is None:
        return default
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default


# Users

def user_exists(email):
    return bool(redis_user_client.exists(_user_key(email)))


def get_user_data(email):
    """The raw user hash (all values are strings)."""
    return redis_user_client.hgetall(_user_key(email))


def get_public_user_info(email):
    """The user hash with JSON fields decoded and the password removed, or {} if missing."""
    user_info = {}
    for k, v in get_user_data(email).items():
        if k == 'password':
            continue
        try:
            user_info[k] = json.loads(v)
        except json.JSONDecodeError:
            user_info[k] = v
    return user_info


def get_plan(email):
    """The user's plan dict, or None if missing or unreadable."""
    return _load_json(redis_user_client.hget(_user_key(email), 'plan'))


def save_plan(email, plan_data):
    redis_user_client.hset(_user_key(email), 'plan', json.dumps(plan_data))


def save_plan_and_history(email, plan_data, history):
    redis_user_client.hset(_user_key(email), mapping={
        'plan': json.dumps(plan_data),
        'plan_update_history': json.dumps(history),
    })


def get_plan_history(email):
    history = _load_json(redis_user_client.hget(_user_key(email), 'plan_update_history'), [])
    return history if isinstance(history, list) else []


def save_quota(email, quota):
    redis_user_client.hset(_user_key(email), 'quota', json.dumps(quota))


def delete_quota(email):
    redis_user_client.hdel(_user_key(email), 'quota')


def iter_user_plans():
    """Yield (email, plan_json) for every user that has a plan field."""
    for key in redis_user_client.scan_iter(match=f"{USER_PREFIX}*"):
        raw = redis_user_client.hget(key, 'plan')
        if raw is not None:
            yield key[len(USER_PREFIX):], raw


# Verification codes

def save_verification_code(random_part, code_data):
    redis_user_client.setex(f"{VERIFICATION_CODE_PREFIX}{random_part}",
                            VERIFICATION_CODE_EXPIRE_SECONDS, json.dumps(code_data))


def get_verification_code(random_part):
    return _load_json(redis_user_client.get(f"{VERIFICATION_CODE_PREFIX}{random_part}"))


def delete_verification_code(random_part):
    redis_user_client.delete(f"{VERIFICATION_CODE_PREFIX}{random_part}")


def iter_verification_codes():
    """Yield (random_part, code_data) for every stored code."""
    for key in redis_user_client.scan_iter(match=f"{VERIFICATION_CODE_PREFIX}*"):
        code_data = _load_json(redis_user_client.get(key))
        if code_data:
            yield key[len(VERIFICATION_CODE_PREFIX):], code_data


# ZPAY orders

def get_order(order_id):
    """Order hash with the metadata field decoded, or {} if missing."""
    order_data = redis_user_client.hgetall(f"{ZPAY_ORDER_PREFIX}{order_id}")
    if 'metadata' in order_data:
        order_data['metadata'] = _load_json(order_data['metadata'], order_data['metadata'])
    return order_data


def save_order(order_id, order_data, paid):
    """Store every field as a string. Paid orders are payment records and never expire."""
    order_key = f"{ZPAY_ORDER_PREFIX}{order_id}"
    redis_data = {k: json.dumps(v) if isinstance(v, dict) else str(v) for k, v in order_data.items()}
    redis_user_client.hset(order_key, mapping=redis_data)
    if paid:
        redis_user_client.persist(order_key)
    else:
        redis_user_client.expire(order_key, PENDING_ORDER_EXPIRE_SECONDS)


def set_order_status(order_id, status):
    redis_user_client.hset(f"{ZPAY_ORDER_PREFIX}{order_id}", 'status', status)


def add_order_to_user(user_email, order_id):
    user_orders_key = f"{ZPAY_USER_ORDERS_PREFIX}{user_email}"
    redis_user_client.lpush(user_orders_key, order_id)
    redis_user_client.persist(user_orders_key)


def get_user_order_ids(user_email):
    return redis_user_client.lrange(f"{ZPAY_USER_ORDERS_PREFIX}{user_email}", 0, -1)


def iter_orders():
    """Yield the raw hash of every ZPAY order."""
    for key in redis_user_client.scan_iter(match=f"{ZPAY_ORDER_PREFIX}*"):
        yield redis_user_client.hgetall(key)


def acquire_order_lock(order_id, token):
    return bool(redis_user_client.set(f"{ZPAY_CALLBACK_LOCK_PREFIX}{order_id}", token,
                                      nx=True, ex=ORDER_LOCK_SECONDS))


def release_order_lock(order_id, token):
    redis_user_client.eval(RELEASE_LOCK_SCRIPT, 1, f"{ZPAY_CALLBACK_LOCK_PREFIX}{order_id}", token)
