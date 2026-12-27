"""Waffo orders: payments in USD on Waffo's hosted checkout (Waffo is the seller of record).

The orders, and how a paid one becomes a plan, are the same as ZPAY's: see zpay_service.grant_paid_order.
The monthly and yearly products are subscriptions: see payments/subscriptions.py.
"""
import json
import logging
import secrets
import time
from uuid import uuid4

import config
from core import waffo
from payments import audit, entitlements, referrals, repository, subscriptions, zpay_service
from payments.errors import PaymentError

logger = logging.getLogger(__name__)

PROVIDER = 'waffo'
CURRENCY = 'USD'
# The products in the Waffo store, the same in test and production. Only their names show at checkout:
# every session carries its own price.
PRODUCT_IDS = {
    ('Premium', 30): 'PROD_2C1XbldSy7EWWAiA4fGm5M',
    ('Premium', 365): 'PROD_198POhHVzCKRJhIf22qbpY',
    zpay_service.LIFETIME_PLAN: 'PROD_5JWtLSNrcAd6EvhpVWwell',
    (zpay_service.AI_PACK, 30): 'PROD_3AccqPwbvAQQbmHMuiublE',
    (zpay_service.AI_PACK, 365): 'PROD_6ygHvygjIqpj4M5K34sLOU',
    (zpay_service.AI_PACK, zpay_service.LIFETIME_DAYS): 'PROD_4p4DMGIZAbiPcqY2jlSF10',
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
    snapshotAmountDetails { subtotal currency }
  }
}"""


def available_to(email) -> bool:
    """In test mode anyone could "pay" with Waffo's public test cards, so it is for admins only, and so are
    real payments until WAFFO_OPEN is set."""
    if not (waffo.configured() and config.WAFFO_STORE_ID):
        return False
    if config.WAFFO_ENVIRONMENT == 'prod':
        if not config.WAFFO_WEBHOOK_PUBLIC_KEY:
            return False
        if config.WAFFO_OPEN:
            return True
    return entitlements.is_admin(email)


def products_for(email) -> dict:
    """What the user can buy in USD, before tax, and the subscriptions they have:
    {enabled, test, currency, products, subscriptions}."""
    enabled = available_to(email)
    return {'enabled': enabled, 'test': config.WAFFO_ENVIRONMENT != 'prod', 'currency': CURRENCY,
            'products': zpay_service.products_for(email, currency=CURRENCY) if enabled else [],
            'subscriptions': subscriptions.list_for(email)}


def _invite_coupon(discount) -> str:
    """The id of the coupon. Never opens a checkout at another price than the one shown."""
    name = INVITE_COUPONS.get(str(discount))
    try:
        coupons = waffo.post('/v1/graphql', {'query': _COUPONS_QUERY, 'variables': {'store': config.WAFFO_STORE_ID}})['coupons']
        return next(c['id'] for c in coupons if c['name'] == name and c['status'] == 'active')
    except (waffo.WaffoError, KeyError, StopIteration) as e:
        logger.error(f"No Waffo coupon for the invite discount {discount}: {type(e).__name__} {e}")
        raise PaymentError("Payment is temporarily unavailable", 503) from None


def create_order(email, plan, duration, language=None) -> dict:
    """Open a checkout session and store the pending order; payment_url is Waffo's checkout page."""
    if not available_to(email):
        raise PaymentError("Payment is temporarily unavailable", 503)
    offer = referrals.offer_for(email)
    product = next((p for p in zpay_service.products_for(email, offer, CURRENCY)
                    if p['plan'] == plan and p['duration'] == duration), None)
    if not product:
        raise PaymentError("This plan is not available for your account", 400)
    recurring = bool(product.get('recurring'))
    if recurring and subscriptions.is_renewing(email, plan):
        raise PaymentError("You already have a subscription. Cancel it first to change it", 409)

    order_id = f"DS_WAFFO_{int(time.time())}_{secrets.token_hex(4).upper()}"
    session = {
        'productId': PRODUCT_IDS[plan, duration],
        'currency': CURRENCY,
        # Tax, where the buyer's country has one, comes on top
        # (a subscription's snapshot is what its renewals cost; the coupon takes the discount off once)
        'priceSnapshot': {'amount': product.get('regularPrice') or product['price'] if recurring else product['price'],
                          'taxIncluded': False, 'taxCategory': 'saas'},
        'orderMerchantExternalId': order_id,
        'successUrl': config.WAFFO_RETURN_URL,
        'expiresInSeconds': SESSION_SECONDS,
        'language': LANGUAGES.get(language, 'en'),
    }
    if recurring and offer:
        session['couponId'] = _invite_coupon(offer['discount'])
    else:
        session['allowPromotionCodes'] = False
    if len(email) <= MAX_BUYER_EMAIL:
        session['buyerEmail'] = email
    try:
        reply = waffo.post('/v1/actions/checkout/create-session', session, idempotency_key=f"{order_id}-{uuid4()}")
        payment_url = reply['checkoutUrl']
    except (waffo.WaffoError, KeyError) as e:
        logger.error(f"Waffo checkout failed for order {order_id}: {getattr(e, 'status', None)} {e}")
        audit.record('order.created', 'user', email=email, order_id=order_id, outcome='failed', provider=PROVIDER,
                     plan=plan, days=duration, reason=f"Waffo opened no checkout: {getattr(e, 'status', None)} {e}")
        raise PaymentError("Payment is temporarily unavailable", 503) from None

    order = {
        'order_id': order_id, 'user_email': email, 'plan_name': plan, 'duration': duration,
        'amount': product['price'], 'currency': CURRENCY, 'provider': PROVIDER, 'pay_type': PROVIDER,
        'status': zpay_service.ORDER_STATUS_PENDING, 'created_at': entitlements._now_ms(), 'payment_url': payment_url,
        'metadata': {'sessionId': reply.get('sessionId'), 'environment': config.WAFFO_ENVIRONMENT,
                     **(subscriptions.order_metadata(product) if recurring else {}),
                     **zpay_service._referral_of(email, plan, duration, offer, CURRENCY)},
    }
    zpay_service.store_order(order_id, order)
    zpay_service.audit_created(order, PROVIDER, CURRENCY)
    logger.info(f"Created Waffo order {order_id}, plan: {plan}")
    return order


def _paid_price(details, order_id):
    """The price before tax that was paid, to compare with the order's. Some wallets charge USD orders in
    their own currency; the session locked our price, so that one is taken as paid in full."""
    details = details or {}
    if details.get('currency') == CURRENCY:
        return details.get('subtotal')
    logger.warning(f"Waffo order {order_id} was paid in {details.get('currency')}")
    return repository.get_order(order_id).get('amount')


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
            'money': _paid_price(payments[0].get('snapshotAmountDetails'), order_id)}


def get_order_status(email, order_id) -> dict:
    return zpay_service.get_order_status(email, order_id, query_order_status)


def reconcile_pending_orders() -> dict:
    """Grant paid orders whose webhook was lost. Run by jobs/reconcile_zpay.py."""
    if not waffo.configured():
        return {'checked': 0, 'granted': 0}
    result = zpay_service.reconcile_pending_orders(PROVIDER, query_order_status)
    subscriptions.refresh_due()
    subscriptions.cancel_superseded()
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

    price = _paid_price({**(data.get('listPrice') or {}), 'currency': data.get('currency')}, order_id)
    result = zpay_service.grant_paid_order(order_id, data.get('paymentId'), price, 'webhook')
    if result['success']:
        if order['duration'] == zpay_service.LIFETIME_DAYS:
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
