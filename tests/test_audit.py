"""The billing audit trail: an order can be followed from its creation to its end, and nothing secret is in it."""
import json

import psycopg
import pytest
from conftest import TEST_EMAIL
from test_waffo import _create, _event, _send, api, admin  # noqa: F401
from test_waffo_subscriptions import _payment, _subscribe, send, shop  # noqa: F401

from payments import audit, codes, plans, repository, waffo_service


@pytest.fixture
def trail(client, auth_headers):
    def read(**params):
        reply = client.get('/payment/admin/audit', headers=auth_headers, query_string=params)
        assert reply.status_code == 200, reply.json
        return reply.json['events']
    return read


def _names(events):
    return [e['event'] for e in reversed(events)]


def test_a_subscription_from_start_to_end(client, auth_headers, shop, send, trail):  # noqa: F811
    order_id = _subscribe(client, auth_headers, shop, send)
    shop['subscription']['payments'].insert(0, _payment(2))
    shop['subscription']['currentPeriodEnd'] = '2099-02-27T07:02:15.000Z'
    send('payment_succeeded', order_id, 'PAY_2')
    send('renewed', order_id)
    client.post('/waffo/subscriptions/ORD_1/cancel', headers=auth_headers)
    shop['subscription']['status'] = 'canceled'
    send('canceled', order_id)
    # The search by the first order id finds the renewals' orders too
    events = trail(search=order_id)
    assert _names(events) == [
        'order.created', 'subscription.started', 'membership.granted', 'order.paid', 'webhook.subscription.payment_succeeded',
        'subscription.renewed', 'membership.granted', 'order.paid', 'webhook.subscription.payment_succeeded',
        'webhook.subscription.renewed', 'subscription.cancel_requested', 'subscription.canceled', 'webhook.subscription.canceled']
    assert all(e['email'] == TEST_EMAIL for e in events)
    by_name = {e['event']: e for e in events}
    assert by_name['subscription.cancel_requested']['source'] == 'user'
    assert by_name['subscription.canceled']['detail']['before'] == 'canceling'
    assert by_name['order.created']['detail'] == {
        'provider': 'waffo', 'method': 'subscription', 'plan': 'Premium', 'days': 30, 'amount': '4.99', 'currency': 'USD'}
    assert _names(trail(search='PAY_2')) == ['order.paid', 'webhook.subscription.payment_succeeded']
    assert 'webhook.subscription.canceled' in _names(trail(search='ORD_1'))


def test_problems_stand_out_and_do_not_pile_up(client, auth_headers, shop, send, trail):  # noqa: F811
    order_id = _create(client, auth_headers, duration=30).json['orderId']
    shop['subscription']['payments'] = [_payment(1, subtotal='0.01')]
    for _ in range(3):
        waffo_service.reconcile_pending_orders()
    problems = trail(problems='1')
    assert [(e['event'], e['outcome'], e['orderId']) for e in problems] == [('order.paid', 'refused', order_id)]
    assert problems[0]['detail'] == {'reason': 'amount mismatch', 'expected': '4.99', 'received': '0.01', 'paymentId': 'PAY_1'}
    assert send('payment_succeeded', order_id, 'PAY_1') == 503
    assert trail(problems='1')[0]['outcome'] == 'failed'


def test_refunds_and_foreign_events_are_kept(client, auth_headers, api, admin, waffo_env, trail):  # noqa: F811
    order_id = _create(client, auth_headers).json['orderId']
    _send(client, waffo_env, _event(order_id, kind='refund.succeeded', data={'refundedAmount': '59.00', 'refundReason': 'asked'}))
    _send(client, waffo_env, _event('SOMETHING_ELSE'))
    _send(client, waffo_env, {**_event(order_id), 'storeId': 'STO_other'})
    refused, foreign, refund = trail(category='webhook')
    assert (refund['event'], refund['outcome'], refund['detail']['amount'], refund['detail']['reason']) == (
        'webhook.refund.succeeded', 'ok', '59.00', 'asked')
    assert (foreign['outcome'], foreign['email']) == ('ignored', None)
    assert refused['outcome'] == 'failed'
    # An unsigned request leaves nothing: anyone could fill the table
    assert client.post('/waffo/webhook', data=json.dumps(_event(order_id))).status_code == 401
    assert len(trail(category='webhook')) == 3


def test_nothing_secret_is_recorded(client, auth_headers, api, admin, waffo_env, trail):  # noqa: F811
    order = _create(client, auth_headers).json
    _send(client, waffo_env, _event(order['orderId'], data={'paymentLast4': '4242', 'billingDetail': {'country': 'JP'}}))
    code = codes.generate_code('30days', 30, 'boss@example.test')
    text = json.dumps(trail())
    for secret in (order['paymentUrl'], 'cs_1', '4242', 'billingDetail', code):
        assert secret not in text
    created = trail(category='admin')[0]
    assert (created['actor'], created['detail']) == ('boss@example.test', {'days': 30, 'codeStart': code[:4]})


def test_admin_changes_name_the_admin(redis, trail, admin):  # noqa: F811
    from auth import user_admin_service
    redis.hset('user:someone@example.test', mapping={'email': 'someone@example.test'})
    user_admin_service.set_plans(['someone@example.test'], 'Premium', 30, 'boss@example.test')
    user_admin_service.set_roles(['someone@example.test'], 'admin', 'boss@example.test')
    events = trail(search='someone', category='admin')
    assert [(e['event'], e['actor']) for e in events] == [('admin.set_role', 'boss@example.test'), ('admin.set_plan', 'boss@example.test')]


def test_only_admins_read_it_and_nobody_rewrites_it(client, auth_headers, redis, pg):
    redis.hset(f'user:{TEST_EMAIL}', mapping={'email': TEST_EMAIL})
    assert client.get('/payment/admin/audit', headers=auth_headers).status_code == 403
    audit.record('order.created', 'user', order_id='X')
    for statement in ("update billing.audit_events set outcome = 'failed'", 'delete from billing.audit_events'):
        with pytest.raises(psycopg.errors.RaiseException):
            pg.execute(statement)


def test_a_failing_trail_never_stops_a_payment(client, auth_headers, api, admin, waffo_env, monkeypatch):  # noqa: F811
    def broken(*args):
        raise RuntimeError('no database')
    monkeypatch.setattr(repository, 'save_audit_event', broken)
    order_id = _create(client, auth_headers).json['orderId']
    assert _send(client, waffo_env, _event(order_id)).status_code == 200
    assert repository.get_order(order_id)['status'] == 'paid'


def test_pages_and_filters(client, auth_headers, admin, trail):  # noqa: F811
    for i in range(5):
        audit.record('order.created', 'user', email=TEST_EMAIL, order_id=f'O{i}')
    plans.update_user_plan(TEST_EMAIL, 'Premium', 30)
    page = client.get('/payment/admin/audit', headers=auth_headers, query_string={'category': 'order', 'limit': 2, 'offset': 2}).json
    assert page['total'] == 5 and [e['orderId'] for e in page['events']] == ['O2', 'O1']
    assert client.get('/payment/admin/audit', headers=auth_headers, query_string={'category': 'x'}).status_code == 400
