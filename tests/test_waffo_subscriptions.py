"""Monthly and yearly payments in USD that renew: every payment grants its days once, whatever webhooks arrive."""
import time

import pytest
import requests
from conftest import TEST_EMAIL, get_plan, plan_history
from test_waffo import Reply, _create, _options, _send

import config
from payments import entitlements, plans, prices, referrals, repository, subscriptions, waffo_service

DAY = 86400000
INVITER = 'inviter@example.test'


def _payment(number, subtotal='4.99', discount='0.00', status='succeeded', tax='0.00', currency='USD'):
    total = f'{float(subtotal) - float(discount) + float(tax):.2f}'
    return {'id': f'PAY_{number}', 'status': status, 'periodNumber': number, 'createdAt': f'2026-12-{number:02}T00:00:00Z',
            'snapshotAmountDetails': {'currency': currency, 'subtotal': subtotal, 'taxAmount': tax, 'total': total}}


@pytest.fixture
def shop(monkeypatch, waffo_env, redis):
    """Waffo with one subscription, which the tests change; the user is an admin (test mode)."""
    redis.hset(f'user:{TEST_EMAIL}', mapping={'email': TEST_EMAIL, 'role': 'admin'})
    state = {'sessions': [], 'cancelled': [], 'down': False,
             'coupons': [{'id': f'CPN_{left}', 'name': name, 'status': 'active'}
                         for left, name in waffo_service.INVITE_COUPONS.items()],
             'subscription': {'id': 'ORD_1', 'status': 'active', 'currentPeriodEnd': '2099-01-27T07:02:15.000Z', 'payments': []}}

    def post(url, data, headers, timeout):
        import json
        body = json.loads(data)
        if state['down']:
            return Reply({'errors': [{'message': 'down'}]}, 500)
        if url.endswith('/graphql'):
            if 'subscriptionOrders' in body['query']:
                return Reply({'data': {'subscriptionOrders': [state['subscription']]}})
            if 'coupons' in body['query']:
                return Reply({'data': {'coupons': state['coupons']}})
            return Reply({'data': {'payments': []}})
        if url.endswith('/cancel-order'):
            state['cancelled'].append(body['orderId'])
            state['subscription']['status'] = 'canceling'
            return Reply({'data': {'orderId': body['orderId'], 'status': 'canceling'}})
        state['sessions'].append(body)
        return Reply({'data': {'sessionId': 'cs_1', 'checkoutUrl': 'https://pancake.waffo.ai/checkout/cs_1'}})
    monkeypatch.setattr(requests, 'post', post)
    return state


@pytest.fixture
def send(client, waffo_env):
    def deliver(kind, order_id, payment_id=None):
        return _send(client, waffo_env, {
            'eventType': f'subscription.{kind}', 'storeId': 'STO_test', 'mode': 'test',
            'data': {'orderMerchantExternalId': order_id, 'orderId': 'ORD_1', 'paymentId': payment_id}}).status_code
    return deliver


def _days_left(expire_time):
    return round((expire_time - time.time() * 1000) / DAY)


def _subscribe(client, headers, shop, send, plan='Premium', duration=30, price='4.99'):
    order_id = _create(client, headers, plan, duration).json['orderId']
    shop['subscription']['payments'] = [_payment(1, price)]
    assert send('payment_succeeded', order_id, 'PAY_1') == 200
    return order_id


def test_monthly_checkout_renews_at_our_price(client, auth_headers, shop):
    reply = _create(client, auth_headers, duration=30)
    assert reply.json['amount'] == '4.99'
    session = shop['sessions'][0]
    assert session['productId'] == waffo_service.SUBSCRIPTION_IDS['Premium', 30]
    assert session['priceSnapshot']['amount'] == '4.99' and 'couponId' not in session
    renewing = {key[:2]: o['recurring'] for key, o in _options(client, auth_headers).items() if key[2] == 'subscription'}
    assert renewing == {('Premium', 30): 'monthly', ('Premium', 365): 'yearly'}
    assert _create(client, auth_headers, duration=36500, method='subscription').status_code == 400


def test_first_payment_grants_once_with_a_grace_period(client, auth_headers, shop, send):
    order_id = _create(client, auth_headers, duration=30).json['orderId']
    shop['subscription']['payments'] = [_payment(1)]
    # Both events of a first payment, in either order and repeated
    assert send('activated', order_id) == 200
    assert get_plan() is None
    for _ in range(2):
        assert send('payment_succeeded', order_id, 'PAY_1') == 200
    assert _days_left(get_plan()['expireTime']) == 34
    assert entitlements.ai_access(TEST_EMAIL) == 'membership'
    assert [h['order_id'] for h in plan_history()] == [order_id]
    assert client.get('/payment/plans', headers=auth_headers).json['subscriptions'] == [{
        'id': 'ORD_1', 'plan': 'Premium', 'duration': 30, 'price': '4.99', 'status': 'active',
        'periodEnd': 4073180535000}]


def test_renewal_is_an_order_of_its_own(client, auth_headers, shop, send):
    order_id = _subscribe(client, auth_headers, shop, send)
    shop['subscription']['payments'].insert(0, _payment(2, tax='0.60'))
    for _ in range(2):
        assert send('payment_succeeded', order_id, 'PAY_2') == 200
    assert send('renewed', order_id) == 200
    assert _days_left(get_plan()['expireTime']) == 65
    orders = repository.list_user_orders(TEST_EMAIL)
    assert {(o['order_id'], o['amount'], o['status']) for o in orders} == {
        (order_id, '4.99', 'paid'), (f'{order_id}_PAY_2', '4.99', 'paid')}
    assert float(repository.admin_billing_overview()['revenue_usd']) == 9.98


def test_a_subscription_keeps_its_price_when_the_price_changes(client, auth_headers, shop, send):
    order_id = _subscribe(client, auth_headers, shop, send)
    prices.change('USD_RENEWING', 'Premium', 30, '9.99', None, 'admin@example.test')
    shop['subscription']['payments'].insert(0, _payment(2))
    assert send('payment_succeeded', order_id, 'PAY_2') == 200
    assert _days_left(get_plan()['expireTime']) == 65
    assert repository.get_order(f'{order_id}_PAY_2')['amount'] == '4.99'
    assert subscriptions.list_for(TEST_EMAIL)[0]['price'] == '4.99'


def test_a_missed_first_webhook_is_made_up_by_the_next(client, auth_headers, shop, send):
    order_id = _create(client, auth_headers, duration=30).json['orderId']
    shop['subscription']['payments'] = [_payment(2), _payment(1)]
    assert send('payment_succeeded', order_id, 'PAY_2') == 200
    assert repository.get_order(order_id)['trade_no'] == 'PAY_1'
    assert _days_left(get_plan()['expireTime']) == 65


def test_yearly_and_ai_pack(client, auth_headers, shop, send):
    _subscribe(client, auth_headers, shop, send, duration=365, price='32.00')
    assert _days_left(get_plan()['expireTime']) == 369


def test_ai_pack_subscription_for_lifetime_members(client, auth_headers, shop, send):
    plans.update_user_plan(TEST_EMAIL, 'Premium', 36500)
    options = _options(client, auth_headers)
    assert (options['AI', 30, 'subscription']['price'], options['AI', 365, 'subscription']['price']) == ('2.49', '18.00')
    before = get_plan()
    _subscribe(client, auth_headers, shop, send, plan='AI', price='2.49')
    assert _days_left(entitlements.ai_expire_time(TEST_EMAIL)) == 34
    assert get_plan() == before


def test_what_waffo_does_not_confirm_is_not_granted(client, auth_headers, shop, send):
    order_id = _create(client, auth_headers, duration=30).json['orderId']
    shop['subscription']['payments'] = [_payment(1, status='failed')]
    assert send('payment_succeeded', order_id, 'PAY_1') == 503
    shop['subscription']['payments'] = [_payment(1, subtotal='0.01')]
    assert send('payment_succeeded', order_id, 'PAY_1') == 503
    shop['down'] = True
    assert send('payment_succeeded', order_id, 'PAY_1') == 503
    assert send('canceled', order_id) == 503
    assert get_plan() is None


def test_events_never_fit_a_single_payment(client, auth_headers, shop, send):
    order_id = _create(client, auth_headers).json['orderId']
    shop['subscription']['payments'] = [_payment(1, '79.00')]
    assert send('payment_succeeded', order_id, 'PAY_1') == 200
    assert get_plan() is None


def test_status_check_grants_without_a_webhook(client, auth_headers, shop):
    order_id = _create(client, auth_headers, duration=30).json['orderId']
    path = f'/payment/orders/{order_id}'
    assert client.get(path, headers=auth_headers).json['status'] == 'pending'
    shop['subscription']['payments'] = [_payment(1)]
    status = client.get(path, headers=auth_headers).json
    assert status['status'] == 'paid' and status['userInfo']['plan']['name'] == 'Premium'
    assert _days_left(get_plan()['expireTime']) == 34


def test_paid_before_waffo_calls_it_active(client, auth_headers, shop, send):
    shop['subscription'].update(status='pending', currentPeriodEnd=None)
    _subscribe(client, auth_headers, shop, send)
    own = client.get('/payment/plans', headers=auth_headers).json['subscriptions']
    assert [(s['status'], s['periodEnd']) for s in own] == [('active', None)]
    # Asked again when it is shown, until the period is known
    shop['subscription'].update(status='active', currentPeriodEnd='2099-01-27T07:02:15.000Z')
    assert client.get('/payment/plans', headers=auth_headers).json['subscriptions'][0]['periodEnd'] == 4073180535000
    shop['down'] = True
    assert len(subscriptions.list_for(TEST_EMAIL)) == 1


def test_job_finds_a_renewal_whose_webhook_was_lost(client, auth_headers, shop, send):
    order_id = _subscribe(client, auth_headers, shop, send)
    shop['subscription']['payments'].insert(0, _payment(2))
    waffo_service.reconcile_pending_orders()
    assert len(plan_history()) == 1  # its period isn't over
    repository.save_subscription({'waffo_order_id': 'ORD_1', 'order_id': order_id, 'email': TEST_EMAIL, 'plan_name': 'Premium',
                                  'duration': 30, 'price': '4.99', 'environment': 'test', 'status': 'active', 'period_end': 1})
    for _ in range(2):
        waffo_service.reconcile_pending_orders()
    assert [h['days_added'] for h in plan_history()] == [34, 31]


def test_one_subscription_at_a_time_and_cancel(client, auth_headers, shop, send):
    _subscribe(client, auth_headers, shop, send)
    assert _create(client, auth_headers, duration=365).status_code == 409
    assert _create(client, auth_headers).status_code == 200  # lifetime
    assert _create(client, auth_headers, duration=30, method='card').status_code == 200  # one more month
    path = '/waffo/subscriptions/ORD_1/cancel'
    for _ in range(2):
        reply = client.post(path, headers=auth_headers)
        assert reply.status_code == 200 and reply.json['subscriptions'][0]['status'] == 'canceling'
    assert shop['cancelled'] == ['ORD_1']
    assert _days_left(get_plan()['expireTime']) == 34  # what was paid for stays
    assert _create(client, auth_headers, duration=365).status_code == 200


def test_cancel_only_ones_own(client, auth_headers, shop, send):
    _subscribe(client, auth_headers, shop, send)
    with pytest.raises(subscriptions.PaymentError) as error:
        subscriptions.cancel('someone@example.test', 'ORD_1')
    assert error.value.status == 404
    shop['down'] = True
    assert client.post('/waffo/subscriptions/ORD_1/cancel', headers=auth_headers).status_code == 503
    assert subscriptions.is_renewing(TEST_EMAIL, 'Premium')


def test_a_lifetime_purchase_ends_the_subscription(client, auth_headers, shop, send):
    _subscribe(client, auth_headers, shop, send)
    assert subscriptions.cancel_superseded() == 0
    plans.update_user_plan(TEST_EMAIL, 'Premium', 36500)
    waffo_service.reconcile_pending_orders()
    assert shop['cancelled'] == ['ORD_1']


def test_lifetime_ai_ends_the_ai_subscription_only(client, auth_headers, shop, send):
    plans.update_user_plan(TEST_EMAIL, 'Premium', 36500)
    _subscribe(client, auth_headers, shop, send, plan='AI', price='2.49')
    assert subscriptions.cancel_superseded() == 0
    entitlements.grant_ai(TEST_EMAIL, 36500, 'test')
    assert subscriptions.cancel_superseded(TEST_EMAIL) == 1


@pytest.mark.parametrize('lifetime, first, coupon', [(False, '4.00', '0.80'), (True, '3.50', '0.70')])
def test_invite_discount_is_for_the_first_payment(client, auth_headers, shop, send, pg, lifetime, first, coupon):
    if lifetime:
        plans.update_user_plan(INVITER, 'Premium', 36500)
    referrals.bind(TEST_EMAIL, referrals.get_or_create_code(INVITER), 'link')
    product = _options(client, auth_headers)['Premium', 30, 'subscription']
    assert (product['price'], product['regularPrice']) == (first, '4.99')
    order = _create(client, auth_headers, duration=30).json
    session = shop['sessions'][0]
    assert session['couponId'] == f'CPN_{coupon}'
    assert session['priceSnapshot']['amount'] == '4.99' and 'allowPromotionCodes' not in session
    shop['subscription']['payments'] = [_payment(1, discount=f'{4.99 - float(first):.2f}')]
    assert send('payment_succeeded', order['orderId'], 'PAY_1') == 200
    shop['subscription']['payments'].insert(0, _payment(2))
    assert send('payment_succeeded', order['orderId'], 'PAY_2') == 200
    amounts = {o['order_id']: o['amount'] for o in repository.list_user_orders(TEST_EMAIL)}
    assert amounts == {order['orderId']: first, f"{order['orderId']}_PAY_2": '4.99'}
    # The inviter is rewarded for the first payment, not for renewals
    _refund_period_over(pg)
    assert repository.admin_list_referrals(TEST_EMAIL)[0]['firstOrderId'] == order['orderId']
    rewards = [e for e in repository.admin_list_referral_events(TEST_EMAIL) if e['event'] == 'rewarded']
    assert [r['detail'] for r in rewards] == [{'rewardType': 'ai' if lifetime else 'membership', 'rewardDays': 7}]


def _refund_period_over(pg):
    pg.execute("update billing.referrals set paid_at = now() - interval '7 days'")
    assert referrals.release_due(lambda order: 'none') == 1


def test_a_friend_who_pays_for_a_year_earns_a_month(client, auth_headers, shop, send, pg):
    referrals.bind(TEST_EMAIL, referrals.get_or_create_code(INVITER), 'link')
    order_id = _create(client, auth_headers, duration=365).json['orderId']
    shop['subscription']['payments'] = [_payment(1, '32.00', discount='6.40')]
    assert send('payment_succeeded', order_id, 'PAY_1') == 200
    _refund_period_over(pg)
    assert repository.admin_list_referrals(TEST_EMAIL)[0]['rewardDays'] == 30
    assert _days_left(get_plan(INVITER)['expireTime']) == 30
    summary = referrals.summary_for(INVITER)
    assert (summary['rewardDays'], summary['rewardDaysMonthly']) == (30, 7)


def test_no_checkout_at_another_price_when_the_coupon_is_gone(client, auth_headers, shop):
    referrals.bind(TEST_EMAIL, referrals.get_or_create_code(INVITER), 'link')
    shop['coupons'][0]['status'] = 'deactivated'
    assert _create(client, auth_headers, duration=30).status_code == 503
    assert shop['sessions'] == [] and repository.list_user_orders(TEST_EMAIL) == []


def test_other_environments_subscriptions_stay_out(client, auth_headers, shop, send, monkeypatch):
    _subscribe(client, auth_headers, shop, send)
    monkeypatch.setattr(config, 'WAFFO_ENVIRONMENT', 'prod')
    assert subscriptions.list_for(TEST_EMAIL) == []
    assert _create(client, auth_headers, duration=365).status_code == 200
