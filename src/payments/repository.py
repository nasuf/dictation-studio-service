"""Storage for payments.

Postgres (billing schema, see migrations/001_billing.sql): plans, plan history, ZPAY orders, redeem codes.
Redis: the user hash (existence, public info), the dictation quota and the short-lived order locks.

Postgres is ~230 ms away, so each function here is one statement, except grant_plan (one transaction).
"""
import json

from psycopg.types.json import Jsonb

from config import USER_PREFIX, VERIFICATION_CODE_EXPIRE_SECONDS
from core import db
from core.redis_manager import RedisManager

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

ORDER_COLUMNS = ('order_id', 'user_email', 'plan_name', 'duration', 'amount', 'pay_type', 'status',
                 'created_at', 'paid_at', 'trade_no', 'paid_source', 'payment_url', 'metadata',
                 'plan_update_result')
JSON_ORDER_COLUMNS = {'metadata', 'plan_update_result'}

redis_user_client = RedisManager().get_user_client()


def _user_key(email):
    return f"{USER_PREFIX}{email}"


# Users (Redis)

def user_exists(email):
    return bool(redis_user_client.exists(_user_key(email)))


def get_user_data(email):
    """The raw user hash (all values are strings)."""
    return redis_user_client.hgetall(_user_key(email))


def get_public_user_info(email):
    """The user hash with JSON fields decoded and the password removed, or {} if missing.
    The hash's own 'plan' field is stale; callers overlay the real plan (plans.with_plan)."""
    user_info = {}
    for k, v in get_user_data(email).items():
        if k == 'password':
            continue
        try:
            user_info[k] = json.loads(v)
        except json.JSONDecodeError:
            user_info[k] = v
    return user_info


def save_quota(email, quota):
    redis_user_client.hset(_user_key(email), 'quota', json.dumps(quota))


def delete_quota(email):
    redis_user_client.hdel(_user_key(email), 'quota')


# Plans (Postgres)

def get_plan(email):
    """The user's plan dict, or None if they never had one."""
    with db.connection() as conn:
        row = conn.execute("select plan from billing.user_plans where email = %s", (email,)).fetchone()
    return row['plan'] if row else None


def get_all_plans():
    """{email: plan} for every user with a plan."""
    with db.connection() as conn:
        return {r['email']: r['plan'] for r in conn.execute("select email, plan from billing.user_plans")}


def iter_user_plans():
    """Yield (email, plan dict) for every user that has a plan."""
    yield from get_all_plans().items()


_SAVE_PLAN_SQL = """
with saved as (
    insert into billing.user_plans (email, plan) values (%(email)s, %(plan)s)
    on conflict (email) do update set plan = excluded.plan, updated_at = now()
    returning email
)
insert into billing.plan_history (email, granted_at, days_added, order_id, code, source)
select email, %(granted_at)s, %(days_added)s, %(order_id)s, %(code)s, %(source)s from saved
"""


def _save_plan(conn, email, plan_data, history):
    conn.execute(_SAVE_PLAN_SQL, {
        'email': email, 'plan': Jsonb(plan_data),
        'granted_at': history['time'], 'days_added': history.get('days_added'),
        'order_id': history.get('order_id'), 'code': history.get('code'), 'source': history['source'],
    })


def save_plan(email, plan_data, history):
    """Replace the plan and record why. history: {time, source, days_added?, order_id?, code?}."""
    with db.connection() as conn:
        _save_plan(conn, email, plan_data, history)


def ensure_plan(email, default_plan):
    """The user's plan, created as default_plan first if they have none. One round trip."""
    with db.connection() as conn:
        return conn.execute("""
            with created as (
                insert into billing.user_plans (email, plan) values (%(email)s, %(plan)s)
                on conflict (email) do nothing
                returning plan
            )
            select plan from created
            union all
            select plan from billing.user_plans where email = %(email)s
            limit 1""", {'email': email, 'plan': Jsonb(default_plan)}).fetchone()['plan']


def grant_plan(email, compute):
    """Read-modify-write the plan with the user locked, so concurrent grants stack instead of overwriting.

    compute(current_plan or None) returns (plan_data, history). A history order_id that already granted
    a plan violates plan_history's unique constraint, so an order can never grant twice.
    """
    with db.connection() as conn, conn.transaction():
        # Separate statements: a read in the locking statement would use a snapshot from before the wait
        conn.execute("select pg_advisory_xact_lock(hashtext(%s))", (email,))
        row = conn.execute("select plan from billing.user_plans where email = %s", (email,)).fetchone()
        plan_data, history = compute(row['plan'] if row else None)
        _save_plan(conn, email, plan_data, history)
    return plan_data


def order_already_granted(order_id):
    """True if the order already granted a plan or an add-on."""
    with db.connection() as conn:
        return conn.execute("""select 1 from billing.plan_history where order_id = %(id)s
                               union all
                               select 1 from billing.entitlement_history where order_id = %(id)s""",
                            {'id': order_id}).fetchone() is not None


def plan_granted_by_order(order_id):
    with db.connection() as conn:
        return conn.execute("select 1 from billing.plan_history where order_id = %s", (order_id,)).fetchone() is not None


def entitlement_granted_by_order(order_id):
    with db.connection() as conn:
        return conn.execute("select 1 from billing.entitlement_history where order_id = %s",
                            (order_id,)).fetchone() is not None


def has_paid_ai_year(email):
    """True if the user ever got a yearly AI pack from an order (the first-year price is used up)."""
    with db.connection() as conn:
        return conn.execute("""select 1 from billing.entitlement_history
                               where email = %s and feature = 'ai' and source = 'zpay_order' and days_added >= 365""",
                            (email,)).fetchone() is not None


def get_plan_history(email):
    """The user's plan changes, oldest first, in the shape the Redis list had."""
    with db.connection() as conn:
        rows = conn.execute("""select granted_at, days_added, order_id, code, source from billing.plan_history
                               where email = %s order by id""", (email,)).fetchall()
    history = []
    for r in rows:
        record = {'time': r['granted_at'], 'days_added': r['days_added'], 'source': r['source']}
        if r['order_id']:
            record['order_id'] = r['order_id']
        if r['code']:
            record['code'] = r['code']
        history.append(record)
    return history


# Add-on entitlements and AI usage (Postgres, see migrations/004_ai_entitlements.sql)

def get_entitlement(email, feature):
    """expire_time (ms) of the user's entitlement, or None if they never had one."""
    with db.connection() as conn:
        row = conn.execute("select expire_time from billing.entitlements where email = %s and feature = %s",
                           (email, feature)).fetchone()
    return row['expire_time'] if row else None


def grant_entitlement(email, feature, days, now_ms, source, order_id=None, code=None):
    """Add `days` to the entitlement (from now if it lapsed) and record the grant; returns the new expire_time.

    One statement: concurrent upserts of the same row are serialized and each adds to the latest value.
    An order_id that already granted violates entitlement_history's unique constraint.
    """
    with db.connection() as conn:
        return conn.execute("""
            with recorded as (
                insert into billing.entitlement_history (email, feature, granted_at, days_added, order_id, code, source)
                values (%(email)s, %(feature)s, %(now)s, %(days)s, %(order_id)s, %(code)s, %(source)s)
            )
            insert into billing.entitlements as e (email, feature, expire_time)
            values (%(email)s, %(feature)s, %(now)s + %(days)s * 86400000::bigint)
            on conflict (email, feature) do update
                set expire_time = greatest(e.expire_time, %(now)s) + %(days)s * 86400000::bigint, updated_at = now()
            returning expire_time""", {'email': email, 'feature': feature, 'now': now_ms, 'days': days,
                                      'order_id': order_id, 'code': code, 'source': source}).fetchone()['expire_time']


def count_ai_usage(email, kind, since):
    """Units of `kind` the user used since the given datetime."""
    with db.connection() as conn:
        return conn.execute("""select coalesce(sum(units), 0) as used from billing.ai_usage
                               where email = %s and kind = %s and created_at >= %s""",
                            (email, kind, since)).fetchone()['used']


def record_ai_usage(email, kind, units=1):
    with db.connection() as conn:
        conn.execute("insert into billing.ai_usage (email, kind, units) values (%s, %s, %s)", (email, kind, units))


def ai_video_unlock_status(email, channel_id, video_id, since):
    """(unlocked, used) without unlocking anything."""
    with db.connection() as conn:
        row = conn.execute("""
            select exists (select 1 from billing.ai_video_unlocks
                           where email = %(email)s and channel_id = %(channel)s and video_id = %(video)s) as unlocked,
                   (select count(*) from billing.ai_video_unlocks
                    where email = %(email)s and unlocked_at >= %(since)s) as used""",
            {'email': email, 'channel': channel_id, 'video': video_id, 'since': since}).fetchone()
    return row['unlocked'], row['used']


def unlock_ai_video(email, channel_id, video_id, since, limit):
    """(unlocked, used): True if the video was already unlocked, or fewer than `limit` videos were
    unlocked since `since` and this one now is. `used` counts unlocks since `since` afterwards."""
    with db.connection() as conn, conn.transaction():
        conn.execute("select pg_advisory_xact_lock(hashtext('ai_unlock:' || %s))", (email,))
        row = conn.execute("""
            select exists (select 1 from billing.ai_video_unlocks
                           where email = %(email)s and channel_id = %(channel)s and video_id = %(video)s) as unlocked,
                   (select count(*) from billing.ai_video_unlocks
                    where email = %(email)s and unlocked_at >= %(since)s) as used""",
            {'email': email, 'channel': channel_id, 'video': video_id, 'since': since}).fetchone()
        if row['unlocked']:
            return True, row['used']
        if row['used'] >= limit:
            return False, row['used']
        conn.execute("insert into billing.ai_video_unlocks (email, channel_id, video_id) values (%s, %s, %s)",
                     (email, channel_id, video_id))
        return True, row['used'] + 1


# Redeem codes (Postgres)

def save_verification_code(random_part, code_data):
    with db.connection() as conn:
        conn.execute("""insert into billing.redeem_codes (code_part, duration, days, created_ts, expires_at)
                        values (%s, %s, %s, %s, now() + make_interval(secs => %s))""",
                     (random_part, code_data['duration'], code_data['days'], code_data['timestamp'],
                      VERIFICATION_CODE_EXPIRE_SECONDS))


def _code_data(row):
    return {'timestamp': row['created_ts'], 'duration': row['duration'], 'days': row['days']}


def get_verification_code(random_part):
    """{timestamp, duration, days} of an unexpired code, else None."""
    with db.connection() as conn:
        row = conn.execute("""select duration, days, created_ts from billing.redeem_codes
                              where code_part = %s and expires_at > now()""", (random_part,)).fetchone()
    return _code_data(row) if row else None


def claim_verification_code(random_part):
    """Delete an unexpired code and return its data, or None if it's gone. Only one caller can win."""
    with db.connection() as conn:
        row = conn.execute("""delete from billing.redeem_codes where code_part = %s and expires_at > now()
                              returning duration, days, created_ts""", (random_part,)).fetchone()
    return _code_data(row) if row else None


def restore_verification_code(random_part, code_data):
    """Put back a claimed code whose redemption failed (it keeps the usual lifetime)."""
    save_verification_code(random_part, code_data)


def iter_verification_codes():
    """Yield (random_part, code_data) for every unexpired code."""
    with db.connection() as conn:
        rows = conn.execute("""select code_part, duration, days, created_ts from billing.redeem_codes
                               where expires_at > now() order by created_ts""").fetchall()
    for row in rows:
        yield row['code_part'], _code_data(row)


# ZPAY orders (Postgres)

def _order_dict(row):
    """The order with unset columns left out, like the Redis hash it replaces."""
    return {k: v for k, v in row.items() if v is not None} if row else {}


def get_order(order_id):
    """The order, or {} if missing."""
    with db.connection() as conn:
        row = conn.execute("select * from billing.zpay_orders where order_id = %s", (order_id,)).fetchone()
    if row:
        row.pop('updated_at', None)
    return _order_dict(row)


def save_order(order_id, order_data):
    """Insert or update the order; keys outside ORDER_COLUMNS are ignored."""
    values = {c: order_data.get(c) for c in ORDER_COLUMNS}
    values['order_id'] = order_id
    for c in JSON_ORDER_COLUMNS:
        if values[c] is not None:
            values[c] = Jsonb(values[c])
    if values['duration'] is not None:
        values['duration'] = int(values['duration'])
    if values['amount'] is not None:
        values['amount'] = str(values['amount'])

    columns = ', '.join(ORDER_COLUMNS)
    placeholders = ', '.join(f'%({c})s' for c in ORDER_COLUMNS)
    updates = ', '.join(f'{c} = excluded.{c}' for c in ORDER_COLUMNS if c != 'order_id')
    with db.connection() as conn:
        conn.execute(f"""insert into billing.zpay_orders ({columns}) values ({placeholders})
                         on conflict (order_id) do update set {updates}, updated_at = now()""", values)


def expire_order_if_pending(order_id):
    with db.connection() as conn:
        conn.execute("""update billing.zpay_orders set status = 'expired', updated_at = now()
                        where order_id = %s and status = 'pending'""", (order_id,))


def mark_order_failed_if_pending(order_id):
    """Never downgrade an order that is already paid."""
    with db.connection() as conn:
        conn.execute("""update billing.zpay_orders set status = 'failed', updated_at = now()
                        where order_id = %s and status = 'pending'""", (order_id,))


def list_user_orders(user_email):
    """The user's orders, newest first."""
    with db.connection() as conn:
        rows = conn.execute("""select order_id, status, plan_name, duration, amount, pay_type, created_at, paid_at
                               from billing.zpay_orders where user_email = %s
                               order by created_at desc""", (user_email,)).fetchall()
    return rows


def iter_pending_orders():
    """Yield every pending order."""
    with db.connection() as conn:
        rows = conn.execute("""select order_id, created_at from billing.zpay_orders
                               where status = 'pending' order by created_at""").fetchall()
    yield from rows


# Order locks (Redis)

def acquire_order_lock(order_id, token):
    return bool(redis_user_client.set(f"{ZPAY_CALLBACK_LOCK_PREFIX}{order_id}", token,
                                      nx=True, ex=ORDER_LOCK_SECONDS))


def release_order_lock(order_id, token):
    redis_user_client.eval(RELEASE_LOCK_SCRIPT, 1, f"{ZPAY_CALLBACK_LOCK_PREFIX}{order_id}", token)
