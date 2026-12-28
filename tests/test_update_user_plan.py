import time
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from conftest import TEST_EMAIL, get_plan, plan_history, set_plan
from payments.plans import update_user_plan

DAY_MS = 86400 * 1000


def _set_plan(redis, plan):
    set_plan(plan)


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
    update_user_plan(TEST_EMAIL, 'Basic', 30, from_order='ORDER1', source='waffo_order')
    history = plan_history()
    assert history[-1]['order_id'] == 'ORDER1' and history[-1]['source'] == 'waffo_order'


def test_an_order_grants_at_most_once(redis):
    update_user_plan(TEST_EMAIL, 'Basic', 30, from_order='ORDER1', source='waffo_order')
    expire = get_plan()['expireTime']
    with pytest.raises(psycopg.errors.UniqueViolation):
        update_user_plan(TEST_EMAIL, 'Basic', 30, from_order='ORDER1', source='waffo_order')
    assert get_plan()['expireTime'] == expire


def test_concurrent_grants_stack(redis):
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda _: update_user_plan(TEST_EMAIL, 'Basic', 30), range(3)))
    assert abs(get_plan()['expireTime'] - (_now_ms() + 90 * DAY_MS)) < 60_000
    assert len(plan_history()) == 3


def test_renewal_of_plan_with_string_is_recurring_keeps_expire_time(redis):
    # check_expired_plans and old records store isRecurring as the string 'false'
    _set_plan(redis, {'name': 'Free', 'expireTime': _now_ms() + 5 * DAY_MS, 'isRecurring': 'false'})
    plan = update_user_plan(TEST_EMAIL, 'Basic', 30)
    assert plan['isRecurring'] is False and plan['nextPaymentTime'] is None
    assert abs(plan['expireTime'] - (_now_ms() + 35 * DAY_MS)) < 60_000
