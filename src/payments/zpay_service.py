"""ZPAY orders: signing, granting paid orders exactly once, and reconciling lost callbacks."""
import hashlib
import hmac
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

import requests

from config import ZPAY_KEY, ZPAY_NOTIFY_URL, ZPAY_PID, ZPAY_RETURN_URL
from payments import audit, entitlements, referrals, repository
from payments.errors import PaymentError
from payments.plans import attach_plan, update_user_plan
from payments.repository import PENDING_ORDER_EXPIRE_SECONDS

logger = logging.getLogger(__name__)

# ZPAY Configuration (PID and KEY come from the environment, see config.py)
ZPAY_BASE_URL = "https://zpayz.cn"
ZPAY_SUBMIT_URL = f"{ZPAY_BASE_URL}/submit.php"
ZPAY_API_URL = f"{ZPAY_BASE_URL}/api.php"

# Order status constants
ORDER_STATUS_PENDING = "pending"
ORDER_STATUS_PAID = "paid"
ORDER_STATUS_FAILED = "failed"
ORDER_STATUS_EXPIRED = "expired"

# Payment type mapping
ZPAY_PAYMENT_TYPES = {
    'alipay': '支付宝',
    'wxpay': '微信支付'
}

# Products (CNY), see the pricing plan of 2026-12-21: a yearly and a lifetime option each. Memberships
# include every AI feature; the AI pack is sold only to lifetime members, whose membership doesn't.
# The lifetime options (a lifetime membership with lifetime AI, and for lifetime members lifetime AI on
# its own) are at an offer price until the end of 2027-02-28 Beijing time, then at the regular price.
LIFETIME_DAYS = 36500
LIFETIME_PLAN = ('Premium', LIFETIME_DAYS)
AI_PACK = 'AI'
# (plan, duration): (offer price, price after the offer)
MEMBERSHIP_PRODUCTS = {
    ('Premium', 365): ('239.00', '239.00'),
    LIFETIME_PLAN: ('369.00', '499.00'),
}
AI_PACK_PRODUCTS = {
    365: ('79.00', '79.00'),
    LIFETIME_DAYS: ('169.00', '229.00'),
}
# For payment by Waffo (USD), agreed on 2026-12-25 and 2026-12-27. The ones in RECURRING are subscriptions,
# which Alipay can't do, so the CNY products have no monthly one
RECURRING = {30: 'monthly', 365: 'yearly'}
USD_MEMBERSHIP_PRODUCTS = {
    ('Premium', 30): ('5.99', '5.99'),
    ('Premium', 365): ('39.00', '39.00'),
    LIFETIME_PLAN: ('59.00', '79.00'),
}
USD_AI_PACK_PRODUCTS = {
    30: ('2.99', '2.99'),
    365: ('13.00', '13.00'),
    LIFETIME_DAYS: ('29.00', '39.00'),
}
LIFETIME_PROMO_ENDS_MS = int(datetime(2027, 3, 1, tzinfo=timezone(timedelta(hours=8))).timestamp() * 1000)

CALLBACK_REQUIRED_FIELDS = ['pid', 'trade_no', 'out_trade_no', 'type', 'name', 'money', 'trade_status', 'sign', 'sign_type']


def generate_order_id() -> str:
    """Generate unique order ID"""
    timestamp = int(time.time())
    random_part = secrets.token_hex(4).upper()
    return f"DS_ZPAY_{timestamp}_{random_part}"

def zpay_configured() -> bool:
    return bool(ZPAY_PID and ZPAY_KEY)

def generate_zpay_signature(params: dict, key: str | None) -> str:
    """MD5 over the non-empty params sorted by name, followed by the key"""
    sorted_params = sorted((k, v) for k, v in params.items() if v not in (None, ''))
    query_string = '&'.join([f"{k}={v}" for k, v in sorted_params])
    return hashlib.md5((query_string + (key or "")).encode('utf-8')).hexdigest()

def verify_zpay_signature(params: dict, key: str | None, received_sign: str) -> bool:
    """Verify ZPAY callback signature"""
    filtered_params = {k: v for k, v in params.items() if k not in ['sign', 'sign_type']}
    expected_sign = generate_zpay_signature(filtered_params, key)
    return hmac.compare_digest(expected_sign.lower(), received_sign.lower())

def amounts_match(expected, received) -> bool:
    """Compare money values numerically so '19' and '19.00' are equal"""
    try:
        return Decimal(str(expected)) == Decimal(str(received))
    except (InvalidOperation, TypeError):
        return False

def store_order(order_id, order_data: dict):
    repository.save_order(order_id, order_data)

def audit_created(order, provider, currency):
    referral = (order.get('metadata') or {}).get('referral') or {}
    audit.record('order.created', 'user', email=order['user_email'], order_id=order['order_id'], provider=provider,
                 plan=order['plan_name'], days=order['duration'], amount=order['amount'], currency=currency,
                 inviteCode=referral.get('code'), discount=referral.get('discount'))


def acquire_order_lock(order_id: str):
    """Acquire the per-order processing lock, returns the lock token or None"""
    token = secrets.token_hex(8)
    return token if repository.acquire_order_lock(order_id, token) else None

def release_order_lock(order_id: str, token: str):
    """Release the lock only if this caller still owns it"""
    repository.release_order_lock(order_id, token)


def products_for(user_email, offer=None, currency='CNY') -> list:
    """What this user can buy: [{plan, duration, price, kind, recurring?, regularPrice?, lifetime?, endsAt?,
    priceAfter?, discount?}]. recurring is 'monthly' or 'yearly' for a subscription (USD only), whose discount
    is for the first payment. endsAt and priceAfter are set while a lifetime option is at its offer price.
    Lifetime members are sold the AI pack, and nothing once their AI is lifetime too. With an invite
    code applied and nothing paid yet, every price is discounted (on top of any offer price)."""
    offer = offer if offer is not None else referrals.offer_for(user_email)
    products = _base_products(user_email, currency)
    if offer:
        for product in products:
            product.setdefault('regularPrice', product['price'])
            discount = referrals.discounted_by_waffo if product.get('recurring') else referrals.discounted
            product['price'] = discount(product['price'], offer['discount'])
            if 'priceAfter' in product:
                product['priceAfter'] = referrals.discounted(product['priceAfter'], offer['discount'])
            product['discount'] = str(offer['discount'])
    return products


def _undiscounted_price(user_email, plan_name, duration, currency='CNY'):
    """The price without the invite code discount (an offer price stays)."""
    return next(p['price'] for p in _base_products(user_email, currency) if p['plan'] == plan_name and p['duration'] == duration)


def _base_products(user_email, currency='CNY') -> list:
    memberships, ai_packs = ((USD_MEMBERSHIP_PRODUCTS, USD_AI_PACK_PRODUCTS) if currency == 'USD'
                             else (MEMBERSHIP_PRODUCTS, AI_PACK_PRODUCTS))
    promo = _now_ms() < LIFETIME_PROMO_ENDS_MS
    if entitlements.is_lifetime(repository.get_plan(user_email)):
        if entitlements.has_lifetime_ai(user_email):
            return []
        items, kind = [((AI_PACK, duration), prices) for duration, prices in ai_packs.items()], 'ai_pack'
    else:
        items, kind = list(memberships.items()), 'membership'
    products = []
    for (plan, duration), (offer_price, price) in items:
        product = {'plan': plan, 'duration': duration, 'price': price, 'kind': kind}
        if currency == 'USD' and duration in RECURRING:
            product['recurring'] = RECURRING[duration]
        if duration == LIFETIME_DAYS:
            product['lifetime'] = True
            if promo and offer_price != price:
                product.update(price=offer_price, endsAt=LIFETIME_PROMO_ENDS_MS, priceAfter=price)
        products.append(product)
    return products


def _now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def _order_name(plan_name, duration):
    if plan_name == AI_PACK:
        if duration == LIFETIME_DAYS:
            return "Dictation Studio - Lifetime AI"
        return f"Dictation Studio - AI Pack - {duration} Days"
    if (plan_name, duration) == LIFETIME_PLAN:
        return "Dictation Studio - Lifetime Membership"
    return f"Dictation Studio - {plan_name} Plan - {duration} Days"


def _referral_of(user_email, plan_name, duration, offer, currency='CNY') -> dict:
    """Order metadata: the invite code discount the order was priced with, granted with it."""
    if not offer:
        return {}
    return {'referral': {'inviter': offer['inviter'], 'code': offer['code'], 'discount': str(offer['discount']),
                         'regularAmount': _undiscounted_price(user_email, plan_name, duration, currency)}}


def create_order(user_email, plan_name, duration, pay_type) -> dict:
    """Store a pending order and return it; payment_url is the ZPAY checkout page."""
    if not zpay_configured():
        logger.error("ZPAY_PID / ZPAY_KEY not configured")
        raise PaymentError("Payment is temporarily unavailable", 503)
    if not all([plan_name, duration, pay_type]):
        raise PaymentError("Plan, duration, and payType are required", 400)
    if pay_type not in ZPAY_PAYMENT_TYPES:
        raise PaymentError("Invalid payment type", 400)
    offer = referrals.offer_for(user_email)
    product = next((p for p in products_for(user_email, offer) if p['plan'] == plan_name and p['duration'] == duration),
                   None)
    if not product:
        raise PaymentError("This plan is not available for your account", 400)

    amount = product['price']
    order_id = generate_order_id()
    zpay_params = {
        'money': amount,
        'name': _order_name(plan_name, duration),
        'notify_url': ZPAY_NOTIFY_URL,
        'out_trade_no': order_id,
        'pid': ZPAY_PID,
        'return_url': ZPAY_RETURN_URL,
        'sitename': 'Dictation Studio',
        'type': pay_type
    }
    signature = generate_zpay_signature(zpay_params, ZPAY_KEY)
    # Send exactly the parameters that were signed (empty values are skipped)
    signed_params = {k: v for k, v in zpay_params.items() if v not in (None, '')}
    payment_url = f"{ZPAY_SUBMIT_URL}?" + urlencode({**signed_params, 'sign': signature, 'sign_type': 'MD5'})

    order_data = {
        'order_id': order_id,
        'user_email': user_email,
        'plan_name': plan_name,
        'duration': duration,
        'amount': amount,
        'pay_type': pay_type,
        'status': ORDER_STATUS_PENDING,
        'created_at': int(datetime.now(timezone.utc).timestamp() * 1000),
        'payment_url': payment_url,
        'metadata': {
            'zpay_params': zpay_params,
            'signature': signature,
            **_referral_of(user_email, plan_name, duration, offer),
        }
    }
    store_order(order_id, order_data)
    audit_created(order_data, 'zpay', 'CNY')
    logger.info(f"Created ZPAY order for user: {user_email}, order: {order_id}, plan: {plan_name}")
    return order_data

def _grant_order(order_id, order_data) -> dict:
    """Grant what the order bought: a plan, AI, or (lifetime offer) both. Each grant is recorded with the
    order id and skipped if it's already there, so a retry after a partial failure grants only the rest."""
    email = order_data['user_email']
    plan_name, duration = order_data['plan_name'], int(order_data['duration'])
    source = f"{order_data.get('provider', 'zpay')}_order"
    # A subscription's payment grants a little more than its period, see payments/subscriptions.py
    days = int((order_data.get('metadata') or {}).get('grantDays') or duration)
    granted = {}
    if plan_name != AI_PACK and not repository.plan_granted_by_order(order_id):
        granted.update(update_user_plan(email, plan_name, days,
                                        False,  # Every order is one payment, a renewal too
                                        from_order=order_id, source=source))
    # A lifetime membership alone has no AI; the lifetime offer includes lifetime AI
    ai_days = days if plan_name == AI_PACK else LIFETIME_DAYS if (plan_name, duration) == LIFETIME_PLAN else 0
    if ai_days and not repository.entitlement_granted_by_order(order_id):
        granted['aiPackExpireTime'] = entitlements.grant_ai(email, ai_days, source, order_id=order_id)
    # Bought with an invite code: the inviter's reward (once, however often this is retried)
    referrals.complete_order(order_id, order_data)
    return granted


def grant_paid_order(order_id, trade_no, paid_money, source: str) -> dict:
    """
    Single entry point for turning a paid order, of ZPAY or Waffo, into a plan.
    Used by the notify callback or webhook, the order-status check and the reconcile job.
    The order is only marked paid after the plan update succeeds, so a failure
    leaves it pending and the provider's retries (or reconcile) can finish it.
    """
    token = acquire_order_lock(order_id)
    if not token:
        return {"success": False, "error": "Payment already being processed"}

    try:
        order_data = repository.get_order(order_id)
        if not order_data:
            return {"success": False, "error": "Order not found"}

        if order_data.get('status') == ORDER_STATUS_PAID:
            logger.info(f"Order {order_id} already processed")
            return {"success": True, "message": "Already processed"}

        expected_amount = order_data.get('amount')
        if not amounts_match(expected_amount, paid_money):
            logger.error(f"Amount mismatch for order {order_id}: expected {expected_amount}, received {paid_money}")
            audit.record('order.paid', source, email=order_data['user_email'], order_id=order_id, outcome='refused',
                         once=True, reason='amount mismatch', expected=str(expected_amount), received=str(paid_money),
                         paymentId=trade_no)
            return {"success": False, "error": "Amount mismatch"}

        try:
            plan_data = _grant_order(order_id, order_data)
        except Exception as e:
            logger.error(f"Error updating user plan for order {order_id}: {str(e)}")
            audit.record('order.paid', source, email=order_data['user_email'], order_id=order_id, outcome='failed',
                         once=True, reason=f"granting failed: {type(e).__name__}", paymentId=trade_no)
            return {"success": False, "error": "Plan update failed"}
        if plan_data:
            order_data['plan_update_result'] = plan_data
            logger.info(f"Updated plan for user {order_data['user_email']} from order {order_id} ({source}): {plan_data}")

        order_data['status'] = ORDER_STATUS_PAID
        order_data['trade_no'] = trade_no or ''
        order_data['paid_at'] = int(datetime.now(timezone.utc).timestamp() * 1000)
        order_data['paid_source'] = source
        store_order(order_id, order_data)
        audit.record('order.paid', source, email=order_data['user_email'], order_id=order_id, paymentId=trade_no,
                     amount=str(expected_amount), currency=order_data.get('currency'))

        return {"success": True}

    finally:
        release_order_lock(order_id, token)


def handle_notify(callback_data: dict):
    """Process a ZPAY callback. Returns (body, http_status); anything but "success" makes ZPAY retry."""
    if not zpay_configured():
        logger.error("ZPAY_PID / ZPAY_KEY not configured")
        return "fail", 500

    missing_fields = [field for field in CALLBACK_REQUIRED_FIELDS if field not in callback_data]
    if missing_fields:
        logger.error(f"Missing required fields: {missing_fields}")
        return "fail", 400

    if callback_data.get('pid') != ZPAY_PID:
        logger.error(f"ZPAY callback pid mismatch: {callback_data.get('pid')}")
        return "fail", 400

    if not verify_zpay_signature(callback_data, ZPAY_KEY, callback_data.get('sign', '')):
        logger.error(f"Invalid ZPAY callback signature for order {callback_data.get('out_trade_no')}")
        return "fail", 400

    out_trade_no = callback_data.get('out_trade_no')
    trade_status = callback_data.get('trade_status')

    if trade_status != 'TRADE_SUCCESS':
        logger.warning(f"Payment not successful for order {out_trade_no}, status: {trade_status}")
        audit.record('webhook.zpay', 'webhook', order_id=out_trade_no, outcome='refused', status=trade_status,
                     paymentId=callback_data.get('trade_no'))
        repository.mark_order_failed_if_pending(out_trade_no)
        return "success", 200  # Return success to stop retries

    result = grant_paid_order(out_trade_no, callback_data.get('trade_no'), callback_data.get('money'), 'notify')
    audit.record('webhook.zpay', 'webhook', order_id=out_trade_no, outcome='ok' if result['success'] else 'failed',
                 status=trade_status, amount=callback_data.get('money'), paymentId=callback_data.get('trade_no'),
                 result=result.get('error') or result.get('message'))
    if result['success']:
        logger.info(f"Successfully processed ZPAY payment for order: {out_trade_no}")
        return "success", 200

    logger.error(f"Failed to process ZPAY payment for order {out_trade_no}: {result['error']}")
    return "fail", 500

def query_zpay_order_status(order_id: str) -> dict | None:
    """Query order status from ZPAY API. ZPAY reports payment as status=1."""
    if not zpay_configured():
        return None
    try:
        response = requests.get(
            ZPAY_API_URL,
            params={'act': 'order', 'pid': ZPAY_PID, 'key': ZPAY_KEY, 'out_trade_no': order_id},
            timeout=10
        )

        if response.status_code == 200:
            result = response.json()
            if str(result.get('code')) == '1':
                return {
                    'status': 'paid' if str(result.get('status')) == '1' else 'pending',
                    'trade_no': result.get('trade_no'),
                    'money': result.get('money')
                }

        return None

    except Exception as e:
        logger.error(f"Error querying ZPAY order status for {order_id}: {str(e)}")
        return None


def get_order_status(user_email: str, order_id: str, query=None) -> dict:
    """The user's order, granted first if the provider (query, by default ZPAY) reports it paid but the
    callback hasn't arrived."""
    query = query or query_zpay_order_status
    order_data = repository.get_order(order_id)
    if not order_data or order_data.get('user_email') != user_email:
        raise PaymentError("Order not found", 404)

    if order_data.get('status') == ORDER_STATUS_PENDING:
        reported = query(order_id)
        if reported and reported.get('status') == 'paid':
            result = grant_paid_order(order_id, reported.get('trade_no'), reported.get('money'), 'status_check')
            if not result['success']:
                logger.error(f"Failed to grant order {order_id} during status check: {result['error']}")
            order_data = repository.get_order(order_id)

    user_info = None
    if order_data.get('status') == ORDER_STATUS_PAID:
        user_info = attach_plan(repository.get_public_user_info(user_email), user_email) or None

    return {
        "orderId": order_id,
        "status": order_data.get('status'),
        "tradeNo": order_data.get('trade_no'),
        "amount": order_data.get('amount'),
        "currency": order_data.get('currency'),
        "planName": order_data.get('plan_name'),
        "duration": order_data.get('duration'),
        "createdAt": order_data.get('created_at'),
        "paidAt": order_data.get('paid_at'),
        "userInfo": user_info
    }


def list_user_orders(user_email: str) -> list:
    """A user's orders of every provider, newest first"""
    return [{
        "orderId": order_data['order_id'],
        "status": order_data['status'],
        "planName": order_data['plan_name'],
        "duration": order_data['duration'],
        "amount": order_data['amount'],
        "currency": order_data['currency'],
        "payType": order_data['pay_type'],
        "createdAt": order_data['created_at'],
        "paidAt": order_data['paid_at']
    } for order_data in repository.list_user_orders(user_email)]


def reconcile_pending_zpay_orders() -> dict:
    return reconcile_pending_orders('zpay', query_zpay_order_status)


def reconcile_pending_orders(provider: str, query) -> dict:
    """
    Ask the provider about its pending orders and grant the ones that were paid.
    Covers lost callbacks and failed plan updates. Run periodically from cron,
    see jobs/reconcile_zpay.py.
    """
    checked = granted = 0
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

    for order_data in repository.iter_pending_orders(provider):
        order_id = order_data['order_id']
        checked += 1
        try:
            reported = query(order_id)
            if reported and reported.get('status') == 'paid':
                result = grant_paid_order(order_id, reported.get('trade_no'), reported.get('money'), 'reconcile')
                if result['success']:
                    granted += 1
                    logger.info(f"Reconciled paid {provider} order {order_id}")
                else:
                    logger.error(f"Failed to reconcile {provider} order {order_id}: {result['error']}")
            elif now_ms - order_data['created_at'] > PENDING_ORDER_EXPIRE_SECONDS * 1000 // 2:
                # Unpaid for a day: mark expired (kept for the order history)
                email = repository.expire_order_if_pending(order_id)
                if email:
                    audit.record('order.expired', 'job', email=email, order_id=order_id)
        except Exception as e:
            logger.error(f"Error reconciling {provider} order {order_id}: {str(e)}")

    return {"checked": checked, "granted": granted}
