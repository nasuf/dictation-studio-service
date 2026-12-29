"""Waffo orders: payments on Waffo's hosted checkout (Waffo is the seller of record).

How a paid order becomes a plan: see orders.grant_paid_order.
The monthly and yearly products are subscriptions: see payments/subscriptions.py.
"""
import json
import logging
import secrets
import time
from uuid import uuid4

import config
from core import waffo
from payments import audit, entitlements, methods, orders, prices, referrals, repository, subscriptions
from payments.errors import PaymentError

logger = logging.getLogger(__name__)

PROVIDER = 'waffo'
# The price list of each way to pay (methods.py), and the currency it is charged in
PRICES = {'subscription': 'USD_RENEWING', 'card': 'USD', 'alipay': 'CNY', 'wechat': 'CNY'}
CURRENCY = {'subscription': 'USD', 'card': 'USD', 'alipay': 'CNY', 'wechat': 'CNY'}
# The products in the Waffo store, the same in test and production. Only their names show at checkout:
# every session carries its own price.
SUBSCRIPTION_IDS = {
    ('Premium', 30): 'PROD_2C1XbldSy7EWWAiA4fGm5M',
    ('Premium', 365): 'PROD_198POhHVzCKRJhIf22qbpY',
    (prices.AI_PACK, 30): 'PROD_3AccqPwbvAQQbmHMuiublE',
    (prices.AI_PACK, 365): 'PROD_6ygHvygjIqpj4M5K34sLOU',
}
ONCE_IDS = {
    ('Premium', 30): 'PROD_7YoyHQkIMsc4YrkYY2RVmZ',
    ('Premium', 365): 'PROD_5TcXXf6o0tKJJXhhgrODhf',
    prices.LIFETIME_PLAN: 'PROD_2kcJx8Wq4FsPT64rnRpuKb',
    (prices.AI_PACK, 30): 'PROD_6y8AsZwUu5SYw7fOJ3H772',
    (prices.AI_PACK, 365): 'PROD_3Ac4dw2B6WpHPdOKU4gRAy',
    (prices.AI_PACK, prices.LIFETIME_DAYS): 'PROD_1J5nAxCLO7kdS0DXJl2uDs',
}
# The invite code discounts on the first payment of a subscription, by what is left to pay: coupons in the Waffo
# store, for one period. Unlike products they are separate in test and production, so they are found by name
INVITE_COUPONS = {
    '0.80': 'Invite code, first subscription payment, 20% off',
    '0.70': 'Invite code, first subscription payment, 30% off',
}
# Kept short, because the price is locked for as long as the session lasts
SESSION_SECONDS = 2 * 3600
MAX_BUYER_EMAIL = 64
LANGUAGES = {'en': 'en', 'zh': 'zh-Hans', 'zhTraditional': 'zh-Hant-TW', 'ja': 'ja-JP', 'ko': 'ko-KR'}

_COUPONS_QUERY = "query($store: String!) { coupons(storeId: $store) { id name status } }"

_PAID_QUERY = """query($ref: String!) {
  payments(filter: { orderMerchantExternalId: { eq: $ref }, status: { eq: "succeeded" } }) {
    id
    snapshotAmountDetails { subtotal total currency }
  }
}"""


_REFUND_QUERY = """query($ref: String!) {
  payments(filter: { orderMerchantExternalId: { eq: $ref } }) { id refundStatus }
}"""


class PriceChanged(PaymentError):
    pass


def available_to(email) -> bool:
    """In test mode anyone could "pay" with Waffo's public test cards, so it is for admins only, and so are
    real payments while WAFFO_OPEN is off."""
    if not (waffo.configured() and config.WAFFO_STORE_ID):
        return False
    if config.WAFFO_ENVIRONMENT == 'prod':
        if not config.WAFFO_WEBHOOK_PUBLIC_KEY:
            return False
        if config.WAFFO_OPEN:
            return True
    return entitlements.is_admin(email)


def is_test() -> bool:
    return config.WAFFO_ENVIRONMENT != 'prod'


def _invite_coupon(discount) -> str:
    """The id of the coupon. Never opens a checkout at another price than the one shown."""
    name = INVITE_COUPONS.get(str(discount))
    try:
        coupons = waffo.post('/v1/graphql', {'query': _COUPONS_QUERY, 'variables': {'store': config.WAFFO_STORE_ID}})['coupons']
        return next(c['id'] for c in coupons if c['name'] == name and c['status'] == 'active')
    except (waffo.WaffoError, KeyError, StopIteration) as e:
        logger.error(f"No Waffo coupon for the invite discount {discount}: {type(e).__name__} {e}")
        raise PaymentError("Payment is temporarily unavailable", 503) from None


def create_order(email, plan, duration, method, language=None, seen_price=None) -> dict:
    """Open a checkout session and store the pending order; payment_url is Waffo's checkout page. seen_price is
    what the buyer was shown: if the price has changed since, they are asked again."""
    if method not in PRICES:
        raise PaymentError("Invalid payment method", 400)
    if not available_to(email):
        raise PaymentError("Payment is temporarily unavailable", 503)
    methods.require(method)
    recurring = method == 'subscription'
    offer = referrals.offer_for(email)
    product = next((p for p in prices.products_for(email, offer, PRICES[method])
                    if p['plan'] == plan and p['duration'] == duration), None)
    if not product:
        raise PaymentError("This plan is not available for your account", 400)
    if seen_price is not None and not orders.amounts_match(product['price'], seen_price):
        raise PriceChanged("The price has changed", 409)
    if recurring and subscriptions.is_renewing(email, plan):
        raise PaymentError("You already have a subscription. Cancel it first to change it", 409)

    currency = CURRENCY[method]
    order_id = f"DS_WAFFO_{int(time.time())}_{secrets.token_hex(4).upper()}"
    session = {
        'productId': (SUBSCRIPTION_IDS if recurring else ONCE_IDS)[plan, duration],
        'currency': currency,
        # Tax, where the buyer's country has one, comes on top; a price in CNY is what is paid
        # (a subscription's snapshot is what its renewals cost; the coupon takes the discount off once)
        'priceSnapshot': {'amount': product.get('regularPrice') or product['price'] if recurring else product['price'],
                          'taxIncluded': currency == 'CNY', 'taxCategory': 'saas'},
        'orderMerchantExternalId': order_id,
        'successUrl': config.WAFFO_RETURN_URL,
        'expiresInSeconds': SESSION_SECONDS,
        'language': LANGUAGES.get(language, 'en'),
    }
    if recurring and offer:
        session['couponId'] = _invite_coupon(offer['discount'])
    else:
        session['allowPromotionCodes'] = False
    if currency == 'CNY':
        session['includePaymentMethods'] = [method]
        session['billingDetail'] = {'country': 'CN', 'isBusiness': False}  # Saves the buyer a choice
    if len(email) <= MAX_BUYER_EMAIL:
        session['buyerEmail'] = email
    try:
        reply = waffo.post('/v1/actions/checkout/create-session', session, idempotency_key=f"{order_id}-{uuid4()}")
        payment_url = reply['checkoutUrl']
    except (waffo.WaffoError, KeyError) as e:
        logger.error(f"Waffo checkout failed for order {order_id}: {getattr(e, 'status', None)} {e}")
        audit.record('order.created', 'user', email=email, order_id=order_id, outcome='failed', provider=PROVIDER,
                     method=method, plan=plan, days=duration, reason=f"Waffo opened no checkout: {getattr(e, 'status', None)} {e}")
        raise PaymentError("Payment is temporarily unavailable", 503) from None

    order = {
        'order_id': order_id, 'user_email': email, 'plan_name': plan, 'duration': duration,
        'amount': product['price'], 'currency': currency, 'provider': PROVIDER, 'pay_type': method,
        'status': orders.ORDER_STATUS_PENDING, 'created_at': entitlements._now_ms(), 'payment_url': payment_url,
        'metadata': {'sessionId': reply.get('sessionId'), 'environment': config.WAFFO_ENVIRONMENT,
                     **(subscriptions.order_metadata(product) if recurring else {}),
                     **orders.referral_of(offer, product)},
    }
    orders.store_order(order_id, order)
    orders.audit_created(order, PROVIDER, currency)
    logger.info(f"Created Waffo order {order_id}, plan: {plan}")
    return order


def _paid_price(details, order):
    """The price that was paid, to compare with the order's: before tax in USD, with it in CNY. Some wallets
    charge USD orders in their own currency; the session locked our price, so that one is taken as paid in full."""
    details = details or {}
    if details.get('currency') == order['currency']:
        return details.get('total' if order['currency'] == 'CNY' else 'subtotal')
    logger.warning(f"Waffo order {order['order_id']} was paid in {details.get('currency')}")
    return order['amount']


def query_order_status(order_id) -> dict | None:
    """{status, trade_no, money} as Waffo has it, or None if it can't be asked. For an order of a subscription,
    what was paid is granted on the way."""
    order = repository.get_order(order_id)
    first = subscriptions.first_order_of(order)
    if first:
        try:
            subscriptions.sync(first, 'status_check')
        except (waffo.WaffoError, KeyError) as e:
            logger.error(f"Waffo status of subscription {order_id} unavailable: {getattr(e, 'status', None)} {e}")
            return None
        order = repository.get_order(order_id)
        return {'status': order['status'], 'trade_no': order.get('trade_no'), 'money': order['amount']}
    try:
        payments = waffo.post('/v1/graphql', {'query': _PAID_QUERY, 'variables': {'ref': order_id}})['payments']
    except (waffo.WaffoError, KeyError) as e:
        logger.error(f"Waffo status of order {order_id} unavailable: {getattr(e, 'status', None)} {e}")
        return None
    if not payments:
        return {'status': 'pending'}
    return {'status': 'paid', 'trade_no': payments[0]['id'],
            'money': _paid_price(payments[0].get('snapshotAmountDetails'), order)}


def refund_state(order) -> str | None:
    """'none', 'pending', 'refunded' (also in part) or 'failed' for the payment of a paid order, or None if it can't be
    asked or found."""
    try:
        payments = waffo.post('/v1/graphql', {'query': _REFUND_QUERY, 'variables': {'ref': order['order_id']}})['payments']
        return next(p['refundStatus'] for p in payments if p['id'] == order['trade_no'])
    except (waffo.WaffoError, KeyError, StopIteration) as e:
        logger.error(f"Waffo refund state of order {order.get('order_id')} unavailable: {type(e).__name__} {e}")
        return None


def get_order_status(email, order_id) -> dict:
    return orders.get_order_status(email, order_id, query_order_status)


def reconcile_pending_orders() -> dict:
    """Grant paid orders whose webhook was lost, and give the inviters' rewards that are due. Run by jobs/reconcile_orders.py."""
    if not waffo.configured():
        return {'checked': 0, 'granted': 0}
    result = orders.reconcile_pending_orders(PROVIDER, query_order_status)
    subscriptions.refresh_due()
    subscriptions.cancel_superseded()
    result['rewarded'] = referrals.release_due(refund_state)
    return result


def handle_webhook(raw: bytes, signature: str | None) -> tuple[str, int]:
    """(body, http status). Waffo sends the event again unless it gets a 2xx."""
    if not waffo.verify_webhook(raw, signature):
        logger.error("Waffo webhook with an invalid signature")
        return 'invalid signature', 401
    try:
        event = json.loads(raw)
        data = event['data']
        order_id = data.get('orderMerchantExternalId')
    except (ValueError, KeyError, TypeError, AttributeError):
        return 'invalid event', 400
    order = repository.get_order(order_id) if isinstance(order_id, str) else {}
    body, status = _handle_event(event, data, order)
    audit.record(f"webhook.{event.get('eventType')}", 'webhook', email=order.get('user_email'), order_id=order_id,
                 subscription_id=data.get('orderId'), outcome='failed' if status != 200 else 'ok' if body == 'ok' else body,
                 eventId=event.get('eventId'), paymentId=data.get('paymentId'), mode=event.get('mode'),
                 amount=data.get('refundedAmount') or data.get('chargedAmount'), currency=data.get('currency'),
                 period=data.get('periodNumber'), reason=data.get('refundReason'), result=f"{status} {body}")
    return body, status


def _handle_event(event, data, order) -> tuple[str, int]:
    if event.get('storeId') != config.WAFFO_STORE_ID or event.get('mode') != config.WAFFO_ENVIRONMENT:
        logger.error(f"Waffo webhook for another store or environment: {event.get('mode')}")
        return 'wrong store', 403

    if order.get('provider') != PROVIDER:
        # A test purchase from the dashboard, say. Sending it again wouldn't help
        logger.warning(f"Waffo event {event.get('eventType')} without an order of ours")
        return 'ignored', 200
    order_id = order['order_id']
    if event.get('eventType') == 'refund.succeeded':
        # Refunds are made by hand, and so is taking back what was bought
        logger.error(f"Payment {data.get('paymentId')} of Waffo order {order_id} of {order['user_email']} was "
                     "refunded: end what it granted, and its subscription if it has one")
        return 'ok', 200
    if str(event.get('eventType')).startswith('subscription.'):
        return _handle_subscription_event(event['eventType'], order, data)
    if event.get('eventType') != 'order.completed':
        return 'ignored', 200

    price = _paid_price({**(data.get('listPrice') or {}), 'currency': data.get('currency')}, order)
    result = orders.grant_paid_order(order_id, data.get('paymentId'), price, 'webhook')
    if result['success']:
        if order['duration'] == prices.LIFETIME_DAYS:
            subscriptions.cancel_superseded(order['user_email'])
        return 'ok', 200
    logger.error(f"Failed to process Waffo payment for order {order_id}: {result['error']}")
    return 'not processed', 503


def _handle_subscription_event(kind, order, data) -> tuple[str, int]:
    """One event per payment grants; the others, some sent at the same moment, only refresh the state."""
    first = subscriptions.first_order_of(order)
    if not first:
        logger.error(f"Waffo event {kind} for order {order['order_id']}, which is no subscription")
        return 'ignored', 200
    paid = kind == 'subscription.payment_succeeded'
    try:
        granted = subscriptions.sync(first, 'webhook', grant=paid)
    except (waffo.WaffoError, KeyError) as e:
        logger.error(f"Waffo state of subscription {order['order_id']} unavailable: {getattr(e, 'status', None)} {e}")
        return 'try again', 503
    if paid and data.get('paymentId') not in granted:
        return 'not processed', 503
    return 'ok', 200
