"""The audit trail of billing, read on the admin billing page (billing.audit_log).

Written next to what it describes, never instead of it: a record that can't be saved is logged and the payment
goes on. Pass only what helps to trace an order. No keys, card data, checkout links or whole provider payloads.
"""
import logging

from payments import repository

logger = logging.getLogger(__name__)

CATEGORIES = ('order', 'subscription', 'webhook', 'membership', 'referral', 'admin')
MAX_TEXT = 300


def _short(value):
    return value[:MAX_TEXT] if isinstance(value, str) else value


def record(event, source, *, email=None, order_id=None, subscription_id=None, outcome='ok', actor=None, once=False,
           **detail):
    """once: not again within a day if nothing about it changed, for jobs that meet the same problem every time."""
    try:
        repository.save_audit_event({
            'event': _short(event), 'source': source, 'email': _short(email), 'order_id': _short(order_id),
            'subscription_id': _short(subscription_id), 'outcome': outcome, 'actor': actor,
            'detail': {k: _short(v) for k, v in detail.items() if v is not None}}, once)
    except Exception as e:
        logger.error(f"Audit event {event} of {order_id or subscription_id} was not saved: {type(e).__name__} {e}")
