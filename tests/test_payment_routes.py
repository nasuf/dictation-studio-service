"""Stripe endpoints and verification codes under /payment (Stripe calls are mocked)."""
import json
import time
from types import SimpleNamespace
from unittest import mock

import stripe
from flask_jwt_extended import create_access_token

from conftest import TEST_EMAIL, code_exists, get_plan, plan_history, set_plan

DAY_MS = 86400 * 1000
ADMIN_EMAIL = 'admin@example.test'


def _admin_headers(app, redis):
    redis.hset(f'user:{ADMIN_EMAIL}', mapping={'role': 'Admin'})
    with app.app_context():
        return {'Authorization': 'Bearer ' + create_access_token(identity=ADMIN_EMAIL)}


def _plan(redis, email=TEST_EMAIL):
    return get_plan(email)


def test_generated_code_can_be_redeemed_once(app, client, redis, auth_headers):
    resp = client.post('/payment/generate-code', headers=_admin_headers(app, redis), json={'duration': '60days'})
    assert resp.status_code == 200, resp.json
    code = resp.json['code']
    assert resp.json['expires_in'] > 0

    listed = client.get('/payment/verification-codes', headers=_admin_headers(app, redis)).json
    assert listed['count'] == 1
    assert listed['codes'][0]['full_code'] == code
    assert listed['codes'][0]['days'] == 60 and listed['codes'][0]['duration'] == '60days'

    redis.hset(f'user:{TEST_EMAIL}', 'email', TEST_EMAIL)
    resp = client.post('/payment/verify-code', headers=auth_headers, json={'code': code})
    assert resp.status_code == 200, resp.json
    plan = _plan(redis)
    assert plan['name'] == 'Premium'
    assert abs(plan['expireTime'] - (int(time.time() * 1000) + 60 * DAY_MS)) < 60_000
    assert client.post('/payment/verify-code', headers=auth_headers, json={'code': code}).status_code == 404


def test_verify_code_rejects_bad_codes(app, client, redis, auth_headers):
    code = client.post('/payment/generate-code', headers=_admin_headers(app, redis),
                       json={'duration': '30days'}).json['code']
    random_part = code.split('-')[0]
    assert client.post('/payment/verify-code', headers=auth_headers, json={'code': 'nodash'}).status_code == 400
    assert client.post('/payment/verify-code', headers=auth_headers,
                       json={'code': f'{random_part}-00000000'}).status_code == 400
    assert client.post('/payment/verify-code', headers=auth_headers,
                       json={'code': 'unknown-00000000'}).status_code == 404
    assert code_exists(random_part)


def test_generate_code_validates_input_and_role(app, client, redis, auth_headers):
    admin = _admin_headers(app, redis)
    redis.hset(f'user:{TEST_EMAIL}', 'role', 'User')
    assert client.post('/payment/generate-code', headers=admin, json={'duration': '7days'}).status_code == 400
    assert client.post('/payment/generate-custom-code', headers=admin, json={'days': 0}).status_code == 400
    assert client.post('/payment/generate-code', headers=auth_headers, json={'duration': '30days'}).status_code == 403
    assert client.get('/payment/verification-codes', headers=auth_headers).status_code == 403


def test_custom_code_assigns_its_days(app, client, redis):
    admin = _admin_headers(app, redis)
    code = client.post('/payment/generate-custom-code', headers=admin, json={'days': 45}).json['code']
    redis.hset(f'user:{TEST_EMAIL}', 'email', TEST_EMAIL)
    resp = client.post('/payment/assign-code', headers=admin, json={'code': code, 'userEmail': TEST_EMAIL})
    assert resp.status_code == 200, resp.json
    plan = _plan(redis)
    assert plan['name'] == 'Basic'
    assert abs(plan['expireTime'] - (int(time.time() * 1000) + 45 * DAY_MS)) < 60_000
    history = plan_history()
    assert history[-1]['code'] == code and history[-1]['source'] == 'code'


def test_assign_code_to_unknown_user_is_404(app, client, redis):
    admin = _admin_headers(app, redis)
    code = client.post('/payment/generate-code', headers=admin, json={'duration': '30days'}).json['code']
    resp = client.post('/payment/assign-code', headers=admin, json={'code': code, 'userEmail': 'nobody@example.test'})
    assert resp.status_code == 404


def test_create_session_uses_plan_price_and_metadata(client, auth_headers):
    session = SimpleNamespace(id='cs_1', url='https://stripe.test/cs_1')
    with mock.patch.object(stripe.checkout.Session, 'create', return_value=session) as create:
        resp = client.post('/payment/create-session', headers=auth_headers,
                           json={'plan': 'Pro', 'duration': 30, 'isRecurring': True})
    assert resp.status_code == 200, resp.json
    assert resp.json == {'sessionId': 'cs_1', 'url': 'https://stripe.test/cs_1'}
    kwargs = create.call_args.kwargs
    assert kwargs['mode'] == 'subscription'
    assert kwargs['line_items'][0]['price'] == 'price_1QKKRaIIAqSdCVKT95VKqeru'
    assert kwargs['metadata'] == {'user_email': TEST_EMAIL, 'plan': 'Pro', 'duration': '30', 'isRecurring': 'True'}


def test_create_session_rejects_unknown_plan(client, auth_headers):
    resp = client.post('/payment/create-session', headers=auth_headers,
                       json={'plan': 'Gold', 'duration': 30, 'isRecurring': False})
    assert resp.status_code == 400


class _Session(dict):
    """Stripe objects support both attribute and item access."""
    __getattr__ = dict.__getitem__


def _webhook_event(payment_status='paid', **metadata):
    session = _Session(id='cs_1', payment_status=payment_status, metadata=metadata)
    return {'type': 'checkout.session.completed', 'data': {'object': session}}


def test_webhook_grants_plan_for_paid_session(client, redis):
    event = _webhook_event(user_email=TEST_EMAIL, plan='Pro', duration='60', isRecurring='False')
    with mock.patch.object(stripe.Webhook, 'construct_event', return_value=event):
        resp = client.post('/payment/webhook', data=b'{}', headers={'Stripe-Signature': 'sig'})
    assert resp.status_code == 200, resp.json
    plan = _plan(redis)
    assert plan['name'] == 'Pro'
    assert abs(plan['expireTime'] - (int(time.time() * 1000) + 60 * DAY_MS)) < 60_000


def test_webhook_ignores_unpaid_and_rejects_bad_signature(client, redis):
    event = _webhook_event('unpaid', user_email=TEST_EMAIL, plan='Pro', duration='60')
    with mock.patch.object(stripe.Webhook, 'construct_event', return_value=event):
        assert client.post('/payment/webhook', data=b'{}').status_code == 200
    assert not redis.exists(f'user:{TEST_EMAIL}')
    bad = stripe.error.SignatureVerificationError('bad', 'sig')
    with mock.patch.object(stripe.Webhook, 'construct_event', side_effect=bad):
        assert client.post('/payment/webhook', data=b'{}').status_code == 400


def test_verify_session_returns_user_info_without_password(client, redis, auth_headers):
    redis.hset(f'user:{TEST_EMAIL}', mapping={'plan': json.dumps({'name': 'Stale'}), 'username': 'u', 'password': 'x'})
    set_plan({'name': 'Pro'})
    session = SimpleNamespace(payment_status='paid', metadata={'user_email': TEST_EMAIL})
    with mock.patch.object(stripe.checkout.Session, 'retrieve', return_value=session):
        resp = client.post('/payment/verify-session/cs_1', headers=auth_headers)
    assert resp.status_code == 200, resp.json
    assert resp.json == {'status': 'paid', 'userInfo': {'plan': {'name': 'Pro'}, 'username': 'u'}}


def test_cancel_subscription_moves_next_payment_to_expire_time(client, redis, auth_headers):
    next_payment = int(time.time() * 1000) + 10 * DAY_MS
    redis.hset(f'user:{TEST_EMAIL}', 'email', TEST_EMAIL)
    set_plan({'name': 'Pro', 'isRecurring': True, 'nextPaymentTime': next_payment, 'expireTime': None})
    customers = SimpleNamespace(data=[SimpleNamespace(id='cus_1')])
    subs = SimpleNamespace(data=[SimpleNamespace(id='sub_1')])
    with mock.patch.object(stripe.Customer, 'list', return_value=customers), \
            mock.patch.object(stripe.Subscription, 'list', return_value=subs), \
            mock.patch.object(stripe.Subscription, 'modify') as modify:
        resp = client.post('/payment/cancel-subscription', headers=auth_headers)
    assert resp.status_code == 200, resp.json
    modify.assert_called_once_with('sub_1', cancel_at_period_end=True)
    plan = _plan(redis)
    assert plan['status'] == 'cancelled' and plan['expireTime'] == next_payment
    assert 'nextPaymentTime' not in plan and plan['cancelledAt'] > 0


def test_cancel_subscription_without_recurring_plan_is_404(client, redis, auth_headers):
    redis.hset(f'user:{TEST_EMAIL}', 'email', TEST_EMAIL)
    set_plan({'name': 'Pro', 'isRecurring': False})
    assert client.post('/payment/cancel-subscription', headers=auth_headers).status_code == 404
    redis.delete(f'user:{TEST_EMAIL}')
    assert client.post('/payment/cancel-subscription', headers=auth_headers).status_code == 404
