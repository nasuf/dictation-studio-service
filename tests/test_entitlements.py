"""The AI add-on entitlement and metered AI usage (payments/entitlements.py)."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from conftest import set_plan
from payments import entitlements, repository

DAY_MS = 86400000
EMAIL = 'a@x'


def test_lifetime_members_have_no_ai_until_they_buy_it():
    set_plan({'name': 'Premium', 'expireTime': 9999999999999}, EMAIL)
    assert not entitlements.has_ai(EMAIL)
    entitlements.grant_ai(EMAIL, 30, 'admin')
    assert entitlements.has_ai(EMAIL)


def test_grants_stack_and_restart_after_expiry(pg, monkeypatch):
    now = 1_800_000_000_000
    monkeypatch.setattr(entitlements, '_now_ms', lambda: now)
    assert entitlements.grant_ai(EMAIL, 30, 'admin') == now + 30 * DAY_MS
    assert entitlements.grant_ai(EMAIL, 365, 'admin') == now + 395 * DAY_MS

    pg.execute("update billing.entitlements set expire_time = %s", (now - DAY_MS,))
    assert not entitlements.has_ai(EMAIL)
    assert entitlements.grant_ai(EMAIL, 30, 'admin') == now + 30 * DAY_MS
    assert pg.execute("select count(*) from billing.entitlement_history").fetchone()['count'] == 3


def test_concurrent_grants_all_count():
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda _: entitlements.grant_ai(EMAIL, 10, 'admin'), range(3)))
    expire_time = entitlements.ai_expire_time(EMAIL)
    assert abs(expire_time - entitlements._now_ms() - 30 * DAY_MS) < 60_000


def test_an_order_grants_the_ai_pack_once():
    entitlements.grant_ai(EMAIL, 30, 'waffo_order', order_id='O1')
    with pytest.raises(Exception):
        entitlements.grant_ai(EMAIL, 30, 'waffo_order', order_id='O1')
    assert abs(entitlements.ai_expire_time(EMAIL) - entitlements._now_ms() - 30 * DAY_MS) < 60_000


def test_free_users_get_a_daily_allowance_and_ai_users_a_monthly_one():
    free_limit, paid_limit = entitlements.AI_LIMITS['shadowing']
    for _ in range(free_limit):
        assert entitlements.ai_quota(EMAIL, 'shadowing')['canProceed']
        entitlements.record_ai_usage(EMAIL, 'shadowing')
    assert entitlements.ai_quota(EMAIL, 'shadowing') == {
        'used': free_limit, 'limit': free_limit, 'canProceed': False, 'period': 'day'}

    entitlements.grant_ai(EMAIL, 30, 'admin')
    assert entitlements.ai_quota(EMAIL, 'shadowing') == {
        'used': free_limit, 'limit': paid_limit, 'canProceed': True, 'period': 'month'}
    assert repository.count_ai_usage('other@x', 'shadowing', '2000-01-01') == 0


def test_the_daily_allowance_restarts_at_midnight_beijing_time(pg):
    from datetime import datetime, timedelta
    midnight = datetime.now(entitlements.BEIJING).replace(hour=0, minute=0, second=0, microsecond=0)
    for created_at in (midnight - timedelta(minutes=1), midnight + timedelta(minutes=1)):
        pg.execute("insert into billing.ai_usage (email, kind, units, created_at) values (%s, 'shadowing', 1, %s)",
                   (EMAIL, created_at))
    assert entitlements.ai_quota(EMAIL, 'shadowing')['used'] == 1
