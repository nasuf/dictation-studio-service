"""Orders on Waffo's checkout: signing, who may buy, and turning a paid order into a plan exactly once.
Subscriptions have their own file, test_waffo_subscriptions.py."""
import base64
import hashlib
import json
import time

import pytest
import requests
from conftest import TEST_EMAIL, get_plan, order_field, plan_history
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

import config
from core import waffo
from payments import entitlements, prices, repository, waffo_service


class Reply:
    def __init__(self, data, status=200, headers=None):
        self.status_code, self._data, self.headers = status, data, headers or {}

    def json(self):
        return self._data


@pytest.fixture
def api(monkeypatch, waffo_env):
    """Answers for Waffo's API by path; records what was sent."""
    state = {'sent': [], 'payments': []}

    def post(url, data, headers, timeout):
        body = json.loads(data)
        state['sent'].append((url, body, headers, data))
        if url.endswith('/graphql'):
            return Reply({'data': {'payments': state['payments']}})
        return Reply({'data': {'sessionId': 'cs_1', 'checkoutUrl': 'https://pancake.waffo.ai/checkout/cs_1'}})
    monkeypatch.setattr(requests, 'post', post)
    return state


@pytest.fixture
def admin(redis):
    redis.hset(f'user:{TEST_EMAIL}', mapping={'email': TEST_EMAIL, 'role': '"Admin"'})


def _create(client, headers, plan='Premium', duration=36500, method=None):
    """By default a month or a year is a subscription, and a lifetime is paid by card."""
    method = method or ('card' if duration == 36500 else 'subscription')
    return client.post('/payment/orders', headers=headers,
                       json={'plan': plan, 'duration': duration, 'method': method, 'language': 'zh'})


def _options(client, headers):
    """{(plan, duration, method): option} on the plans page."""
    plans = client.get('/payment/plans', headers=headers).json['plans']
    return {(p['plan'], p['duration'], o['method']): o for p in plans for o in p['options']}


def _event(order_id, subtotal='79.00', kind='order.completed', **changes):
    data = {'orderMerchantExternalId': order_id, 'currency': 'USD', 'paymentId': 'PAY_1', 'chargedAmount': '64.90',
            'listPrice': {'subtotal': subtotal, 'taxAmount': '5.90', 'total': '64.90'}}
    data.update(changes.pop('data', {}))
    return {'eventType': kind, 'eventId': 'PAY_1', 'storeId': 'STO_test', 'mode': 'test', 'data': data, **changes}


def _send(client, key, event, *, at=None, tamper=False):
    raw = json.dumps(event).encode()
    stamp = str(at or int(time.time() * 1000))
    signature = base64.b64encode(key.sign(f'{stamp}.'.encode() + raw, padding.PKCS1v15(), hashes.SHA256())).decode()
    return client.post('/waffo/webhook', data=raw + (b' ' if tamper else b''), content_type='application/json',
                       headers={'X-Waffo-Signature': f't={stamp},v1={signature}'})


def test_requests_are_signed_over_the_exact_body(api, waffo_env):
    waffo.post('/v1/actions/test', {'prompt': '你好'})
    url, body, headers, raw = api['sent'][0]
    assert url == 'https://api.waffo.ai/v1/actions/test' and body == {'prompt': '你好'}
    digest = base64.b64encode(hashlib.sha256(raw).digest()).decode()
    message = f"POST\n/v1/actions/test\n{headers['X-Timestamp']}\n{digest}".encode()
    waffo_env.public_key().verify(base64.b64decode(headers['X-Signature']), message, padding.PKCS1v15(), hashes.SHA256())


def test_keys_work_without_their_pem_lines(api, waffo_env, monkeypatch):
    for name in ('WAFFO_PRIVATE_KEY', 'WAFFO_WEBHOOK_PUBLIC_KEY'):
        pem = getattr(config, name).replace('\\n', '\n')
        monkeypatch.setattr(config, name, ''.join(line for line in pem.splitlines() if not line.startswith('---')))
    waffo.post('/v1/x', {})
    stamp = str(int(time.time() * 1000))
    signature = base64.b64encode(waffo_env.sign(f'{stamp}.x'.encode(), padding.PKCS1v15(), hashes.SHA256())).decode()
    assert waffo.verify_webhook(b'x', f't={stamp},v1={signature}')


def test_a_bad_key_never_shows_in_the_error(monkeypatch, waffo_env):
    monkeypatch.setattr(config, 'WAFFO_PRIVATE_KEY', 'SECRET-NOT-A-KEY')
    with pytest.raises(waffo.WaffoError) as error:
        waffo.post('/v1/x', {})
    assert 'SECRET' not in str(error.value)


def test_off_without_configuration(client, auth_headers, admin):
    assert _options(client, auth_headers) == {}
    assert _create(client, auth_headers).status_code == 503
    assert client.post('/waffo/webhook', data=b'{}').status_code == 401


def test_test_mode_is_for_admins_only(client, auth_headers, api, redis):
    redis.hset(f'user:{TEST_EMAIL}', mapping={'email': TEST_EMAIL})
    assert _options(client, auth_headers) == {}
    assert _create(client, auth_headers).status_code == 503
    assert not api['sent']


def test_real_payments_can_be_closed_to_all_but_admins(client, auth_headers, api, redis, monkeypatch):
    def enabled():
        return bool(_options(client, auth_headers))
    monkeypatch.setattr(config, 'WAFFO_ENVIRONMENT', 'prod')
    monkeypatch.setattr(config, 'WAFFO_OPEN', False)
    redis.hset(f'user:{TEST_EMAIL}', mapping={'email': TEST_EMAIL})
    assert enabled() is False and _create(client, auth_headers).status_code == 503
    redis.hset(f'user:{TEST_EMAIL}', mapping={'role': 'admin'})
    assert enabled() is True
    redis.hdel(f'user:{TEST_EMAIL}', 'role')
    monkeypatch.setattr(config, 'WAFFO_OPEN', True)
    assert enabled() is True
    monkeypatch.setattr(config, 'WAFFO_WEBHOOK_PUBLIC_KEY', None)
    assert enabled() is False


def test_every_product_has_an_id():
    for method, ids in (('subscription', waffo_service.SUBSCRIPTION_IDS), ('card', waffo_service.ONCE_IDS),
                        ('alipay', waffo_service.ONCE_IDS), ('wechat', waffo_service.ONCE_IDS)):
        for kind in ('membership', 'ai_pack'):
            for p in prices.priced(kind, None, waffo_service.PRICES[method], prices.DEFAULTS):
                assert ids[p['plan'], p['duration']], (method, p)


@pytest.mark.parametrize('method', ['alipay', 'wechat'])
def test_alipay_and_wechat_are_paid_once_in_cny(client, auth_headers, api, admin, waffo_env, method):
    reply = _create(client, auth_headers, duration=365, method=method).json
    assert (reply['amount'], reply['currency']) == ('239.00', 'CNY')
    session = api['sent'][0][1]
    assert session['productId'] == waffo_service.ONCE_IDS['Premium', 365] and session['currency'] == 'CNY'
    assert session['includePaymentMethods'] == [method]
    # What is shown is what is paid: any tax is inside it
    assert session['priceSnapshot'] == {'amount': '239.00', 'taxIncluded': True, 'taxCategory': 'saas'}
    paid = {'currency': 'CNY', 'listPrice': {'subtotal': '225.47', 'taxAmount': '13.53', 'total': '239.00'}}
    assert _send(client, waffo_env, _event(reply['orderId'], data={**paid, 'listPrice': {'total': '1.00'}})).status_code == 503
    assert _send(client, waffo_env, _event(reply['orderId'], data=paid)).status_code == 200
    days = round((get_plan()['expireTime'] - time.time() * 1000) / 86400000)
    assert order_field(reply['orderId'], 'pay_type') == method and days == 365


def test_a_month_by_card_is_paid_once(client, auth_headers, api, admin):
    reply = _create(client, auth_headers, duration=30, method='card').json
    assert (reply['amount'], reply['currency']) == ('6.99', 'USD')
    session = api['sent'][0][1]
    assert session['productId'] == waffo_service.ONCE_IDS['Premium', 30] and 'includePaymentMethods' not in session


def test_order_locks_our_price_and_is_stored_in_usd(client, auth_headers, api, admin):
    reply = _create(client, auth_headers)
    assert reply.status_code == 200 and reply.json['currency'] == 'USD' and reply.json['amount'] == '79.00'
    _, session, headers, _ = api['sent'][0]
    assert session['priceSnapshot'] == {'amount': '79.00', 'taxIncluded': False, 'taxCategory': 'saas'}
    assert session['orderMerchantExternalId'] == reply.json['orderId']
    assert session['language'] == 'zh-Hans' and session['allowPromotionCodes'] is False
    assert reply.json['orderId'] in headers['X-Idempotency-Key']
    order = repository.get_order(reply.json['orderId'])
    assert (order['provider'], order['currency'], order['status']) == ('waffo', 'USD', 'pending')
    assert _create(client, auth_headers, plan='Basic').status_code == 400
    assert client.post('/payment/orders', data='x', headers=auth_headers).status_code == 400


def test_webhook_grants_once_whatever_the_tax(client, auth_headers, api, admin, waffo_env):
    order_id = _create(client, auth_headers).json['orderId']
    for _ in range(2):
        assert _send(client, waffo_env, _event(order_id)).status_code == 200
    assert get_plan()['name'] == 'Premium'
    assert [(h['order_id'], h['source']) for h in plan_history()] == [(order_id, 'waffo_order')]
    assert order_field(order_id, 'status') == 'paid' and order_field(order_id, 'trade_no') == 'PAY_1'


def test_lifetime_order_includes_lifetime_ai(client, auth_headers, api, admin, waffo_env):
    created = _create(client, auth_headers, duration=36500).json
    assert _send(client, waffo_env, _event(created['orderId'], created['amount'])).status_code == 200
    assert entitlements.is_lifetime(get_plan()) and entitlements.has_lifetime_ai(TEST_EMAIL)


def test_webhook_refuses_what_it_cannot_trust(client, auth_headers, api, admin, waffo_env):
    order_id = _create(client, auth_headers).json['orderId']
    good = _event(order_id)
    assert _send(client, waffo_env, good, tamper=True).status_code == 401
    assert _send(client, waffo_env, good, at=int(time.time() * 1000) - 46 * 60_000).status_code == 401
    assert client.post('/waffo/webhook', data=json.dumps(good)).status_code == 401
    assert _send(client, waffo_env, {**good, 'mode': 'prod'}).status_code == 403
    assert _send(client, waffo_env, {**good, 'storeId': 'STO_other'}).status_code == 403
    assert _send(client, waffo_env, _event(order_id, '1.00')).status_code == 503
    assert _send(client, waffo_env, ['not an event']).status_code == 400
    assert order_field(order_id, 'status') == 'pending' and get_plan() is None


def test_other_events_change_nothing(client, auth_headers, api, admin, waffo_env):
    order_id = _create(client, auth_headers).json['orderId']
    for event in (_event('DS_OTHER_1'), _event(None), _event(order_id, kind='checkout.completed'),
                  _event(order_id, kind='refund.succeeded')):
        assert _send(client, waffo_env, event).status_code == 200
    assert order_field(order_id, 'status') == 'pending'


def test_payment_in_a_wallets_own_currency_counts(client, auth_headers, api, admin, waffo_env):
    order_id = _create(client, auth_headers).json['orderId']
    assert _send(client, waffo_env, _event(order_id, '262.00', data={'currency': 'CNY'})).status_code == 200
    assert order_field(order_id, 'status') == 'paid'


def test_status_check_and_reconcile_cover_a_lost_webhook(client, auth_headers, api, admin):
    first, second = (_create(client, auth_headers).json['orderId'] for _ in range(2))
    path = f'/payment/orders/{first}'
    assert client.get(path, headers=auth_headers).json['status'] == 'pending'
    api['payments'] = [{'id': 'PAY_9', 'snapshotAmountDetails': {'subtotal': '79.00', 'currency': 'USD'}}]
    status = client.get(path, headers=auth_headers).json
    assert status['status'] == 'paid' and status['currency'] == 'USD' and status['userInfo']['plan']['name'] == 'Premium'
    assert waffo_service.reconcile_pending_orders() == {'checked': 1, 'granted': 1, 'rewarded': 0}
    assert order_field(second, 'paid_source') == 'reconcile'


def test_checkout_failure_leaves_no_order(client, auth_headers, waffo_env, admin, monkeypatch):
    monkeypatch.setattr(requests, 'post', lambda *a, **k: Reply({'data': None, 'errors': [{'message': 'no'}]}, 400))
    assert _create(client, auth_headers).status_code == 503
    assert repository.list_user_orders(TEST_EMAIL) == []


def test_revenue_keeps_the_currencies_apart(client, auth_headers, api, admin, waffo_env):
    order_id = _create(client, auth_headers).json['orderId']
    _send(client, waffo_env, _event(order_id))
    overview = repository.admin_billing_overview()
    assert (overview['paid_orders'], overview['revenue'], float(overview['revenue_usd'])) == (1, '0', 79.0)
    member = repository.admin_list_members()[0]
    assert (float(member['paid_total']), float(member['paid_total_usd'])) == (0, 79.0)
