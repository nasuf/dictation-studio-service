"""Waffo orders: one-time payments in USD on Waffo's hosted checkout (Waffo is the seller of record).

The orders, and how a paid one becomes a plan, are the same as ZPAY's: see zpay_service.grant_paid_order.
"""
import json
import logging
import secrets
import time
from uuid import uuid4

import config
from core import waffo
from payments import entitlements, referrals, repository, zpay_service
from payments.errors import PaymentError

logger = logging.getLogger(__name__)

PROVIDER = 'waffo'
CURRENCY = 'USD'
# The products in the Waffo store, the same in test and production. Only their names show at checkout:
# every session carries its own price.
PRODUCT_IDS = {
    ('Premium', 365): 'PROD_04isAiD4WENYE8CDLXNNvQ',
    zpay_service.LIFETIME_PLAN: 'PROD_5JWtLSNrcAd6EvhpVWwell',
    (zpay_service.AI_PACK, 365): 'PROD_1akp4uUadnIdv3T34jvFt8',
    (zpay_service.AI_PACK, zpay_service.LIFETIME_DAYS): 'PROD_4p4DMGIZAbiPcqY2jlSF10',
}
# Kept short, because the price is locked for as long as the session lasts
SESSION_SECONDS = 2 * 3600
MAX_BUYER_EMAIL = 64
LANGUAGES = {'en': 'en', 'zh': 'zh-Hans', 'zhTraditional': 'zh-Hant-TW', 'ja': 'ja-JP', 'ko': 'ko-KR'}

_PAID_QUERY = """query($ref: String!) {
  payments(filter: { orderMerchantExternalId: { eq: $ref }, status: { eq: "succeeded" } }) {
    id
    snapshotAmountDetails { subtotal currency }
  }
}"""


def available_to(email) -> bool:
    """In test mode anyone could "pay" with Waffo's public test cards, so it is for admins only."""
    if not (waffo.configured() and config.WAFFO_STORE_ID):
        return False
    if config.WAFFO_ENVIRONMENT == 'prod':
        return bool(config.WAFFO_WEBHOOK_PUBLIC_KEY)
    return entitlements.is_admin(email)


def products_for(email) -> dict:
    """What the user can buy in USD, before tax: {enabled, test, currency, products}."""
    enabled = available_to(email)
    return {'enabled': enabled, 'test': config.WAFFO_ENVIRONMENT != 'prod', 'currency': CURRENCY,
            'products': zpay_service.products_for(email, currency=CURRENCY) if enabled else []}


def create_order(email, plan, duration, language=None) -> dict:
    """Open a checkout session and store the pending order; payment_url is Waffo's checkout page."""
    if not available_to(email):
        raise PaymentError("Payment is temporarily unavailable", 503)
    offer = referrals.offer_for(email)
    product = next((p for p in zpay_service.products_for(email, offer, CURRENCY)
                    if p['plan'] == plan and p['duration'] == duration), None)
    if not product:
        raise PaymentError("This plan is not available for your account", 400)

    order_id = f"DS_WAFFO_{int(time.time())}_{secrets.token_hex(4).upper()}"
    session = {
        'productId': PRODUCT_IDS[plan, duration],
        'currency': CURRENCY,
        # Tax, where the buyer's country has one, comes on top
        'priceSnapshot': {'amount': product['price'], 'taxIncluded': False, 'taxCategory': 'saas'},
        'orderMerchantExternalId': order_id,
        'successUrl': config.WAFFO_RETURN_URL,
        'expiresInSeconds': SESSION_SECONDS,
        'allowPromotionCodes': False,
        'language': LANGUAGES.get(language, 'en'),
    }
    if len(email) <= MAX_BUYER_EMAIL:
        session['buyerEmail'] = email
    try:
        reply = waffo.post('/v1/actions/checkout/create-session', session, idempotency_key=f"{order_id}-{uuid4()}")
        payment_url = reply['checkoutUrl']
    except (waffo.WaffoError, KeyError) as e:
        logger.error(f"Waffo checkout failed for order {order_id}: {getattr(e, 'status', None)} {e}")
        raise PaymentError("Payment is temporarily unavailable", 503) from None

    order = {
        'order_id': order_id, 'user_email': email, 'plan_name': plan, 'duration': duration,
        'amount': product['price'], 'currency': CURRENCY, 'provider': PROVIDER, 'pay_type': PROVIDER,
        'status': zpay_service.ORDER_STATUS_PENDING, 'created_at': entitlements._now_ms(), 'payment_url': payment_url,
        'metadata': {'sessionId': reply.get('sessionId'), 'environment': config.WAFFO_ENVIRONMENT,
                     **zpay_service._referral_of(email, plan, duration, offer, CURRENCY)},
    }
    zpay_service.store_order(order_id, order)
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
    """{status, trade_no, money} as Waffo has it, or None if it can't be asked."""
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
    return zpay_service.reconcile_pending_orders(PROVIDER, query_order_status)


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
    if event.get('storeId') != config.WAFFO_STORE_ID or event.get('mode') != config.WAFFO_ENVIRONMENT:
        logger.error(f"Waffo webhook for another store or environment: {event.get('mode')}")
        return 'wrong store', 403

    order = repository.get_order(order_id) if isinstance(order_id, str) else None
    if not order or order.get('provider') != PROVIDER:
        # A test purchase from the dashboard, say. Sending it again wouldn't help
        logger.warning(f"Waffo event {event.get('eventType')} without an order of ours")
        return 'ignored', 200
    if event.get('eventType') == 'refund.succeeded':
        # Refunds are made by hand, and so is taking back what was bought
        logger.error(f"Waffo order {order_id} of {order['user_email']} was refunded: end what it granted")
        return 'ok', 200
    if event.get('eventType') != 'order.completed':
        return 'ignored', 200

    price = _paid_price({**(data.get('listPrice') or {}), 'currency': data.get('currency')}, order_id)
    result = zpay_service.grant_paid_order(order_id, data.get('paymentId'), price, 'webhook')
    if result['success']:
        return 'ok', 200
    logger.error(f"Failed to process Waffo payment for order {order_id}: {result['error']}")
    return 'not processed', 503
