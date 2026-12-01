import json
import time

from conftest import TEST_EMAIL
from payments.plans import update_user_plan

DAY_MS = 86400 * 1000


def _set_plan(redis, plan):
    redis.hset(f'user:{TEST_EMAIL}', 'plan', json.dumps(plan))


def _now_ms():
    return int(time.time() * 1000)


def test_new_plan_starts_from_now(redis):
    plan = update_user_plan(TEST_EMAIL, 'Basic', 30)
    assert plan['name'] == 'Basic'
    assert abs(plan['expireTime'] - (_now_ms() + 30 * DAY_MS)) < 60_000


def test_renewal_stacks_on_remaining_days(redis):
    _set_plan(redis, {'name': 'Basic', 'expireTime': _now_ms() + 20 * DAY_MS})
    plan = update_user_plan(TEST_EMAIL, 'Basic', 30)
    assert abs(plan['expireTime'] - (_now_ms() + 50 * DAY_MS)) < 60_000


def test_renewal_keeps_higher_tier(redis):
    _set_plan(redis, {'name': 'Premium', 'expireTime': _now_ms() + 150 * DAY_MS})
    plan = update_user_plan(TEST_EMAIL, 'Basic', 30)
    assert plan['name'] == 'Premium'
    assert abs(plan['expireTime'] - (_now_ms() + 180 * DAY_MS)) < 60_000


def test_expired_plan_restarts_from_now(redis):
    _set_plan(redis, {'name': 'Pro', 'expireTime': _now_ms() - 5 * DAY_MS})
    plan = update_user_plan(TEST_EMAIL, 'Basic', 30)
    assert abs(plan['expireTime'] - (_now_ms() + 30 * DAY_MS)) < 60_000


def test_history_records_order(redis):
    update_user_plan(TEST_EMAIL, 'Basic', 30, from_order='ORDER1')
    history = json.loads(redis.hget(f'user:{TEST_EMAIL}', 'plan_update_history'))
    assert history[-1]['order_id'] == 'ORDER1'
