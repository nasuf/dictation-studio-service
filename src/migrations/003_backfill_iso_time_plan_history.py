"""Copy the plan history records 002 skipped: early records store time as an ISO string
(e.g. '2025-06-17T13:05:51.375954', UTC without offset) instead of milliseconds.

Redis is only read. A record is skipped if the same (email, granted_at) legacy row already exists.
"""
import json
import logging
from datetime import datetime, timezone

from config import USER_PREFIX
from core.redis_manager import RedisManager

logger = logging.getLogger(__name__)


def _iso_to_ms(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def run(conn):
    redis_client = RedisManager.get_user_client()
    rows = []
    for key in redis_client.scan_iter(match=f"{USER_PREFIX}*", count=500):
        if redis_client.type(key) != 'hash':
            continue
        try:
            records = json.loads(redis_client.hget(key, 'plan_update_history') or '[]')
        except json.JSONDecodeError:
            continue
        email = key[len(USER_PREFIX):]
        for record in records:
            granted_at = _iso_to_ms(record.get('time')) if isinstance(record, dict) else None
            if granted_at is not None:
                rows.append((email, granted_at, record.get('days_added'), record.get('order_id'), record.get('code')))

    with conn.cursor() as cur:
        # Only users that already have a plan row (the foreign key), and no duplicates on a rerun
        cur.executemany("""
            insert into billing.plan_history (email, granted_at, days_added, order_id, code, source)
            select %(email)s, %(granted_at)s, %(days)s, %(order_id)s, %(code)s, 'legacy'
            where exists (select 1 from billing.user_plans where email = %(email)s)
              and not exists (select 1 from billing.plan_history
                              where email = %(email)s and granted_at = %(granted_at)s and source = 'legacy')
            on conflict (order_id) do nothing""",
            [{'email': e, 'granted_at': g, 'days': d, 'order_id': o, 'code': c} for e, g, d, o, c in rows])
    logger.info(f"Found {len(rows)} plan history records with ISO times")
