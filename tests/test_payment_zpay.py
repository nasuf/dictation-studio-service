import time
from unittest import mock

from payments import zpay_service as pz
from conftest import TEST_EMAIL, get_plan, order_field

DAY_MS = 86400 * 1000


def _plan(redis):
    return get_plan()


def _status(redis, order_id):
    return order_field(order_id, 'status')


def _create(client, headers, plan='Basic', duration=30):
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
    assert _notify(client, order_id, '19.00').data == b'success'
    assert _plan(redis)['name'] == 'Basic'
    assert _status(redis, order_id) == 'paid'
    assert order_field(order_id, 'paid_at') > 0 and order_field(order_id, 'trade_no') == f'T{order_id}'


def test_duplicate_notify_does_not_grant_twice(client, auth_headers, redis):
    order_id = _create(client, auth_headers)
    _notify(client, order_id, '19')
    expire = _plan(redis)['expireTime']
    assert _notify(client, order_id, '19').data == b'success'
    assert _plan(redis)['expireTime'] == expire


def test_notify_rejects_bad_signature_wrong_pid_and_wrong_amount(client, auth_headers, redis):
    order_id = _create(client, auth_headers)
    assert _notify(client, order_id, '19', key='bad').status_code == 400
    assert _notify(client, order_id, '19', pid='other').status_code == 400
    assert _notify(client, order_id, '0.01').status_code == 500
    assert _status(redis, order_id) == 'pending'
    assert _plan(redis) is None


def test_plan_update_failure_keeps_order_pending_for_retry(client, auth_headers, redis):
    order_id = _create(client, auth_headers)
    with mock.patch.object(pz, 'update_user_plan', side_effect=RuntimeError('boom')):
        assert _notify(client, order_id, '19').status_code == 500
    assert _status(redis, order_id) == 'pending'
    assert not redis.exists(f'zpay_callback_lock:{order_id}')
    assert _notify(client, order_id, '19').data == b'success'
    assert _status(redis, order_id) == 'paid'


def test_failed_trade_status_never_downgrades_paid_order(client, auth_headers, redis):
    order_id = _create(client, auth_headers)
    _notify(client, order_id, '19')
    _notify(client, order_id, '19', status='TRADE_CLOSED')
    assert _status(redis, order_id) == 'paid'


def test_status_check_grants_once_when_zpay_reports_paid(client, auth_headers, redis):
    redis.hset(f'user:{TEST_EMAIL}', mapping={'email': TEST_EMAIL, 'password': 'x'})
    order_id = _create(client, auth_headers, 'Pro', 90)
    reply = _zpay_reply(code=1, status=1, trade_no='X', money='49.00')
    with mock.patch.object(pz.requests, 'get', return_value=reply):
        first = client.get(f'/zpay/order-status/{order_id}', headers=auth_headers).json
        client.get(f'/zpay/order-status/{order_id}', headers=auth_headers)
    assert first['status'] == 'paid' and first['userInfo']['plan']['name'] == 'Pro'
    assert 'password' not in first['userInfo']
    expire = _plan(redis)['expireTime']
    assert abs(expire - (int(time.time() * 1000) + 90 * DAY_MS)) < 60_000
    _notify(client, order_id, '49.00')
    assert _plan(redis)['expireTime'] == expire


def test_status_check_leaves_unpaid_order_pending(client, auth_headers, redis):
    order_id = _create(client, auth_headers)
    with mock.patch.object(pz.requests, 'get', return_value=_zpay_reply(code=1, status=0, money='19')):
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
                           trade_no='R', money='19')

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
    assert history['orders'][0]['amount'] == '19' and history['orders'][0]['duration'] == 30


def test_create_order_returns_503_when_unconfigured(client, auth_headers):
    with mock.patch.object(pz, 'ZPAY_KEY', None):
        resp = client.post('/zpay/create-order', headers=auth_headers,
                           json={'plan': 'Basic', 'duration': 30, 'payType': 'alipay'})
    assert resp.status_code == 503
