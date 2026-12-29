"""What is sold and for how much, and turning a paid order into a plan exactly once. Waffo's side is in test_waffo.py."""
import time
from datetime import datetime, timezone
from unittest import mock

import pytest
from conftest import TEST_EMAIL, get_plan, order_field, set_plan
from flask_jwt_extended import create_access_token
from test_waffo import _create, _options, api  # noqa: F401

import config
from payments import entitlements, methods, orders, prices, repository

DAY_MS = 86400 * 1000
LIFETIME = {'name': 'Premium', 'expireTime': 99999999999999}


@pytest.fixture(autouse=True)
def shop(api, monkeypatch):  # noqa: F811
    """Payment is open to everyone."""
    monkeypatch.setattr(config, 'WAFFO_ENVIRONMENT', 'prod')
    monkeypatch.setattr(config, 'WAFFO_OPEN', True)


def _order(client, headers, plan='Premium', duration=365, method='alipay'):
    resp = _create(client, headers, plan, duration, method)
    assert resp.status_code == 200, resp.json
    return resp.json['orderId']


def _pay(order_id, money):
    return orders.grant_paid_order(order_id, f'T{order_id}', money, 'webhook')['success']


def _prices(client, headers):
    return {key: o['price'] for key, o in _options(client, headers).items()}


def _days_left(expire_time):
    return round((expire_time - time.time() * 1000) / DAY_MS)


def test_amounts_compared_numerically():
    assert orders.amounts_match('19', '19.00')
    assert not orders.amounts_match('19', '0.01')
    assert not orders.amounts_match('19', None)


def test_what_a_new_user_can_buy(client, auth_headers):
    assert _prices(client, auth_headers) == {
        ('Premium', 30, 'subscription'): '4.99', ('Premium', 30, 'card'): '6.99',
        ('Premium', 30, 'alipay'): '39.00', ('Premium', 30, 'wechat'): '39.00',
        ('Premium', 365, 'subscription'): '32.00', ('Premium', 365, 'card'): '45.00',
        ('Premium', 365, 'alipay'): '239.00', ('Premium', 365, 'wechat'): '239.00',
        ('Premium', 36500, 'card'): '79.00', ('Premium', 36500, 'alipay'): '499.00', ('Premium', 36500, 'wechat'): '499.00'}
    lifetime = _options(client, auth_headers)['Premium', 36500, 'alipay']
    assert lifetime == {'method': 'alipay', 'currency': 'CNY', 'price': '499.00', 'priceAfter': '599.00',
                        'endsAt': prices.LIFETIME_PROMO_ENDS_MS}
    assert client.get('/payment/plans', headers=auth_headers).json['lifetime'] is False
    for plan, duration in (('AI', 365), ('Basic', 30), ('Premium', 90)):
        assert _create(client, auth_headers, plan, duration, 'alipay').status_code == 400, (plan, duration)
    assert _create(client, auth_headers, method='zpay').status_code == 400


def test_what_a_lifetime_member_can_buy(client, auth_headers):
    set_plan(LIFETIME)
    assert _prices(client, auth_headers) == {
        ('AI', 30, 'subscription'): '2.49', ('AI', 30, 'card'): '3.99', ('AI', 30, 'alipay'): '19.00', ('AI', 30, 'wechat'): '19.00',
        ('AI', 365, 'subscription'): '18.00', ('AI', 365, 'card'): '25.00',
        ('AI', 365, 'alipay'): '129.00', ('AI', 365, 'wechat'): '129.00',
        ('AI', 36500, 'card'): '39.00', ('AI', 36500, 'alipay'): '259.00', ('AI', 36500, 'wechat'): '259.00'}
    assert client.get('/payment/plans', headers=auth_headers).json['lifetime'] is True
    assert _create(client, auth_headers, 'Premium', 365, 'alipay').status_code == 400


def test_the_lifetime_offer_ends_at_the_end_of_february_beijing_time(client, auth_headers, monkeypatch):
    assert datetime.fromtimestamp(prices.LIFETIME_PROMO_ENDS_MS / 1000, timezone.utc) == \
        datetime(2027, 2, 28, 16, tzinfo=timezone.utc)
    monkeypatch.setattr(prices, '_now_ms', lambda: prices.LIFETIME_PROMO_ENDS_MS)
    options = _options(client, auth_headers)
    assert options['Premium', 36500, 'alipay'] == {'method': 'alipay', 'currency': 'CNY', 'price': '599.00'}
    assert options['Premium', 36500, 'card']['price'] == '99.00'
    assert order_field(_order(client, auth_headers, duration=36500), 'amount') == '599.00'
    set_plan(LIFETIME)
    options = _options(client, auth_headers)
    assert (options['AI', 36500, 'alipay']['price'], options['AI', 36500, 'card']['price']) == ('299.00', '49.00')


def test_a_closed_way_to_pay_takes_no_new_orders(client, auth_headers, redis):
    started = _order(client, auth_headers, duration=30)
    redis.hset(f'user:{TEST_EMAIL}', mapping={'email': TEST_EMAIL, 'role': 'admin'})
    reply = client.put('/payment/admin/methods', headers=auth_headers, json={'method': 'alipay', 'isOpen': False})
    state = {m['method']: m for m in reply.json['methods']}
    assert {m: s['isOpen'] for m, s in state.items()} == {'alipay': False, 'wechat': True, 'card': True, 'subscription': True}
    assert state['alipay']['updatedBy'] == TEST_EMAIL and state['alipay']['updatedAt']
    assert 'alipay' not in {key[2] for key in _options(client, auth_headers)}
    assert _create(client, auth_headers, duration=30, method='alipay').status_code == 503
    assert _create(client, auth_headers, duration=30, method='wechat').status_code == 200
    # What was being paid is granted all the same
    assert _pay(started, '39.00') and _days_left(get_plan()['expireTime']) == 30
    log = client.get('/payment/admin/audit', headers=auth_headers).json['events']
    assert [(e['actor'], e['detail']) for e in log if e['event'] == 'admin.payment_method'] == [
        (TEST_EMAIL, {'method': 'alipay', 'isOpen': False})]

    for method in methods.METHODS:
        methods.switch(method, False, TEST_EMAIL)
    plans = client.get('/payment/plans', headers=auth_headers).json['plans']
    assert [(p['duration'], p['options']) for p in plans] == [(30, []), (365, []), (36500, [])]
    client.put('/payment/admin/methods', headers=auth_headers, json={'method': 'card', 'isOpen': True})
    assert {key[2] for key in _options(client, auth_headers)} == {'card'}


def test_only_admins_switch_the_ways_to_pay(client, auth_headers, redis):
    redis.hset(f'user:{TEST_EMAIL}', mapping={'email': TEST_EMAIL})
    assert client.get('/payment/admin/methods', headers=auth_headers).status_code == 403
    assert client.put('/payment/admin/methods', headers=auth_headers, json={'method': 'card', 'isOpen': False}).status_code == 403
    assert methods.is_open('card')
    redis.hset(f'user:{TEST_EMAIL}', mapping={'role': 'admin'})
    for wrong in ({'method': 'zpay', 'isOpen': True}, {'method': 'card', 'isOpen': 'no'}, {}):
        assert client.put('/payment/admin/methods', headers=auth_headers, json=wrong).status_code == 400


def _change(client, headers, **data):
    return client.put('/payment/admin/prices', headers=headers, json={'list': 'CNY', 'plan': 'Premium', 'duration': 30, **data})


def test_an_admin_changes_a_price_for_new_orders(client, auth_headers, redis):
    before = _order(client, auth_headers, duration=30)
    redis.hset(f'user:{TEST_EMAIL}', mapping={'email': TEST_EMAIL, 'role': 'admin'})
    reply = _change(client, auth_headers, price='45')
    row = next(p for p in reply.json['prices'] if (p['list'], p['plan'], p['duration']) == ('CNY', 'Premium', 30))
    assert (row['price'], row['defaultPrice'], row['updatedBy']) == ('45.00', '39.00', TEST_EMAIL) and row['updatedAt']
    assert _change(client, auth_headers, list='USD_RENEWING', price=5.49).status_code == 200
    assert _change(client, auth_headers, duration=36500, price='699', offerPrice='399.5').status_code == 200
    shown = _options(client, auth_headers)
    assert (shown['Premium', 30, 'alipay']['price'], shown['Premium', 30, 'subscription']['price']) == ('45.00', '5.49')
    lifetime = shown['Premium', 36500, 'wechat']
    assert (lifetime['price'], lifetime['priceAfter']) == ('399.50', '699.00')
    assert shown['Premium', 30, 'card']['price'] == '6.99'
    assert order_field(_order(client, auth_headers, duration=30), 'amount') == '45.00'
    # The order from before is still paid with its own price
    assert _pay(before, '39.00')
    public = {(p['list'], p['plan'], p['duration']): p for p in client.get('/payment/prices').json['prices']}
    assert public['CNY', 'Premium', 30] == {'list': 'CNY', 'plan': 'Premium', 'duration': 30, 'price': '45.00'}
    assert public['CNY', 'Premium', 36500]['offerPrice'] == '399.50'
    # The same price again is no change
    _change(client, auth_headers, price='45.00')
    log = client.get('/payment/admin/audit', headers=auth_headers, query_string={'category': 'admin'}).json['events']
    assert [e['detail'] for e in log][::-1] == [
        {'list': 'CNY', 'plan': 'Premium', 'days': 30, 'priceFrom': '39.00', 'priceTo': '45.00'},
        {'list': 'USD_RENEWING', 'plan': 'Premium', 'days': 30, 'priceFrom': '4.99', 'priceTo': '5.49'},
        {'list': 'CNY', 'plan': 'Premium', 'days': 36500, 'priceFrom': '599.00', 'priceTo': '699.00',
         'offerFrom': '499.00', 'offerTo': '399.50'}]


def test_a_buyer_never_pays_another_price_than_the_one_shown(client, auth_headers):
    order = {'plan': 'Premium', 'duration': 30, 'method': 'alipay', 'price': '39.00'}
    assert client.post('/payment/orders', headers=auth_headers, json=order).status_code == 200
    prices.change('CNY', 'Premium', 30, '45', None, 'admin@example.test')
    reply = client.post('/payment/orders', headers=auth_headers, json=order)
    assert reply.status_code == 409 and reply.json['reason'] == 'price_changed'
    assert len(repository.list_user_orders(TEST_EMAIL)) == 1


def test_wrong_prices_are_refused(client, auth_headers, redis):
    redis.hset(f'user:{TEST_EMAIL}', mapping={'email': TEST_EMAIL})
    assert _change(client, auth_headers, price='45').status_code == 403
    assert client.get('/payment/admin/prices', headers=auth_headers).status_code == 403
    redis.hset(f'user:{TEST_EMAIL}', mapping={'role': 'admin'})
    for wrong in ({'price': '0'}, {'price': '-5'}, {'price': '0.5'}, {'price': '4.999'}, {'price': 'free'}, {'price': None}, {},
                  {'price': 'NaN'}, {'price': '10000'}, {'price': '5', 'duration': 90}, {'price': '5', 'list': 'EUR'},
                  {'price': '5', 'list': ['CNY']}, {'price': '99', 'list': 'USD_RENEWING', 'duration': 36500},
                  {'price': '300', 'duration': 36500, 'offerPrice': '301'}, {'price': '300', 'duration': 36500}):
        assert _change(client, auth_headers, **wrong).status_code == 400, wrong
    assert repository.changed_prices() == []


def test_paid_order_is_granted_once(client, auth_headers):
    order_id = _order(client, auth_headers)
    assert _pay(order_id, '239')
    expire = get_plan()['expireTime']
    assert _pay(order_id, '239.00') and get_plan()['expireTime'] == expire
    assert order_field(order_id, 'status') == 'paid' and order_field(order_id, 'trade_no') == f'T{order_id}'
    assert order_field(order_id, 'paid_at') > 0


def test_a_wrong_amount_is_not_granted(client, auth_headers):
    set_plan(LIFETIME)
    order_id = _order(client, auth_headers, 'AI')
    assert not _pay(order_id, '0.01')
    assert order_field(order_id, 'status') == 'pending' and entitlements.ai_expire_time(TEST_EMAIL) is None


def test_plan_update_failure_keeps_order_pending_for_retry(client, auth_headers, redis):
    order_id = _order(client, auth_headers)
    with mock.patch.object(orders, 'update_user_plan', side_effect=RuntimeError('boom')):
        assert not _pay(order_id, '239.00')
    assert order_field(order_id, 'status') == 'pending' and not redis.exists(f'order_lock:{order_id}')
    assert _pay(order_id, '239.00') and order_field(order_id, 'status') == 'paid'


def test_lifetime_offer_retry_grants_only_what_failed(client, auth_headers):
    order_id = _order(client, auth_headers, duration=36500)
    with mock.patch.object(orders.entitlements, 'grant_ai', side_effect=RuntimeError('boom')):
        assert not _pay(order_id, '499.00')
    assert order_field(order_id, 'status') == 'pending' and entitlements.is_lifetime(get_plan())
    expire_time = get_plan()['expireTime']
    assert _pay(order_id, '499.00')
    # The plan wasn't extended a second time
    assert get_plan()['expireTime'] == expire_time and entitlements.has_lifetime_ai(TEST_EMAIL)
    # Everything is lifetime now: nothing left to buy
    reply = client.get('/payment/plans', headers=auth_headers).json
    assert reply['plans'] == [] and reply['lifetime'] is True


def test_ai_pack_leaves_the_membership_alone(client, auth_headers):
    set_plan(LIFETIME)
    order_id = _order(client, auth_headers, 'AI')
    assert _pay(order_id, '129.00') and _pay(order_id, '129.00')
    assert _days_left(entitlements.ai_expire_time(TEST_EMAIL)) == 365 and get_plan() == LIFETIME
    assert _options(client, auth_headers)['AI', 365, 'alipay']['price'] == '129.00'  # the second year costs the same


def test_order_status_is_for_its_owner(client, auth_headers, redis, app):
    redis.hset(f'user:{TEST_EMAIL}', mapping={'email': TEST_EMAIL, 'password': 'x'})
    order_id = _order(client, auth_headers)
    _pay(order_id, '239.00')
    status = client.get(f'/payment/orders/{order_id}', headers=auth_headers).json
    assert status['status'] == 'paid' and status['userInfo']['plan']['name'] == 'Premium'
    assert 'password' not in status['userInfo']
    with app.app_context():
        other = {'Authorization': 'Bearer ' + create_access_token(identity='other@example.test')}
    assert client.get(f'/payment/orders/{order_id}', headers=other).status_code == 404
    assert client.get('/payment/orders', headers=other).json == {'orders': []}


def test_reconcile_grants_paid_and_expires_stale(client, auth_headers, pg):
    paid_id, stale_id = _order(client, auth_headers), _order(client, auth_headers)
    pg.execute("update billing.zpay_orders set created_at = %s where order_id = %s",
               (int(time.time() * 1000) - 2 * DAY_MS, stale_id))
    result = orders.reconcile_pending_orders('waffo', lambda order_id: {
        'status': 'paid' if order_id == paid_id else 'pending', 'trade_no': 'R', 'money': '239.00'})
    assert result == {'checked': 2, 'granted': 1}
    assert (order_field(paid_id, 'status'), order_field(stale_id, 'status')) == ('paid', 'expired')


def test_lock_is_only_released_by_owner(redis):
    token = orders.acquire_order_lock('L')
    assert token and orders.acquire_order_lock('L') is None
    orders.release_order_lock('L', 'not-the-owner')
    assert redis.get('order_lock:L') == token
    orders.release_order_lock('L', token)
    assert not redis.exists('order_lock:L')


def test_history_lists_user_orders(client, auth_headers):
    _order(client, auth_headers), _order(client, auth_headers, duration=30, method='card')
    history = client.get('/payment/orders', headers=auth_headers).json['orders']
    assert len(history) == 2 and history[0]['createdAt'] >= history[1]['createdAt']
    assert {(o['amount'], o['currency'], o['duration']) for o in history} == {('239.00', 'CNY', 365), ('6.99', 'USD', 30)}
