"""Invite codes: binding, the first-order discount, the inviter's reward and the admin billing views."""
import time

import pytest
from flask_jwt_extended import create_access_token

import config
from payments import entitlements, orders, referrals, repository, waffo_service
from conftest import TEST_EMAIL, get_plan, set_plan
from test_waffo import _create, _options, api  # noqa: F401

INVITER = 'inviter@example.test'
ADMIN = 'admin@example.test'
DAY_MS = 86400 * 1000


def _headers(app, email):
    with app.app_context():
        return {'Authorization': 'Bearer ' + create_access_token(identity=email)}


def _lifetime(email):
    set_plan({'name': 'Premium', 'expireTime': int(time.time() * 1000) + 36500 * DAY_MS, 'isRecurring': False,
              'status': 'active'}, email)


@pytest.fixture(autouse=True)
def shop(api, monkeypatch):  # noqa: F811
    """Payment is open to everyone."""
    monkeypatch.setattr(config, 'WAFFO_ENVIRONMENT', 'prod')
    monkeypatch.setattr(config, 'WAFFO_OPEN', True)


def _products(client, headers):
    """{(plan, duration): what it costs with Alipay}"""
    return {key[:2]: o for key, o in _options(client, headers).items() if key[2] == 'alipay'}


def _buy(client, headers, plan='Premium', duration=365):
    resp = _create(client, headers, plan, duration, 'alipay')
    assert resp.status_code == 200, resp.json
    return resp.json['orderId'], resp.json['amount']


def _pay(client, order_id, money):
    assert orders.grant_paid_order(order_id, f'T{order_id}', money, 'webhook')['success']


def _release(pg, state='none', days=7):
    """The job, `days` after every payment so far."""
    pg.execute("update billing.referrals set paid_at = now() - make_interval(days => %s) where rewarded_at is null", (days,))
    return referrals.release_due(lambda order: state)


def _events(email=TEST_EMAIL):
    return [e['event'] for e in reversed(repository.admin_list_referral_events(email))]


def test_codes_are_stable_readable_and_matched_case_insensitively(client, redis, auth_headers):
    code = referrals.get_or_create_code(INVITER)
    assert code == referrals.get_or_create_code(INVITER)
    assert len(code) == 6 and not set(code) & set('01OI')
    resp = client.post('/payment/invite/bind', headers=auth_headers, json={'code': f' {code.lower()} '})
    assert resp.json == {'code': code, 'discount': '0.80'}


def test_bind_refuses_own_code_unknown_code_a_second_code_and_paid_accounts(app, client, redis, auth_headers):
    own = referrals.get_or_create_code(TEST_EMAIL)
    code = referrals.get_or_create_code(INVITER)
    bind = lambda c: client.post('/payment/invite/bind', headers=auth_headers, json={'code': c})

    assert bind(own).status_code == 400 and bind(own).json['reason'] == 'own_code'
    assert bind('ZZZZZZ').status_code == 404
    assert bind(code).json == {'code': code, 'discount': '0.80'}
    assert bind(referrals.get_or_create_code('other@example.test')).status_code == 409
    assert _events() == ['bind_rejected', 'bind_rejected', 'bound', 'bind_rejected']

    # Someone who paid already gets no first-order discount
    payer = _headers(app, 'payer@example.test')
    order_id, amount = _buy(client, payer)
    _pay(client, order_id, amount)
    resp = client.post('/payment/invite/bind', headers=payer, json={'code': code})
    assert resp.status_code == 409 and resp.json['reason'] == 'existing_member'


def test_invite_codes_are_for_accounts_that_never_were_members(app, client, redis):
    code = referrals.get_or_create_code(INVITER)
    # A lifetime member granted by an admin: no order, no plan history
    _lifetime('lifetime@example.test')
    # Had a membership from a code, now expired back to Free
    set_plan({'name': 'Free', 'expireTime': None, 'isRecurring': False}, 'lapsed@example.test')
    # Only AI, granted by an admin
    entitlements.grant_ai('ai@example.test', 7, 'admin')
    for email in ('lifetime@example.test', 'lapsed@example.test', 'ai@example.test'):
        resp = client.post('/payment/invite/bind', headers=_headers(app, email), json={'code': code})
        assert resp.status_code == 409 and resp.json['reason'] == 'existing_member', email
        assert not client.get('/payment/invite', headers=_headers(app, email)).json['canApply']

    # Bound while new, then made a member another way: the discount is gone
    referrals.bind(TEST_EMAIL, code, 'manual')
    _lifetime(TEST_EMAIL)
    assert referrals.offer_for(TEST_EMAIL) is None


def test_first_order_is_20_percent_off_and_gives_the_inviter_30_days(client, redis, auth_headers, pg):
    code = referrals.get_or_create_code(INVITER)
    referrals.bind(TEST_EMAIL, code, 'manual')

    products = _products(client, auth_headers)
    assert products[('Premium', 365)] == {**products[('Premium', 365)], 'price': '191.20', 'regularPrice': '239.00',
                                          'discount': '0.80'}
    # On top of the lifetime offer price
    assert products[('Premium', 36500)]['price'] == '399.20' and products[('Premium', 36500)]['regularPrice'] == '499.00'
    assert products[('Premium', 36500)]['priceAfter'] == '479.20'

    order_id, amount = _buy(client, auth_headers)
    assert amount == '191.20'
    _pay(client, order_id, amount)
    assert get_plan()['name'] == 'Premium'
    # Not before the refund period is over
    assert _release(pg, days=6) == 0 and get_plan(INVITER) is None
    assert _events() == ['bound', 'first_order_paid']
    assert _release(pg) == 1
    inviter_plan = get_plan(INVITER)
    assert inviter_plan['name'] == 'Basic'
    assert abs(inviter_plan['expireTime'] - (time.time() * 1000 + 30 * DAY_MS)) < 60_000
    assert repository.get_plan_history(INVITER)[-1]['source'] == 'referral'

    referral = repository.admin_list_referrals(TEST_EMAIL)[0]
    assert referral['firstOrderId'] == order_id and referral['paidAmount'] == '191.20'
    assert referral['regularAmount'] == '239.00' and referral['rewardType'] == 'membership'
    assert referral['rewardDays'] == 30
    assert _events() == ['bound', 'first_order_paid', 'rewarded']

    # The discount was for the first order only
    assert 'discount' not in _products(client, auth_headers)[('Premium', 365)]
    # A repeated callback changes nothing
    _pay(client, order_id, amount)
    assert _release(pg) == 0
    assert get_plan(INVITER)['expireTime'] == inviter_plan['expireTime']
    assert _events() == ['bound', 'first_order_paid', 'rewarded']


def test_a_paid_member_inviter_keeps_their_tier(client, redis, auth_headers, pg):
    set_plan({'name': 'Premium', 'expireTime': int(time.time() * 1000) + 10 * DAY_MS, 'isRecurring': False,
              'status': 'active'}, INVITER)
    referrals.bind(TEST_EMAIL, referrals.get_or_create_code(INVITER), 'manual')
    order_id, amount = _buy(client, auth_headers)
    _pay(client, order_id, amount)
    assert _release(pg) == 1
    plan = get_plan(INVITER)
    assert plan['name'] == 'Premium'
    assert abs(plan['expireTime'] - (time.time() * 1000 + 40 * DAY_MS)) < 60_000


def test_a_lifetime_inviter_gives_30_percent_off_and_gets_30_days_of_ai(client, redis, auth_headers, pg):
    _lifetime(INVITER)
    referrals.bind(TEST_EMAIL, referrals.get_or_create_code(INVITER), 'signup')
    products = _products(client, auth_headers)
    assert products[('Premium', 365)]['price'] == '167.30'
    assert products[('Premium', 36500)]['price'] == '349.30'

    order_id, amount = _buy(client, auth_headers)
    assert amount == '167.30'
    _pay(client, order_id, amount)
    assert _release(pg) == 1
    assert abs(entitlements.ai_expire_time(INVITER) - (time.time() * 1000 + 30 * DAY_MS)) < 60_000
    assert repository.admin_list_referrals(TEST_EMAIL)[0]['rewardType'] == 'ai'


def test_a_lifetime_inviter_with_lifetime_ai_gets_no_reward(client, redis, auth_headers, pg):
    _lifetime(INVITER)
    entitlements.grant_ai(INVITER, 36500, 'test')
    ai_expire = entitlements.ai_expire_time(INVITER)
    referrals.bind(TEST_EMAIL, referrals.get_or_create_code(INVITER), 'manual')
    order_id, amount = _buy(client, auth_headers)
    assert amount == '167.30'
    _pay(client, order_id, amount)
    assert _release(pg) == 1
    assert entitlements.ai_expire_time(INVITER) == ai_expire
    referral = repository.admin_list_referrals(TEST_EMAIL)[0]
    assert referral['rewardType'] == 'none' and referral['rewardDays'] == 0


def test_two_open_discounted_orders_reward_once(client, redis, auth_headers, pg):
    referrals.bind(TEST_EMAIL, referrals.get_or_create_code(INVITER), 'manual')
    first, amount = _buy(client, auth_headers)
    second, _ = _buy(client, auth_headers)
    _pay(client, first, amount)
    _pay(client, second, amount)
    assert _release(pg) == 1
    plan = get_plan(INVITER)
    assert abs(plan['expireTime'] - (time.time() * 1000 + 30 * DAY_MS)) < 60_000
    assert _events() == ['bound', 'first_order_paid', 'extra_discounted_order', 'rewarded']


def test_a_failed_reward_is_retried_by_the_next_run(client, redis, auth_headers, monkeypatch, pg):
    referrals.bind(TEST_EMAIL, referrals.get_or_create_code(INVITER), 'manual')
    order_id, amount = _buy(client, auth_headers)
    _pay(client, order_id, amount)

    # The grant goes through, then something after it fails
    real_update = referrals.update_user_plan

    def boom(*args, **kwargs):
        real_update(*args, **kwargs)
        raise RuntimeError('boom')
    monkeypatch.setattr(referrals, 'update_user_plan', boom)
    assert _release(pg) == 0
    monkeypatch.setattr(referrals, 'update_user_plan', real_update)
    assert _release(pg) == 1
    # Granted once, not again on the retry
    plan = get_plan(INVITER)
    assert plan['name'] == 'Basic' and abs(plan['expireTime'] - (time.time() * 1000 + 30 * DAY_MS)) < 60_000
    assert _events() == ['bound', 'first_order_paid', 'rewarded']


def test_a_refunded_payment_earns_nothing(client, redis, auth_headers, pg):
    referrals.bind(TEST_EMAIL, referrals.get_or_create_code(INVITER), 'manual')
    order_id, amount = _buy(client, auth_headers, duration=30)
    _pay(client, order_id, amount)
    summary = referrals.summary_for(INVITER)
    assert (summary['paid'], summary['waiting'], summary['rewardAfterDays']) == (1, 1, 7)
    assert abs(summary['nextRewardAt'] - (time.time() * 1000 + 7 * DAY_MS)) < 60_000
    # A refund that isn't decided, or Waffo being down, only delays it
    for state in ('pending', None):
        assert _release(pg, state) == 0 and _events() == ['bound', 'first_order_paid']
    for _ in range(2):
        assert _release(pg, 'refunded') == 0
    assert _release(pg) == 0 and get_plan(INVITER) is None
    assert _events() == ['bound', 'first_order_paid', 'reward_cancelled']
    summary = referrals.summary_for(INVITER)
    assert (summary['paid'], summary['waiting'], summary['nextRewardAt']) == (0, 0, None)
    listed = repository.admin_list_referrals(TEST_EMAIL)[0]
    assert listed['refundedAt'] and listed['rewardDueAt'] is None and listed['rewardType'] is None


def test_the_job_asks_waffo_about_the_payment(client, redis, auth_headers, pg, monkeypatch):
    referrals.bind(TEST_EMAIL, referrals.get_or_create_code(INVITER), 'manual')
    order_id, amount = _buy(client, auth_headers, duration=30)
    _pay(client, order_id, amount)
    pg.execute("update billing.referrals set paid_at = now() - interval '8 days'")
    answer = [{'id': 'another', 'refundStatus': 'refunded'}]
    monkeypatch.setattr(waffo_service.waffo, 'post', lambda path, body, **k: {'payments': answer})
    assert waffo_service.reconcile_pending_orders()['rewarded'] == 0
    answer.append({'id': f'T{order_id}', 'refundStatus': 'none'})
    assert waffo_service.reconcile_pending_orders()['rewarded'] == 1
    assert abs(get_plan(INVITER)['expireTime'] - (time.time() * 1000 + 7 * DAY_MS)) < 60_000


def test_login_applies_an_invite_code_without_blocking_on_a_bad_one(redis):
    from auth import login_service
    code = referrals.get_or_create_code(INVITER)
    user = login_service.login(TEST_EMAIL, 'u', 'a.png', invite_code=code)
    assert user['invite'] == {'bound': True, 'code': code, 'discount': '0.80'}
    assert repository.admin_list_referrals(TEST_EMAIL)[0]['bindSource'] == 'signup'

    # The same code again at a later login (an email sign-up keeps it in its profile): nothing to tell
    assert 'invite' not in login_service.login(TEST_EMAIL, 'u', 'a.png', invite_code=code.lower())
    # Another code at a later login: refused, with the reason
    again = login_service.login(TEST_EMAIL, 'u', 'a.png', invite_code=referrals.get_or_create_code('x@example.test'))
    assert again['invite']['bound'] is False and again['invite']['reason'] == 'already_bound'

    # Two first logins at once (the form and the session listener) both see a new user: the second has
    # nothing to tell
    twin = 'twin@example.test'
    referrals.bind(twin, code, 'signup')
    assert referrals.bind_at_login(twin, code, is_new=True) is None

    other = login_service.login('new@example.test', 'n', 'a.png', invite_code='ZZZZZZ')
    assert other['invite'] == {'bound': False, 'error': 'Invite code not found', 'reason': 'not_found'}
    assert other['email'] == 'new@example.test'
    assert 'invite' not in login_service.login('plain@example.test', 'p', 'a.png')


def test_invite_summary(app, client, redis, auth_headers, pg):
    inviter = _headers(app, INVITER)
    summary = client.get('/payment/invite', headers=inviter).json
    assert summary['discount'] == '0.80' and summary['reward'] == 'membership' and summary['canApply']
    referrals.bind(TEST_EMAIL, summary['code'], 'manual')
    order_id, amount = _buy(client, auth_headers)
    _pay(client, order_id, amount)
    summary = client.get('/payment/invite', headers=inviter).json
    assert (summary['paid'], summary['waiting'], summary['membershipDays']) == (1, 1, 0)
    assert _release(pg) == 1

    summary = client.get('/payment/invite', headers=inviter).json
    assert summary['waiting'] == 0 and summary['nextRewardAt'] is None
    assert (summary['invited'], summary['paid'], summary['membershipDays']) == (1, 1, 30)
    mine = client.get('/payment/invite', headers=auth_headers).json
    assert mine['applied'] == {'code': summary['code'], 'used': True, 'discount': None}
    assert not mine['canApply']

    _lifetime(INVITER)
    summary = client.get('/payment/invite', headers=inviter).json
    assert summary['discount'] == '0.70' and summary['reward'] == 'ai'


def test_admin_billing_views(app, client, redis, auth_headers, pg):
    redis.hset(f'user:{ADMIN}', mapping={'role': 'Admin'})
    redis.hset(f'user:{TEST_EMAIL}', mapping={'username': 'Tester'})
    admin = _headers(app, ADMIN)
    assert client.get('/payment/admin/orders', headers=auth_headers).status_code == 403

    code = referrals.get_or_create_code(INVITER)
    referrals.bind(TEST_EMAIL, code, 'manual')
    order_id, amount = _buy(client, auth_headers)
    _buy(client, _headers(app, 'pending@example.test'))
    _pay(client, order_id, amount)
    waiting = client.get('/payment/admin/referrals', headers=admin).json['referrals'][0]
    assert waiting['rewardDueAt'] == waiting['paidAt'] + 7 * DAY_MS and waiting['currency'] == 'CNY'
    assert _release(pg) == 1

    overview = client.get('/payment/admin/overview', headers=admin).json
    assert overview['paid_orders'] == 1 and overview['revenue'] == '191.20'
    assert (overview['bindings'], overview['converted'], overview['membership_days']) == (1, 1, 30)

    orders = client.get('/payment/admin/orders', headers=admin, query_string={'status': 'paid'}).json
    assert orders['total'] == 1 and orders['orders'][0]['orderId'] == order_id
    assert orders['orders'][0]['username'] == 'Tester'
    assert orders['orders'][0]['referral'] == {'inviter': INVITER, 'code': code, 'discount': '0.80',
                                               'regularAmount': '239.00'}
    assert 'payment_url' not in orders['orders'][0]
    assert client.get('/payment/admin/orders', headers=admin).json['total'] == 2
    assert client.get('/payment/admin/orders', headers=admin, query_string={'status': 'nope'}).status_code == 400

    members = {m['email']: m for m in client.get('/payment/admin/members', headers=admin).json['members']}
    assert members[TEST_EMAIL]['paidOrders'] == 1 and members[TEST_EMAIL]['paidTotal'] == '191.20'
    assert members[INVITER]['lastSource'] == 'referral' and members[INVITER]['inviteCode'] == code

    detail = client.get(f'/payment/admin/members/{INVITER}', headers=admin).json
    assert detail['membership'] == 'active' and detail['planHistory'][0]['source'] == 'referral'
    assert [r['invitee'] for r in detail['referrals']] == [TEST_EMAIL]
    assert [e['event'] for e in detail['events']] == ['rewarded', 'first_order_paid', 'bound']

    inviters = client.get('/payment/admin/inviters', headers=admin).json['inviters']
    assert inviters[0] == {**inviters[0], 'email': INVITER, 'code': code, 'invited': 1, 'paid': 1,
                           'membershipDays': 30, 'revenue': '191.20'}
    referrals_list = client.get('/payment/admin/referrals', headers=admin).json['referrals']
    assert referrals_list[0]['inviteeName'] == 'Tester'
    events = client.get('/payment/admin/referral-events', headers=admin).json['events']
    assert events[0]['event'] == 'rewarded' and events[0]['detail'] == {'rewardType': 'membership', 'rewardDays': 30}
