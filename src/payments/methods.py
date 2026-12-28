"""The ways to pay, which an admin can close and open again at once. Closing one refuses new orders only: what is
being paid is granted as usual, and subscriptions go on renewing and can be cancelled."""
from payments import audit, repository
from payments.errors import PaymentError

# All through Waffo. alipay, wechat: once, in CNY. card: once, in USD, by card, Apple Pay, Google Pay and what else
# Waffo offers in the buyer's country. subscription: renewing, in USD
METHODS = ('alipay', 'wechat', 'card', 'subscription')


def states() -> list:
    """[{method, isOpen, updatedAt, updatedBy}], for the admin page."""
    switched = repository.payment_method_states()
    return [{'method': m, 'isOpen': switched.get(m, {}).get('is_open', True),
             'updatedAt': switched.get(m, {}).get('updated_at'), 'updatedBy': switched.get(m, {}).get('updated_by')}
            for m in METHODS]


def open_ones() -> set:
    return {s['method'] for s in states() if s['isOpen']}


def is_open(method) -> bool:
    return method in open_ones()


def require(method):
    if not is_open(method):
        raise PaymentError("This way to pay is not available at the moment", 503)


def switch(method, is_open, actor) -> list:
    if method not in METHODS or not isinstance(is_open, bool):
        raise ValueError("method and isOpen are required")
    repository.set_payment_method(method, is_open, actor)
    audit.record('admin.payment_method', 'admin', actor=actor, method=method, isOpen=is_open)
    return states()
