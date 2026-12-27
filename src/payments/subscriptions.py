"""Subscriptions in USD on Waffo: monthly and yearly, renewed by Waffo until they are cancelled.

Waffo is asked what was paid (sync); its webhooks only say when to ask. The first payment pays the order that
opened the checkout, and every renewal becomes an order of its own, so each one is granted exactly once by
zpay_service.grant_paid_order, like any other order. billing.subscriptions keeps the state for the plans page.
"""
import logging
from datetime import datetime

import config
from core import waffo
from payments import audit, entitlements, repository, zpay_service
from payments.errors import PaymentError

logger = logging.getLogger(__name__)

# Days of access a payment grants: never less than the period it pays for
GRANT_DAYS = {30: 31, 365: 366}
# On top of the first payment. A failed renewal is tried once more, usually the next day
GRACE_DAYS = 3
# Renewing, or still paid for
LIVE = ('active', 'past_due', 'canceling')
RENEWING = ('active', 'past_due')

_QUERY = """query($store: String!, $ref: String!) {
  subscriptionOrders(storeId: $store, filter: { orderMerchantExternalId: { eq: $ref } }) {
    id status currentPeriodEnd
    payments { id status periodNumber createdAt snapshotAmountDetails { currency subtotal taxAmount total } }
  }
}"""


def order_metadata(product) -> dict:
    """What marks an order as the first payment of a subscription."""
    return {'subscription': {'price': product.get('regularPrice') or product['price']},
            'grantDays': GRANT_DAYS[product['duration']] + GRACE_DAYS}


def first_order_of(order) -> dict | None:
    """The order that opened the subscription this order belongs to, or None if it was a single payment."""
    metadata = order.get('metadata') or {}
    if metadata.get('subscription'):
        return order
    return repository.get_order(metadata['renewalOf']) if metadata.get('renewalOf') else None


def _ms(iso):
    return int(datetime.fromisoformat(iso.replace('Z', '+00:00')).timestamp() * 1000) if iso else None


def _before_tax(details):
    return f"{float(details['total']) - float(details.get('taxAmount') or 0):.2f}"


def sync(order, source, grant=True) -> set:
    """Save the state of the subscription that `order` (its first one) opened, and grant every payment that
    isn't granted yet. Returns the ids of the granted payments, old and new. Raises WaffoError."""
    order_id = order['order_id']
    found = waffo.post('/v1/graphql', {'query': _QUERY, 'variables': {'store': config.WAFFO_STORE_ID,
                                                                      'ref': order_id}})['subscriptionOrders']
    granted = set()
    for subscription in found:
        paid = sorted((p for p in subscription['payments'] if p['status'] == 'succeeded'),
                      key=lambda p: (p.get('periodNumber') or 0, p['createdAt']))
        if not paid:
            continue  # Opened but never paid: nothing to show or to cancel
        now = {
            'waffo_order_id': subscription['id'], 'order_id': order_id, 'email': order['user_email'],
            'plan_name': order['plan_name'], 'duration': order['duration'],
            'price': order['metadata']['subscription']['price'], 'environment': config.WAFFO_ENVIRONMENT,
            # Right after the first payment Waffo may still say pending, without a period
            'status': 'active' if subscription['status'] == 'pending' else subscription['status'],
            'period_end': _ms(subscription.get('currentPeriodEnd'))}
        _audit_change(repository.save_subscription(now), now, source)
        if grant:
            granted |= _grant(order, paid, source)
    return granted


def _audit_change(before, now, source):
    if not before:
        event = 'started'
    elif before['status'] != now['status']:
        event = now['status']
    elif before['period_end'] and (now['period_end'] or 0) > before['period_end']:
        event = 'renewed'
    else:
        return
    audit.record(f'subscription.{event}', source, email=now['email'], order_id=now['order_id'],
                 subscription_id=now['waffo_order_id'], plan=now['plan_name'], days=now['duration'], price=now['price'],
                 status=now['status'], before=before and before['status'], periodEnd=now['period_end'])


def _grant(order, paid, source) -> set:
    done = repository.paid_trade_numbers([p['id'] for p in paid])
    for payment in paid:
        if payment['id'] in done:
            continue
        details = payment['snapshotAmountDetails']
        if order['status'] != zpay_service.ORDER_STATUS_PAID:
            # The checkout session had our price: anything else isn't what was sold
            price = order['metadata']['subscription']['price']
            if details['currency'] == 'USD' and not zpay_service.amounts_match(price, details['subtotal']):
                logger.error(f"Subscription {order['order_id']}: expected {price}, received {details['subtotal']}")
                audit.record('order.paid', source, email=order['user_email'], order_id=order['order_id'], once=True,
                             outcome='refused', reason='amount mismatch', expected=price, received=details['subtotal'],
                             paymentId=payment['id'])
                continue
            target, amount = order['order_id'], order['amount']
        else:
            target, amount = _renewal(order, payment['id'], details)
        result = zpay_service.grant_paid_order(target, payment['id'], amount, source)
        if not result['success']:
            logger.error(f"Failed to grant payment {payment['id']} of {order['order_id']}: {result['error']}")
            continue
        done.add(payment['id'])
        order = {**order, 'status': zpay_service.ORDER_STATUS_PAID}
    return done


def _renewal(order, payment_id, details):
    """Store the order of a renewal. The same payment always gets the same id, so it can't be granted twice."""
    order_id = f"{order['order_id']}_{payment_id}"
    amount = _before_tax(details) if details['currency'] == 'USD' else order['metadata']['subscription']['price']
    if not repository.get_order(order_id):
        zpay_service.store_order(order_id, {
            **{k: order[k] for k in ('user_email', 'plan_name', 'duration', 'currency', 'provider', 'pay_type')},
            'order_id': order_id, 'amount': amount, 'status': zpay_service.ORDER_STATUS_PENDING,
            'created_at': entitlements._now_ms(),
            'metadata': {'renewalOf': order['order_id'], 'grantDays': GRANT_DAYS[order['duration']],
                         'environment': config.WAFFO_ENVIRONMENT}})
    return order_id, amount


def list_for(email) -> list:
    """The user's subscriptions that are renewing or still paid for, newest first."""
    rows = repository.list_subscriptions(LIVE, config.WAFFO_ENVIRONMENT, email=email)
    incomplete = [s for s in rows if not s['period_end']]
    if incomplete:
        for s in incomplete:
            _refresh(s, grant=False)
        rows = repository.list_subscriptions(LIVE, config.WAFFO_ENVIRONMENT, email=email)
    return [{'id': s['waffo_order_id'], 'plan': s['plan_name'], 'duration': s['duration'], 'price': s['price'],
             'status': s['status'], 'periodEnd': s['period_end']} for s in rows]


def is_renewing(email, plan) -> bool:
    return any(s['plan'] == plan and s['status'] in RENEWING for s in list_for(email))


def _cancel(subscription_id, order_id, email, source, reason=None):
    """Ends at the end of the paid period (at once if its last payment failed)."""
    about = {'email': email, 'order_id': order_id, 'subscription_id': subscription_id, 'reason': reason}
    try:
        status = waffo.post('/v1/actions/subscription-order/cancel-order', {'orderId': subscription_id})['status']
    except (waffo.WaffoError, KeyError) as e:
        logger.error(f"Cancelling {subscription_id} failed: {getattr(e, 'status', None)} {e}")
        audit.record('subscription.cancel_requested', source, outcome='failed', once=source == 'job',
                     error=f"{getattr(e, 'status', None)} {e}", **about)
        raise
    repository.set_subscription_status(subscription_id, status)
    audit.record('subscription.cancel_requested', source, status=status, **about)


def cancel(email, subscription_id) -> list:
    """Cancel one of the user's subscriptions. Returns list_for."""
    own = next((s for s in repository.list_subscriptions(LIVE, config.WAFFO_ENVIRONMENT, email=email)
                if s['waffo_order_id'] == subscription_id), None)
    if not own:
        raise PaymentError("Subscription not found", 404)
    if own['status'] in RENEWING:
        try:
            _cancel(subscription_id, own['order_id'], email, 'user')
        except (waffo.WaffoError, KeyError):
            raise PaymentError("The subscription could not be cancelled. Please try again", 503) from None
        logger.info(f"Subscription {subscription_id} cancelled by its user")
    return list_for(email)


def cancel_superseded(email=None) -> int:
    """Stop renewing what a lifetime purchase, of any provider, already includes."""
    count = 0
    lifetime_from = entitlements._now_ms() + entitlements.LIFETIME_AFTER_MS
    for s in repository.superseded_subscriptions(RENEWING, config.WAFFO_ENVIRONMENT, lifetime_from, email):
        try:
            _cancel(s['waffo_order_id'], s['order_id'], s['email'], 'job', 'its user has it for life')
            count += 1
            logger.info(f"Subscription {s['waffo_order_id']} cancelled: its user has it for life")
        except (waffo.WaffoError, KeyError):
            pass  # Logged; the job tries again
    return count


def _refresh(row, grant=True):
    try:
        sync(repository.get_order(row['order_id']), 'reconcile', grant=grant)
    except Exception as e:
        logger.error(f"Refreshing subscription {row['waffo_order_id']} failed: {type(e).__name__} {e}")


def refresh_due() -> int:
    """Ask again about the ones whose period is over or unknown: a webhook got lost, or the payment is late."""
    due = [s for s in repository.list_subscriptions(LIVE, config.WAFFO_ENVIRONMENT)
           if not s['period_end'] or s['period_end'] < entitlements._now_ms()]
    for s in due:
        _refresh(s)
    return len(due)
