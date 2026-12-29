"""The AI add-on entitlement and metered AI usage (payments/entitlements.py)."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from conftest import set_plan
from payments import entitlements, plans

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


def _use(kind, times, email=EMAIL):
    for _ in range(times):
        entitlements.record_ai_usage(email, kind)


def test_the_free_part_is_a_total_that_is_kept_apart_from_a_members(pg, monkeypatch):
    free_limit, paid_limit = entitlements.AI_LIMITS['shadowing']
    assert (free_limit, paid_limit) == (100, 1500)
    entitlements.repository.record_ai_usage(EMAIL, 'shadowing', free_limit - 1, trial=True)
    pg.execute("update billing.ai_usage set created_at = now() - interval '2 years'")
    assert entitlements.ai_quota(EMAIL, 'shadowing')['canProceed']
    _use('shadowing', 1)
    used_up = {'used': free_limit, 'limit': free_limit, 'canProceed': False, 'period': 'total', 'resetsAt': None}
    assert entitlements.ai_quota(EMAIL, 'shadowing') == used_up

    # With access everything starts at 0, and what is used then doesn't touch the free part
    entitlements.grant_ai(EMAIL, 30, 'admin')
    _use('shadowing', 2)
    quota = entitlements.ai_quota(EMAIL, 'shadowing')
    assert (quota['used'], quota['limit'], quota['period']) == (2, paid_limit, 'month')
    assert abs(quota['resetsAt'] - entitlements._now_ms() - 30 * DAY_MS) < 60_000
    pg.execute("update billing.entitlements set expire_time = 1")
    assert entitlements.ai_quota(EMAIL, 'shadowing') == used_up
    assert entitlements.ai_quota('other@x', 'shadowing')['used'] == 0


def _granted(pg, days_ago, days, source='waffo_order'):
    pg.execute("""insert into billing.entitlement_history (email, feature, granted_at, days_added, source)
                  values (%s, 'ai', %s, %s, %s)""", (EMAIL, entitlements._now_ms() - days_ago * DAY_MS, days, source))


def test_a_members_allowance_starts_again_every_30_days_from_the_day_it_began(pg):
    # Access from 200 to 170 days ago ended. The one that runs now began 70 days ago and was extended since
    for days_ago, days in ((200, 30), (70, 30), (45, 365)):
        _granted(pg, days_ago, days)
    pg.execute("insert into billing.entitlements (email, feature, expire_time) values (%s, 'ai', %s)",
               (EMAIL, entitlements._now_ms() + 300 * DAY_MS))
    for days_ago in (11, 9, 1):
        pg.execute("""insert into billing.ai_usage (email, kind, created_at)
                      values (%s, 'dictation_summary', now() - make_interval(days => %s))""", (EMAIL, days_ago))
    quota = entitlements.ai_quota(EMAIL, 'dictation_summary')
    assert (quota['used'], quota['limit']) == (2, 100)
    assert abs(quota['resetsAt'] - entitlements._now_ms() - 20 * DAY_MS) < 60_000


def test_a_membership_counts_from_its_own_start():
    from payments.plans import update_user_plan
    update_user_plan(EMAIL, 'Premium', 30)
    quota = entitlements.ai_quota(EMAIL, 'semantic_dictation')
    assert (quota['used'], quota['limit']) == (0, 80)
    assert abs(quota['resetsAt'] - entitlements._now_ms() - 30 * DAY_MS) < 60_000


def test_free_users_have_ai_in_the_videos_they_opened(redis):
    access = lambda video: entitlements.Account(EMAIL, 'ch', video).video_access()
    redis.hset(f'user:{EMAIL}', 'email', EMAIL)
    assert access('v0') == {'allowed': False, 'used': 0, 'limit': 5}
    for i in range(5):
        assert plans.register_dictation_video(EMAIL, 'ch', f'v{i}')
    assert access('v4') == {'allowed': True, 'used': 5, 'limit': 5}
    assert not entitlements.unlock_video(EMAIL, 'ch', 'v5')
    assert access('v5') == {'allowed': False, 'used': 5, 'limit': 5}
    assert entitlements.ai_quota(EMAIL, 'semantic_dictation')['used'] == 5


def test_lifetime_members_choose_five_videos_for_ai():
    set_plan({'name': 'Premium', 'expireTime': 9999999999999}, EMAIL)
    access = lambda video: entitlements.Account(EMAIL, 'ch', video).video_access()
    for i in range(5):
        assert not access(f'v{i}')['allowed']
        assert entitlements.unlock_video(EMAIL, 'ch', f'v{i}') and access(f'v{i}')['allowed']
    assert not entitlements.unlock_video(EMAIL, 'ch', 'v5')
    assert entitlements.unlock_video(EMAIL, 'ch', 'v4')  # again costs nothing
    assert access('v5') == {'allowed': False, 'used': 5, 'limit': 5}
    assert access('v0')['allowed']
    usage = entitlements.ai_usage(EMAIL)
    assert usage['full'] is False and usage['resetsAt'] is None
    assert {k: (v['used'], v['limit']) for k, v in usage['items'].items()} == {
        'shadowing': (0, 100), 'dictation_summary': (0, 5), 'semantic_dictation': (5, 5), 'report_retry': (0, 20)}
    entitlements.grant_ai(EMAIL, 365, 'waffo_order')
    assert access('v5') == {'allowed': True, 'used': 0, 'limit': -1}
    assert {k: (v['used'], v['limit']) for k, v in entitlements.ai_usage(EMAIL)['items'].items()} == {
        'shadowing': (0, 1500), 'dictation_summary': (0, 100), 'semantic_dictation': (0, 80), 'report_retry': (0, 100)}


def test_a_member_sets_off_a_limited_number_of_new_analyses(monkeypatch):
    monkeypatch.setattr(entitlements, 'MAX_GENERATIONS', 2)
    entitlements.grant_ai(EMAIL, 30, 'admin')
    for allowed in (True, True, False):
        assert entitlements.may_generate(EMAIL) is allowed
        _use(entitlements.GENERATION_KIND, 1)