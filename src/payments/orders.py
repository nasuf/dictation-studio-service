"""Orders of any provider: stored, granted exactly once, and listed. What was paid is for the provider's service
(waffo_service.py) to find out."""
import logging
import secrets
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from payments import audit, entitlements, referrals, repository
from payments.errors import PaymentError
from payments.plans import attach_plan, update_user_plan
from payments.prices import AI_PACK, LIFETIME_DAYS, LIFETIME_PLAN
from payments.repository import PENDING_ORDER_EXPIRE_SECONDS

logger = logging.getLogger(__name__)

# Order status constants
ORDER_STATUS_PENDING = "pending"
ORDER_STATUS_PAID = "paid"
ORDER_STATUS_EXPIRED = "expired"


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
                 method=order['pay_type'], plan=order['plan_name'], days=order['duration'], amount=order['amount'],
                 currency=currency, inviteCode=referral.get('code'), discount=referral.get('discount'))


def acquire_order_lock(order_id: str):
    """Acquire the per-order processing lock, returns the lock token or None"""
    token = secrets.token_hex(8)
    return token if repository.acquire_order_lock(order_id, token) else None


def release_order_lock(order_id: str, token: str):
    """Release the lock only if this caller still owns it"""
    repository.release_order_lock(order_id, token)


def referral_of(offer, product) -> dict:
    """Order metadata: the invite code discount the order was priced with, granted with it."""
    if not offer:
        return {}
    return {'referral': {'inviter': offer['inviter'], 'code': offer['code'], 'discount': str(offer['discount']),
                         'regularAmount': product['regularPrice']}}


def _grant_order(order_id, order_data) -> dict:
    """Grant what the order bought: a plan, AI, or (lifetime offer) both. Each grant is recorded with the
    order id and skipped if it's already there, so a retry after a partial failure grants only the rest."""
    email = order_data['user_email']
    plan_name, duration = order_data['plan_name'], int(order_data['duration'])
    source = f"{order_data['provider']}_order"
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
    Single entry point for turning a paid order, into a plan.
    Used by the webhook, the order-status check and the reconcile job.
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


def get_order_status(user_email: str, order_id: str, query) -> dict:
    """The user's order, granted first if the provider (query) reports it paid but its message hasn't arrived."""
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


def reconcile_pending_orders(provider: str, query) -> dict:
    """
    Ask the provider about its pending orders and grant the ones that were paid.
    Covers lost callbacks and failed plan updates. Run periodically from cron,
    see jobs/reconcile_orders.py.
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
