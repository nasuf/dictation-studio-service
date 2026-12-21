import time
from unittest import mock

from payments import zpay_service as pz
from conftest import TEST_EMAIL, get_plan, order_field

DAY_MS = 86400 * 1000


def _plan(redis):
    return get_plan()


def _status(redis, order_id):
    return order_field(order_id, 'status')


def _create(client, headers, plan='Premium', duration=365):
    resp = client.post('/zpay/create-order', headers=headers,
                       json={'plan': plan, 'duration': duration, 'payType': 'alipay'})
    assert resp.status_code == 200, resp.json
    return resp.json['orderId']


def _notify(client, order_id, money, status='TRADE_SUCCESS', key='testkey', pid='testpid'):
    params = {'pid': pid, 'trade_no': f'T{order_id}', 'out_trade_no': order_id, 'type': 'alipay',
              'name': 'n', 'money': money, 'trade_status': status, 'param': ''}
    params['sign'] = pz.generate_zpay_signature(params, key)
    params['sign_type'] = 'MD5'
    return client.get('/zpay/notify', query_string=params)


def _zpay_reply(**payload):
    resp = mock.Mock(status_code=200)
    resp.json.return_value = payload
    return resp


def test_signature_skips_empty_values():
    assert pz.generate_zpay_signature({'a': '1', 'b': '', 'c': None}, 'k') == \
        pz.generate_zpay_signature({'a': '1'}, 'k')


def test_amounts_compared_numerically():
    assert pz.amounts_match('19', '19.00')
    assert not pz.amounts_match('19', '0.01')
    assert not pz.amounts_match('19', None)


def test_notify_grants_plan_and_persists_order(client, auth_headers, redis):
    order_id = _create(client, auth_headers)
    assert _notify(client, order_id, '239.00').data == b'success'
    assert _plan(redis)['name'] == 'Premium'
    assert _status(redis, order_id) == 'paid'
    assert order_field(order_id, 'paid_at') > 0 and order_field(order_id, 'trade_no') == f'T{order_id}'


def test_duplicate_notify_does_not_grant_twice(client, auth_headers, redis):
    order_id = _create(client, auth_headers)
    _notify(client, order_id, '239.00')
    expire = _plan(redis)['expireTime']
    assert _notify(client, order_id, '239.00').data == b'success'
    assert _plan(redis)['expireTime'] == expire


def test_notify_rejects_bad_signature_wrong_pid_and_wrong_amount(client, auth_headers, redis):
    order_id = _create(client, auth_headers)
    assert _notify(client, order_id, '239.00', key='bad').status_code == 400
    assert _notify(client, order_id, '239.00', pid='other').status_code == 400
    assert _notify(client, order_id, '0.01').status_code == 500
    assert _status(redis, order_id) == 'pending'
    assert _plan(redis) is None


def test_plan_update_failure_keeps_order_pending_for_retry(client, auth_headers, redis):
    order_id = _create(client, auth_headers)
    with mock.patch.object(pz, 'update_user_plan', side_effect=RuntimeError('boom')):
        assert _notify(client, order_id, '239.00').status_code == 500
    assert _status(redis, order_id) == 'pending'
    assert not redis.exists(f'zpay_callback_lock:{order_id}')
    assert _notify(client, order_id, '239.00').data == b'success'
    assert _status(redis, order_id) == 'paid'


def test_failed_trade_status_never_downgrades_paid_order(client, auth_headers, redis):
    order_id = _create(client, auth_headers)
    _notify(client, order_id, '239.00')
    _notify(client, order_id, '239.00', status='TRADE_CLOSED')
    assert _status(redis, order_id) == 'paid'


def test_status_check_grants_once_when_zpay_reports_paid(client, auth_headers, redis):
    redis.hset(f'user:{TEST_EMAIL}', mapping={'email': TEST_EMAIL, 'password': 'x'})
    order_id = _create(client, auth_headers, 'Premium', 365)
    reply = _zpay_reply(code=1, status=1, trade_no='X', money='239.00')
    with mock.patch.object(pz.requests, 'get', return_value=reply):
        first = client.get(f'/zpay/order-status/{order_id}', headers=auth_headers).json
        client.get(f'/zpay/order-status/{order_id}', headers=auth_headers)
    assert first['status'] == 'paid' and first['userInfo']['plan']['name'] == 'Premium'
    assert 'password' not in first['userInfo']
    expire = _plan(redis)['expireTime']
    assert abs(expire - (int(time.time() * 1000) + 365 * DAY_MS)) < 60_000
    _notify(client, order_id, '239.00')
    assert _plan(redis)['expireTime'] == expire


def test_status_check_leaves_unpaid_order_pending(client, auth_headers, redis):
    order_id = _create(client, auth_headers)
    with mock.patch.object(pz.requests, 'get', return_value=_zpay_reply(code=1, status=0, money='239.00')):
        resp = client.get(f'/zpay/order-status/{order_id}', headers=auth_headers).json
    assert resp['status'] == 'pending'


def test_status_check_hides_other_users_orders(client, auth_headers, redis, app):
    from flask_jwt_extended import create_access_token
    order_id = _create(client, auth_headers)
    with app.app_context():
        other = {'Authorization': 'Bearer ' + create_access_token(identity='other@example.test')}
    assert client.get(f'/zpay/order-status/{order_id}', headers=other).status_code == 404


def test_reconcile_grants_paid_and_expires_stale(client, auth_headers, redis, pg):
    paid_id = _create(client, auth_headers)
    stale_id = _create(client, auth_headers)
    pg.execute("update billing.zpay_orders set created_at = %s where order_id = %s",
               (int(time.time() * 1000) - 2 * DAY_MS, stale_id))

    def fake_get(url, params, timeout):
        return _zpay_reply(code=1, status=1 if params['out_trade_no'] == paid_id else 0,
                           trade_no='R', money='239.00')

    with mock.patch.object(pz.requests, 'get', side_effect=fake_get):
        assert pz.reconcile_pending_zpay_orders() == {'checked': 2, 'granted': 1}
    assert _status(redis, paid_id) == 'paid'
    assert _status(redis, stale_id) == 'expired'


def test_lock_is_only_released_by_owner(redis):
    token = pz.acquire_order_lock('L')
    assert token and pz.acquire_order_lock('L') is None
    pz.release_order_lock('L', 'not-the-owner')
    assert redis.get('zpay_callback_lock:L') == token
    pz.release_order_lock('L', token)
    assert not redis.exists('zpay_callback_lock:L')


def test_history_lists_user_orders(client, auth_headers, redis):
    _create(client, auth_headers)
    _create(client, auth_headers)
    history = client.get('/zpay/history', headers=auth_headers).json
    assert history['count'] == 2
    assert history['orders'][0]['createdAt'] >= history['orders'][1]['createdAt']
    assert history['orders'][0]['amount'] == '239.00' and history['orders'][0]['duration'] == 365


def test_create_order_returns_503_when_unconfigured(client, auth_headers):
    with mock.patch.object(pz, 'ZPAY_KEY', None):
        resp = client.post('/zpay/create-order', headers=auth_headers,
                           json={'plan': 'Premium', 'duration': 365, 'payType': 'alipay'})
    assert resp.status_code == 503


LIFETIME = {'name': 'Premium', 'expireTime': 99999999999999}


def _products(client, headers):
    return {(p['plan'], p['duration']): p for p in client.get('/zpay/products', headers=headers).json['products']}


def test_non_lifetime_users_can_buy_memberships_only(client, auth_headers, redis):
    products = _products(client, auth_headers)
    assert {k: p['price'] for k, p in products.items()} == {('Premium', 365): '239.00', ('Premium', 36500): '369.00'}
    lifetime = products[('Premium', 36500)]
    assert lifetime['lifetime'] and lifetime['endsAt'] == pz.LIFETIME_PROMO_ENDS_MS and lifetime['priceAfter'] == '499.00'
    assert 'endsAt' not in products[('Premium', 365)]
    for plan, duration in (('AI', 365), ('Basic', 30), ('Basic', 90), ('Pro', 90), ('Basic', 365), ('Basic', 36500)):
        resp = client.post('/zpay/create-order', headers=auth_headers,
                           json={'plan': plan, 'duration': duration, 'payType': 'alipay'})
        assert resp.status_code == 400, (plan, duration)


def test_offer_ends_at_the_end_of_february_beijing_time():
    from datetime import datetime, timezone
    assert datetime.fromtimestamp(pz.LIFETIME_PROMO_ENDS_MS / 1000, timezone.utc) == \
        datetime(2027, 2, 28, 16, tzinfo=timezone.utc)


def test_lifetime_membership_is_at_the_regular_price_after_the_offer(client, auth_headers, redis):
    with mock.patch.object(pz, 'LIFETIME_PROMO_ENDS_MS', int(time.time() * 1000) - 1):
        products = _products(client, auth_headers)
        assert products[('Premium', 36500)] == {'plan': 'Premium', 'duration': 36500, 'price': '499.00',
                                                'kind': 'membership', 'lifetime': True}
        order_id = _create(client, auth_headers, 'Premium', 36500)
    assert order_field(order_id, 'amount') == '499.00'


def test_lifetime_offer_includes_lifetime_ai(client, auth_headers, redis):
    from conftest import set_plan
    from payments import entitlements
    set_plan({'name': 'Basic', 'expireTime': int(time.time() * 1000) + 10 * DAY_MS, 'isRecurring': False,
              'status': 'active'})
    order_id = _create(client, auth_headers, 'Premium', 36500)
    assert order_field(order_id, 'amount') == '369.00'
    assert _notify(client, order_id, '369.00').data == b'success'
    assert _notify(client, order_id, '369.00').data == b'success'
    plan = get_plan()
    assert plan['name'] == 'Premium' and entitlements.is_lifetime(plan)
    assert entitlements.ai_access(TEST_EMAIL) == 'ai_pack' and entitlements.has_lifetime_ai(TEST_EMAIL)
    # Everything is lifetime now: nothing left to buy
    assert client.get('/zpay/products', headers=auth_headers).json == {
        'products': [], 'currency': 'CNY', 'lifetime': True}


def test_lifetime_offer_retry_grants_only_what_failed(client, auth_headers, redis):
    from payments import entitlements
    order_id = _create(client, auth_headers, 'Premium', 36500)
    with mock.patch.object(pz.entitlements, 'grant_ai', side_effect=RuntimeError('boom')):
        assert _notify(client, order_id, '369.00').status_code == 500
    assert _status(redis, order_id) == 'pending' and entitlements.is_lifetime(get_plan())
    expire_time = get_plan()['expireTime']
    assert _notify(client, order_id, '369.00').data == b'success'
    # The plan wasn't extended a second time
    assert get_plan()['expireTime'] == expire_time
    assert entitlements.has_lifetime_ai(TEST_EMAIL)


def test_lifetime_member_buys_lifetime_ai(client, auth_headers, redis):
    from conftest import set_plan
    from payments import entitlements
    set_plan(LIFETIME)
    products = _products(client, auth_headers)
    assert products[('AI', 36500)]['price'] == '169.00' and products[('AI', 36500)]['lifetime']
    assert ('Premium', 36500) not in products
    order_id = _create(client, auth_headers, 'AI', 36500)
    assert _notify(client, order_id, '169.00').data == b'success'
    assert entitlements.has_lifetime_ai(TEST_EMAIL)
    assert get_plan() == LIFETIME
    assert _products(client, auth_headers) == {}


def test_lifetime_ai_is_at_the_regular_price_after_the_offer(client, auth_headers, redis):
    from conftest import set_plan
    set_plan(LIFETIME)
    with mock.patch.object(pz, 'LIFETIME_PROMO_ENDS_MS', int(time.time() * 1000) - 1):
        products = _products(client, auth_headers)
    assert {k: p['price'] for k, p in products.items()} == {('AI', 365): '79.00', ('AI', 36500): '229.00'}
    assert 'endsAt' not in products[('AI', 36500)]


def test_lifetime_member_buys_the_yearly_ai_pack(client, auth_headers, redis):
    from conftest import set_plan
    from payments import entitlements
    redis.hset(f'user:{TEST_EMAIL}', 'email', TEST_EMAIL)
    set_plan(LIFETIME)
    products = _products(client, auth_headers)
    assert {k: p['price'] for k, p in products.items()} == {('AI', 365): '79.00', ('AI', 36500): '169.00'}
    assert products[('AI', 36500)]['priceAfter'] == '229.00' and 'regularPrice' not in products[('AI', 365)]
    for plan, duration in (('AI', 30), ('Premium', 365), ('Basic', 30)):
        resp = client.post('/zpay/create-order', headers=auth_headers,
                           json={'plan': plan, 'duration': duration, 'payType': 'alipay'})
        assert resp.status_code == 400, (plan, duration)

    order_id = _create(client, auth_headers, 'AI', 365)
    assert order_field(order_id, 'amount') == '79.00'
    assert _notify(client, order_id, '79.00').data == b'success'
    assert _notify(client, order_id, '79.00').data == b'success'
    assert _status(redis, order_id) == 'paid'
    assert entitlements.ai_access(TEST_EMAIL) == 'ai_pack'
    assert abs(entitlements.ai_expire_time(TEST_EMAIL) - (int(time.time() * 1000) + 365 * DAY_MS)) < 60_000
    # The membership itself is untouched
    assert get_plan() == LIFETIME
    # The second year costs the same
    assert _products(client, auth_headers)[('AI', 365)]['price'] == '79.00'


def test_ai_pack_order_paid_with_the_wrong_amount_is_not_granted(client, auth_headers, redis):
    from conftest import set_plan
    from payments import entitlements
    set_plan(LIFETIME)
    order_id = _create(client, auth_headers, 'AI', 365)
    assert _notify(client, order_id, '0.01').status_code == 500
    assert _status(redis, order_id) == 'pending'
    assert entitlements.ai_expire_time(TEST_EMAIL) is None
