"""Storage for payments.

Postgres (billing schema, see migrations/001_billing.sql): plans, plan history, orders, redeem codes,
and (007_referrals.sql) invite codes and referrals.
Redis: the user hash (existence, public info), the dictation quota and the short-lived order locks.

Postgres is ~230 ms away, so each function here is one statement, except grant_plan (one transaction).
"""
import json

import psycopg
from psycopg.types.json import Jsonb

from config import USER_PREFIX, VERIFICATION_CODE_EXPIRE_SECONDS
from core import db
from core.redis_manager import RedisManager

ORDER_LOCK_PREFIX = "order_lock:"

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
                 'plan_update_result', 'provider', 'currency')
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


def ai_account(email, channel_id, video_id):
    """Everything entitlements.Account needs, in one round trip: {plan, pack_ends, plan_grants, pack_grants,
    trial_used: {kind: units}, recent: {kind: [[seconds, units]]} with full access in the last 30 days,
    ai_videos: free AI videos taken, unlocked: whether this video is one}. A report's retries are kept with their
    answers: only what was graded, or is being graded, counts."""
    with db.connection() as conn:
        row = conn.execute("""
            with used as (
                select kind, units, trial, created_at from billing.ai_usage where email = %(email)s
                union all
                select 'report_retry', 1, trial, started_at from ai.listening_retries
                where email = %(email)s and model_used and (state = 'ready' or
                      (state = 'pending' and started_at >= now() - interval '3 minutes'))),
            videos as (select channel_id, video_id from billing.ai_video_unlocks where email = %(email)s)
            select (select plan from billing.user_plans where email = %(email)s) as plan,
                   (select expire_time from billing.entitlements where email = %(email)s and feature = 'ai') as pack_ends,
                   (select jsonb_agg(jsonb_build_array(granted_at, days_added, source) order by granted_at, id)
                    from billing.plan_history where email = %(email)s) as plan_grants,
                   (select jsonb_agg(jsonb_build_array(granted_at, days_added, source) order by granted_at, id)
                    from billing.entitlement_history where email = %(email)s and feature = 'ai') as pack_grants,
                   (select jsonb_object_agg(kind, n) from (select kind, sum(units) as n from used where trial
                                                           group by kind) t) as trial_used,
                   (select jsonb_object_agg(kind, uses) from (
                        select kind, jsonb_agg(jsonb_build_array(extract(epoch from created_at), units)) as uses
                        from used where not trial and created_at >= now() - interval '30 days' group by kind) r) as recent,
                   (select count(*) from videos) as ai_videos,
                   exists (select 1 from videos where channel_id = %(channel)s and video_id = %(video)s) as unlocked""",
            {'email': email, 'channel': channel_id, 'video': video_id}).fetchone()
    return {**row, **{key: row[key] or [] for key in ('plan_grants', 'pack_grants')},
            **{key: row[key] or {} for key in ('trial_used', 'recent')}}


def record_ai_usage(email, kind, units=1, trial=False):
    with db.connection() as conn:
        conn.execute("insert into billing.ai_usage (email, kind, units, trial) values (%s, %s, %s, %s)",
                     (email, kind, units, trial))


def unlock_ai_video(email, channel_id, video_id, limit):
    """True if the video was already one of the free AI videos, or fewer than `limit` were taken and it now is one."""
    with db.connection() as conn, conn.transaction():
        conn.execute("select pg_advisory_xact_lock(hashtext('ai_unlock:' || %s))", (email,))
        row = conn.execute("""
            insert into billing.ai_video_unlocks (email, channel_id, video_id)
            select %(email)s, %(channel)s, %(video)s
            where (select count(*) from billing.ai_video_unlocks where email = %(email)s) < %(limit)s
               or exists (select 1 from billing.ai_video_unlocks
                          where email = %(email)s and channel_id = %(channel)s and video_id = %(video)s)
            on conflict (email, channel_id, video_id) do update set email = excluded.email
            returning email""", {'email': email, 'channel': channel_id, 'video': video_id, 'limit': limit}).fetchone()
    return row is not None


def lock_ai_video(email, channel_id, video_id):
    with db.connection() as conn:
        conn.execute("delete from billing.ai_video_unlocks where email = %s and channel_id = %s and video_id = %s",
                     (email, channel_id, video_id))


def unlock_glossary_words(email, words, limit):
    """The ones among `words` the user may see explained: those unlocked before, then the others in order
    while fewer than `limit` words are unlocked in all (these are unlocked now)."""
    with db.connection() as conn, conn.transaction():
        conn.execute("select pg_advisory_xact_lock(hashtext('ai_glossary:' || %s))", (email,))
        unlocked = {r['word'] for r in conn.execute("select word from billing.ai_glossary_unlocks where email = %s",
                                                     (email,))}
        allowed = {w for w in words if w in unlocked}
        for word in words:
            if len(unlocked) >= limit:
                break
            if word not in unlocked:
                conn.execute("insert into billing.ai_glossary_unlocks (email, word) values (%s, %s)", (email, word))
                unlocked.add(word)
                allowed.add(word)
        return allowed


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


# Orders of every payment provider (Postgres; the table is named after the first one, which is gone)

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


def expire_order_if_pending(order_id) -> str | None:
    """The email of its user if it did expire now."""
    with db.connection() as conn:
        row = conn.execute("""update billing.zpay_orders set status = 'expired', updated_at = now()
                              where order_id = %s and status = 'pending' returning user_email""", (order_id,)).fetchone()
    return row['user_email'] if row else None


def list_user_orders(user_email):
    """The user's orders, newest first."""
    with db.connection() as conn:
        rows = conn.execute("""select order_id, status, plan_name, duration, amount, currency, pay_type, created_at, paid_at
                               from billing.zpay_orders where user_email = %s
                               order by created_at desc""", (user_email,)).fetchall()
    return rows


def iter_pending_orders(provider):
    """Yield every pending order of a payment provider."""
    with db.connection() as conn:
        rows = conn.execute("""select order_id, created_at from billing.zpay_orders
                               where status = 'pending' and provider = %s order by created_at""",
                            (provider,)).fetchall()
    yield from rows


def paid_trade_numbers(trade_nos) -> set:
    """Those of the provider's payment ids that already paid an order."""
    with db.connection() as conn:
        return {r['trade_no'] for r in conn.execute("""select trade_no from billing.zpay_orders
                                                       where status = 'paid' and trade_no = any(%s)""", (list(trade_nos),))}


# Subscriptions (Postgres, see migrations/022_waffo_subscriptions.sql)

def save_subscription(values) -> dict | None:
    """Returns the {status, period_end} it had before, or None if it is new."""
    with db.connection() as conn:
        return conn.execute("""
            with before as (
                select status, period_end from billing.subscriptions where waffo_order_id = %(waffo_order_id)s
            ), saved as (
                insert into billing.subscriptions
                    (waffo_order_id, order_id, email, plan_name, duration, price, environment, status, period_end)
                values (%(waffo_order_id)s, %(order_id)s, %(email)s, %(plan_name)s, %(duration)s, %(price)s,
                        %(environment)s, %(status)s, %(period_end)s)
                on conflict (waffo_order_id) do update
                    set status = excluded.status, period_end = excluded.period_end, updated_at = now()
            )
            select status, period_end from before""", values).fetchone()


def set_subscription_status(waffo_order_id, status):
    with db.connection() as conn:
        conn.execute("update billing.subscriptions set status = %s, updated_at = now() where waffo_order_id = %s",
                     (status, waffo_order_id))


def list_subscriptions(statuses, environment, email=None):
    with db.connection() as conn:
        return conn.execute("""select * from billing.subscriptions
                               where status = any(%s) and environment = %s and (%s::text is null or email = %s)
                               order by created_at desc""", (list(statuses), environment, email, email)).fetchall()


def superseded_subscriptions(statuses, environment, lifetime_from, email=None):
    """Subscriptions to something their user now has for life (an expiry after lifetime_from, in ms)."""
    with db.connection() as conn:
        return conn.execute("""
            select s.waffo_order_id, s.order_id, s.email from billing.subscriptions s
            left join billing.user_plans p on p.email = s.email
            left join billing.entitlements e on e.email = s.email and e.feature = 'ai'
            where s.status = any(%s) and s.environment = %s and (%s::text is null or s.email = %s)
              and case when s.plan_name = 'AI' then e.expire_time > %s
                       else p.plan ->> 'name' <> 'Free' and (p.plan ->> 'expireTime')::numeric > %s end""",
            (list(statuses), environment, email, email, lifetime_from, lifetime_from)).fetchall()


# Order locks (Redis)

def acquire_order_lock(order_id, token):
    return bool(redis_user_client.set(f"{ORDER_LOCK_PREFIX}{order_id}", token,
                                      nx=True, ex=ORDER_LOCK_SECONDS))


def release_order_lock(order_id, token):
    redis_user_client.eval(RELEASE_LOCK_SCRIPT, 1, f"{ORDER_LOCK_PREFIX}{order_id}", token)


# Referrals (Postgres, see migrations/007_referrals.sql)

def _ms(column):
    """SQL for a timestamptz column as ms since epoch, like every other time the API sends."""
    return f"(extract(epoch from {column}) * 1000)::bigint"


def create_invite_code(email, code):
    """The user's invite code: `code` if they had none and it's free. None if another user has `code`."""
    try:
        with db.connection() as conn:
            return conn.execute("""
                with created as (
                    insert into billing.invite_codes (email, code) values (%(email)s, %(code)s)
                    on conflict (email) do nothing
                    returning code
                )
                select code from created
                union all
                select code from billing.invite_codes where email = %(email)s
                limit 1""", {'email': email, 'code': code}).fetchone()['code']
    except psycopg.errors.UniqueViolation:
        return None


def invite_code_owner(code):
    with db.connection() as conn:
        row = conn.execute("select email from billing.invite_codes where code = %s", (code,)).fetchone()
    return row['email'] if row else None


# Whether %(email)s ever had a membership or AI, however they got it: a paid order, a plan that isn't Free
# (lifetime members were granted theirs by an admin, without an order or always a history row), or any
# plan or AI grant. Invite codes are only for accounts that never did.
_WAS_MEMBER_SQL = """(
    exists (select 1 from billing.zpay_orders where user_email = %(email)s and status = 'paid')
    or exists (select 1 from billing.user_plans where email = %(email)s and coalesce(plan ->> 'name', 'Free') <> 'Free')
    or exists (select 1 from billing.plan_history where email = %(email)s)
    or exists (select 1 from billing.entitlement_history where email = %(email)s))"""


def bind_referral(invitee, inviter, code, source):
    """Bind the invitee to the inviter's code unless they're bound already or ever were a member.
    Records the 'bound' event in the same statement. Returns True if bound."""
    with db.connection() as conn:
        return conn.execute(f"""
            with bound as (
                insert into billing.referrals (invitee_email, inviter_email, code, bind_source)
                select %(invitee)s, %(inviter)s, %(code)s, %(source)s
                where not {_WAS_MEMBER_SQL.replace('%(email)s', '%(invitee)s')}
                on conflict (invitee_email) do nothing
                returning invitee_email
            ), logged as (
                insert into billing.referral_events (event, invitee_email, inviter_email, code, detail)
                select 'bound', invitee_email, %(inviter)s, %(code)s, jsonb_build_object('source', %(source)s::text)
                from bound
            )
            select count(*) as bound from bound""",
            {'invitee': invitee, 'inviter': inviter, 'code': code, 'source': source}).fetchone()['bound'] > 0


# The refund period we promise (REFUND_DAYS in the website's server/policies.mjs)
REWARD_HOLD_DAYS = 7
# When a paid first order's reward is added, unless it was already, or never will be
_REWARD_DUE = f"""case when rewarded_at is null and refunded_at is null
    then {_ms(f"(paid_at + interval '{REWARD_HOLD_DAYS} days')")} end"""


def referral_state(email):
    """In one round trip: the user's own invite code, whether they ever were a member, their binding (as an
    invitee) with the inviter's plan, their plan and AI expiry, and the people they invited."""
    with db.connection() as conn:
        return conn.execute(f"""
            select
                (select code from billing.invite_codes where email = %(email)s) as code,
                {_WAS_MEMBER_SQL} as was_member,
                (select json_build_object('inviter', r.inviter_email, 'code', r.code,
                                          'firstOrderId', r.first_order_id, 'discount', r.discount,
                                          'boundAt', {_ms('r.bound_at')},
                                          'inviterPlan', (select plan from billing.user_plans
                                                          where email = r.inviter_email))
                 from billing.referrals r where r.invitee_email = %(email)s) as binding,
                (select plan from billing.user_plans where email = %(email)s) as plan,
                (select expire_time from billing.entitlements where email = %(email)s and feature = 'ai') as ai_expire,
                (select coalesce(json_agg(json_build_object(
                            'email', invitee_email, 'boundAt', {_ms('bound_at')},
                            'paidAt', {_ms('paid_at')}, 'refundedAt', {_ms('refunded_at')},
                            'rewardDueAt', {_REWARD_DUE}, 'rewardType', reward_type, 'rewardDays', reward_days)
                        order by bound_at desc), '[]'::json)
                 from billing.referrals where inviter_email = %(email)s) as invitees""",
            {'email': email}).fetchone()


def record_referral_event(event, invitee, inviter=None, code=None, order_id=None, detail=None):
    with db.connection() as conn:
        conn.execute("""insert into billing.referral_events (event, invitee_email, inviter_email, code, order_id, detail)
                        values (%s, %s, %s, %s, %s, %s)""",
                     (event, invitee, inviter, code, order_id, Jsonb(detail or {})))


def complete_referral_order(invitee, order_id, discount, regular_amount, paid_amount):
    """Mark order_id as the invitee's first paid order (again, on a retry). Returns {inviter_email, code},
    or None if another order already was. The 'first_order_paid' event is recorded only the first time."""
    with db.connection() as conn:
        return conn.execute("""
            with prev as (
                select first_order_id from billing.referrals where invitee_email = %(invitee)s
            ), done as (
                update billing.referrals r
                set first_order_id = %(order)s, discount = %(discount)s::numeric, regular_amount = %(regular)s::text,
                    paid_amount = %(paid)s::text, paid_at = coalesce(r.paid_at, now())
                where invitee_email = %(invitee)s and (first_order_id is null or first_order_id = %(order)s)
                returning inviter_email, code
            ), logged as (
                insert into billing.referral_events (event, invitee_email, inviter_email, code, order_id, detail)
                select 'first_order_paid', %(invitee)s, inviter_email, code, %(order)s,
                       jsonb_build_object('discount', %(discount)s::numeric::text, 'regularAmount', %(regular)s::text,
                                          'paidAmount', %(paid)s::text)
                from done where (select first_order_id from prev) is null
            )
            select inviter_email, code from done""",
            {'invitee': invitee, 'order': order_id, 'discount': discount,
             'regular': regular_amount, 'paid': paid_amount}).fetchone()


def due_rewards():
    """First orders whose inviter is still to be rewarded, paid at least REWARD_HOLD_DAYS ago, oldest first."""
    with db.connection() as conn:
        return conn.execute("""select invitee_email as invitee, inviter_email as inviter, code, first_order_id as order_id
                               from billing.referrals
                               where first_order_id is not null and rewarded_at is null and refunded_at is null
                                 and paid_at <= now() - make_interval(days => %s)
                               order by paid_at""", (REWARD_HOLD_DAYS,)).fetchall()


def cancel_referral_reward(invitee, order_id):
    """No reward for this first order, as it was refunded. Recorded once."""
    with db.connection() as conn:
        conn.execute("""
            with cancelled as (
                update billing.referrals set refunded_at = now()
                where invitee_email = %s and first_order_id = %s and rewarded_at is null and refunded_at is null
                returning invitee_email, inviter_email, code, first_order_id
            )
            insert into billing.referral_events (event, invitee_email, inviter_email, code, order_id)
            select 'reward_cancelled', invitee_email, inviter_email, code, first_order_id from cancelled""",
                     (invitee, order_id))


def claim_referral_reward(invitee, order_id, reward_type, reward_days):
    """Record the inviter's reward for this first order. Only one caller wins; returns True if it did."""
    with db.connection() as conn:
        return conn.execute("""
            update billing.referrals set reward_type = %s, reward_days = %s, rewarded_at = now()
            where invitee_email = %s and first_order_id = %s and rewarded_at is null and refunded_at is null
            returning 1""", (reward_type, reward_days, invitee, order_id)).fetchone() is not None


def unclaim_referral_reward(invitee, order_id):
    """Undo a claim whose grant failed, so a retry grants it."""
    with db.connection() as conn:
        conn.execute("""update billing.referrals set reward_type = null, reward_days = null, rewarded_at = null
                        where invitee_email = %s and first_order_id = %s""", (invitee, order_id))


# Payment methods an admin has switched (Postgres, see migrations/025_payment_methods.sql)

def payment_method_states() -> dict:
    """{method: {is_open, updated_at (ms), updated_by}}, without the ones never switched."""
    with db.connection() as conn:
        return {r['method']: r for r in conn.execute(
            f"select method, is_open, {_ms('updated_at')} as updated_at, updated_by from billing.payment_methods")}


def set_payment_method(method, is_open, actor):
    with db.connection() as conn:
        conn.execute("""insert into billing.payment_methods (method, is_open, updated_by) values (%s, %s, %s)
                        on conflict (method) do update
                            set is_open = excluded.is_open, updated_by = excluded.updated_by, updated_at = now()""",
                     (method, is_open, actor))


def changed_prices() -> list:
    with db.connection() as conn:
        return conn.execute(f"""select list, plan, duration, price, offer_price, {_ms('updated_at')} as updated_at, updated_by
                                from billing.prices""").fetchall()


def set_price(name, plan, duration, price, offer_price, actor):
    with db.connection() as conn:
        conn.execute("""insert into billing.prices (list, plan, duration, price, offer_price, updated_by)
                        values (%s, %s, %s, %s, %s, %s)
                        on conflict (list, plan, duration) do update
                            set price = excluded.price, offer_price = excluded.offer_price,
                                updated_by = excluded.updated_by, updated_at = now()""",
                     (name, plan, duration, price, offer_price, actor))


# Audit trail (Postgres, see migrations/023_billing_audit.sql)

def save_audit_event(event, once=False):
    with db.connection() as conn:
        conn.execute("""
            insert into billing.audit_events (event, outcome, source, actor, email, order_id, subscription_id, detail)
            select %(event)s, %(outcome)s, %(source)s, %(actor)s, %(email)s, %(order_id)s, %(subscription_id)s, %(detail)s
            where not %(once)s or not exists (
                select 1 from billing.audit_events
                where event = %(event)s and outcome = %(outcome)s and detail = %(detail)s
                  and order_id is not distinct from %(order_id)s
                  and subscription_id is not distinct from %(subscription_id)s
                  and created_at > now() - interval '1 day')""",
            {**event, 'detail': Jsonb(event['detail']), 'once': once})


def admin_audit_log(search=None, category=None, problems=False, limit=50, offset=0):
    """The timeline, newest first, with the total matching count. search: part of an email, the start of an order
    id (which finds its renewals too), or an exact subscription, payment or webhook id."""
    with db.connection() as conn:
        return conn.execute(f"""
            select id, {_ms('created_at')} as time, event, outcome, source, actor, email, order_id, subscription_id,
                   detail, count(*) over () as total
            from billing.audit_log
            where (%(category)s::text is null or event like %(category)s || '.%%')
              and (not %(problems)s or outcome in ('refused', 'failed'))
              and (%(search)s::text is null or position(lower(%(search)s) in lower(email)) > 0
                   or starts_with(order_id, %(search)s) or subscription_id = %(search)s
                   or detail ->> 'paymentId' = %(search)s or detail ->> 'eventId' = %(search)s
                   or actor = %(search)s)
            order by created_at desc, id desc
            limit %(limit)s offset %(offset)s""",
            {'search': search, 'category': category, 'problems': problems, 'limit': limit, 'offset': offset}).fetchall()


# Admin views of billing data (Postgres)

def admin_list_orders(status=None, email=None, limit=50, offset=0):
    """Orders newest first, with the total matching count; the signed parameters are left out."""
    with db.connection() as conn:
        rows = conn.execute("""
            select order_id, user_email, plan_name, duration, amount, currency, pay_type, status, created_at, paid_at,
                   trade_no, paid_source, plan_update_result, metadata -> 'referral' as referral,
                   count(*) over () as total
            from billing.zpay_orders
            where (%(status)s::text is null or status = %(status)s)
              and (%(email)s::text is null or user_email ilike '%%' || %(email)s || '%%')
            order by created_at desc
            limit %(limit)s offset %(offset)s""",
            {'status': status, 'email': email, 'limit': limit, 'offset': offset}).fetchall()
    return rows


def admin_list_members(include_free=False, email=None):
    """Every user with a paid plan or an AI pack (or every user), with their latest plan change,
    paid order count and total."""
    with db.connection() as conn:
        return conn.execute(f"""
            select p.email, p.plan, e.expire_time as ai_expire_time, {_ms('p.updated_at')} as updated_at,
                   h.source as last_source, h.granted_at as last_granted_at,
                   coalesce(o.paid_orders, 0) as paid_orders, coalesce(o.paid_total, 0)::text as paid_total,
                   coalesce(o.paid_total_usd, 0)::text as paid_total_usd,
                   c.code as invite_code
            from billing.user_plans p
            left join billing.entitlements e on e.email = p.email and e.feature = 'ai'
            left join lateral (select source, granted_at from billing.plan_history
                               where email = p.email order by id desc limit 1) h on true
            left join lateral (select count(*) as paid_orders,
                                      sum(amount::numeric) filter (where currency = 'CNY') as paid_total,
                                      sum(amount::numeric) filter (where currency = 'USD') as paid_total_usd
                               from billing.zpay_orders where user_email = p.email and status = 'paid') o on true
            left join billing.invite_codes c on c.email = p.email
            where (%(all)s or p.plan ->> 'name' <> 'Free' or e.email is not null)
              and (%(email)s::text is null or p.email ilike '%%' || %(email)s || '%%')
            order by p.updated_at desc""", {'all': include_free, 'email': email}).fetchall()


def admin_member_detail(email):
    """Everything billing knows about one user, in one round trip."""
    with db.connection() as conn:
        return conn.execute(f"""
            select
                (select plan from billing.user_plans where email = %(email)s) as plan,
                (select expire_time from billing.entitlements where email = %(email)s and feature = 'ai') as ai_expire_time,
                (select code from billing.invite_codes where email = %(email)s) as invite_code,
                (select coalesce(json_agg(json_build_object(
                            'time', granted_at, 'daysAdded', days_added, 'orderId', order_id, 'code', code,
                            'source', source) order by id desc), '[]'::json)
                 from billing.plan_history where email = %(email)s) as plan_history,
                (select coalesce(json_agg(json_build_object(
                            'feature', feature, 'time', granted_at, 'daysAdded', days_added, 'orderId', order_id,
                            'code', code, 'source', source) order by id desc), '[]'::json)
                 from billing.entitlement_history where email = %(email)s) as entitlement_history,
                (select coalesce(json_agg(json_build_object(
                            'orderId', order_id, 'planName', plan_name, 'duration', duration, 'amount', amount,
                            'currency', currency,
                            'payType', pay_type, 'status', status, 'createdAt', created_at, 'paidAt', paid_at,
                            'tradeNo', trade_no, 'paidSource', paid_source, 'referral', metadata -> 'referral')
                        order by created_at desc), '[]'::json)
                 from billing.zpay_orders where user_email = %(email)s) as orders""",
            {'email': email}).fetchone()


_REFERRAL_JSON = f"""json_build_object(
    'invitee', r.invitee_email, 'inviter', r.inviter_email, 'code', r.code, 'bindSource', r.bind_source,
    'boundAt', {_ms('r.bound_at')}, 'firstOrderId', r.first_order_id, 'discount', r.discount,
    'regularAmount', r.regular_amount, 'paidAmount', r.paid_amount,
    'currency', (select currency from billing.zpay_orders where order_id = r.first_order_id), 'paidAt', {_ms('r.paid_at')},
    'rewardType', r.reward_type, 'rewardDays', r.reward_days, 'rewardedAt', {_ms('r.rewarded_at')},
    'refundedAt', {_ms('r.refunded_at')}, 'rewardDueAt', {_REWARD_DUE})"""


def admin_list_referrals(email=None):
    """Bindings newest first, as invitee or inviter of `email` if given."""
    with db.connection() as conn:
        return conn.execute(f"""
            select coalesce(json_agg({_REFERRAL_JSON} order by r.bound_at desc), '[]'::json) as referrals
            from billing.referrals r
            where %(email)s::text is null or r.invitee_email = %(email)s or r.inviter_email = %(email)s""",
            {'email': email}).fetchone()['referrals']


def admin_list_inviters():
    """One row per invite code: who owns it, how many bound it, paid and what it earned."""
    with db.connection() as conn:
        return conn.execute(f"""
            select c.email, c.code, {_ms('c.created_at')} as created_at,
                   count(r.invitee_email) as invited, count(r.paid_at) as paid,
                   coalesce(sum(r.reward_days) filter (where r.reward_type = 'membership'), 0) as membership_days,
                   coalesce(sum(r.reward_days) filter (where r.reward_type = 'ai'), 0) as ai_days,
                   coalesce(sum(r.paid_amount::numeric) filter (where o.currency is distinct from 'USD'), 0)::text as revenue,
                   coalesce(sum(r.paid_amount::numeric) filter (where o.currency = 'USD'), 0)::text as revenue_usd
            from billing.invite_codes c
            left join billing.referrals r on r.inviter_email = c.email
            left join billing.zpay_orders o on o.order_id = r.first_order_id
            group by c.email, c.code, c.created_at
            order by count(r.paid_at) desc, count(r.invitee_email) desc, c.created_at desc""").fetchall()


def admin_list_referral_events(email=None, limit=200):
    """Referral events newest first, for `email` as invitee or inviter if given."""
    with db.connection() as conn:
        return conn.execute(f"""
            select id, event, invitee_email, inviter_email, code, order_id, detail, {_ms('created_at')} as created_at
            from billing.referral_events
            where %(email)s::text is null or invitee_email = %(email)s or inviter_email = %(email)s
            order by id desc limit %(limit)s""", {'email': email, 'limit': limit}).fetchall()


def admin_billing_overview():
    """Headline numbers for the admin billing page."""
    with db.connection() as conn:
        return conn.execute("""
            select
                (select count(*) from billing.zpay_orders where status = 'paid') as paid_orders,
                (select coalesce(sum(amount::numeric), 0)::text from billing.zpay_orders
                 where status = 'paid' and currency = 'CNY') as revenue,
                (select coalesce(sum(amount::numeric), 0)::text from billing.zpay_orders
                 where status = 'paid' and currency = 'USD') as revenue_usd,
                (select count(*) from billing.invite_codes) as invite_codes,
                (select count(*) from billing.referrals) as bindings,
                (select count(*) from billing.referrals where paid_at is not null) as converted,
                (select coalesce(sum(reward_days), 0) from billing.referrals where reward_type = 'membership') as membership_days,
                (select coalesce(sum(reward_days), 0) from billing.referrals where reward_type = 'ai') as ai_days
            """).fetchone()
