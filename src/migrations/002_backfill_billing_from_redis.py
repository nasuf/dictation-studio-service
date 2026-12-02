"""Copy plans, plan history, ZPAY orders and redeem codes from Redis (user DB) into the billing schema.

Redis is only read: the old keys stay, so the previous release still works if we roll back.
Values are copied as they are (e.g. isRecurring 'false' strings), the code already reads both forms.
"""
import json
import logging

from psycopg.types.json import Jsonb

from config import USER_PREFIX, VERIFICATION_CODE_PREFIX
from core.redis_manager import RedisManager

logger = logging.getLogger(__name__)

ZPAY_ORDER_PREFIX = "zpay_order:"
ORDER_INT_FIELDS = ('duration', 'created_at', 'paid_at')
ORDER_JSON_FIELDS = ('metadata', 'plan_update_result')
ORDER_TEXT_FIELDS = ('user_email', 'plan_name', 'amount', 'pay_type', 'status', 'trade_no', 'paid_source',
                     'payment_url')


def _load_json(raw):
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None


def _int_or_none(raw):
    try:
        return int(raw) if raw not in (None, '') else None
    except ValueError:
        return None


def _user_rows(email, user):
    """(plan row or None, history rows) for one user hash."""
    plan = _load_json(user.get('plan'))
    if not isinstance(plan, dict) or 'name' not in plan:
        if 'plan' in user:
            logger.warning(f"Skipping unreadable plan of {email}")
        return None, []
    history = []
    for record in _load_json(user.get('plan_update_history')) or []:
        if not isinstance(record, dict) or _int_or_none(record.get('time')) is None:
            logger.warning(f"Skipping unreadable plan history record of {email}: {record}")
            continue
        history.append((email, _int_or_none(record['time']), _int_or_none(record.get('days_added')),
                        record.get('order_id'), record.get('code')))
    return (email, Jsonb(plan)), history


def _order_row(order_id, order):
    values = {f: order.get(f) or None for f in ORDER_TEXT_FIELDS}
    values.update({f: _int_or_none(order.get(f)) for f in ORDER_INT_FIELDS})
    for f in ORDER_JSON_FIELDS:
        parsed = _load_json(order.get(f))
        values[f] = Jsonb(parsed) if parsed is not None else None
    values['order_id'] = order_id
    if not all(values[f] for f in ('user_email', 'plan_name', 'amount', 'pay_type', 'status', 'duration',
                                   'created_at')):
        logger.warning(f"Skipping incomplete order {order_id}")
        return None
    return values


def _code_row(random_part, raw, ttl):
    code = _load_json(raw)
    if not isinstance(code, dict) or ttl <= 0:
        return None
    return random_part, code['duration'], code['days'], code['timestamp'], ttl


def run(conn):
    """Read everything from Redis first, then write in batches (the database is ~230 ms away)."""
    redis_client = RedisManager.get_user_client()
    plans, history, orders, codes = [], [], [], []

    for key in redis_client.scan_iter(match=f"{USER_PREFIX}*", count=500):
        if redis_client.type(key) != 'hash':
            continue
        plan, records = _user_rows(key[len(USER_PREFIX):], redis_client.hgetall(key))
        if plan:
            plans.append(plan)
            history.extend(records)

    for key in redis_client.scan_iter(match=f"{ZPAY_ORDER_PREFIX}*", count=500):
        if redis_client.type(key) == 'hash':
            row = _order_row(key[len(ZPAY_ORDER_PREFIX):], redis_client.hgetall(key))
            if row:
                orders.append(row)

    for key in redis_client.scan_iter(match=f"{VERIFICATION_CODE_PREFIX}*", count=500):
        if redis_client.type(key) == 'string':
            row = _code_row(key[len(VERIFICATION_CODE_PREFIX):], redis_client.get(key), redis_client.ttl(key))
            if row:
                codes.append(row)

    # Records without an order_id have no unique key, so skip users whose history was already copied
    copied = {r['email'] for r in conn.execute("select distinct email from billing.plan_history where source = 'legacy'")}
    history = [h for h in history if h[0] not in copied]

    with conn.cursor() as cur:
        cur.executemany("insert into billing.user_plans (email, plan) values (%s, %s) on conflict (email) do nothing",
                        plans)
        cur.executemany("""insert into billing.plan_history (email, granted_at, days_added, order_id, code, source)
                           values (%s, %s, %s, %s, %s, 'legacy') on conflict (order_id) do nothing""", history)
        if orders:
            columns = list(orders[0])
            cur.executemany(f"""insert into billing.zpay_orders ({', '.join(columns)})
                                values ({', '.join(f'%({c})s' for c in columns)})
                                on conflict (order_id) do nothing""", orders)
        cur.executemany("""insert into billing.redeem_codes (code_part, duration, days, created_ts, expires_at)
                           values (%s, %s, %s, %s, now() + make_interval(secs => %s)) on conflict do nothing""",
                        codes)

    logger.info(f"Copied from Redis: {len(plans)} plans, {len(history)} plan history records, "
                f"{len(orders)} orders, {len(codes)} codes")
