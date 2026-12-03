"""AI add-on: who has it, and how much metered AI a user may still use.

The AI entitlement is separate from the membership plan: lifetime members keep unlimited dictation
but need the AI pack for AI features. Free users get a small daily allowance.
"""
from datetime import datetime, timedelta, timezone

from payments import repository

AI_FEATURE = 'ai'

# Precomputed sentence analysis is a content gate: free users see this many sentences per video
FREE_ANALYZED_SENTENCES = 3

# Metered kinds: (free per day, AI pack per 30 days)
AI_LIMITS = {
    'shadowing': (5, 1500),
}


def _now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def ai_expire_time(email):
    """ms when the user's AI pack ends, or None if they never had one."""
    return repository.get_entitlement(email, AI_FEATURE)


def has_ai(email):
    expire_time = ai_expire_time(email)
    return expire_time is not None and expire_time > _now_ms()


def grant_ai(email, days, source, order_id=None, code=None):
    """Extend the AI pack by `days`; returns the new expire time (ms)."""
    return repository.grant_entitlement(email, AI_FEATURE, days, _now_ms(), source, order_id=order_id, code=code)


def ai_quota(email, kind):
    """{used, limit, canProceed, period} for a metered kind, using the AI pack limit if the user has one."""
    free_limit, paid_limit = AI_LIMITS[kind]
    now = datetime.now(timezone.utc)
    if has_ai(email):
        limit, period, since = paid_limit, 'month', now - timedelta(days=30)
    else:
        limit, period, since = free_limit, 'day', now.replace(hour=0, minute=0, second=0, microsecond=0)
    used = repository.count_ai_usage(email, kind, since)
    return {'used': used, 'limit': limit, 'canProceed': used < limit, 'period': period}


def record_ai_usage(email, kind, units=1):
    repository.record_ai_usage(email, kind, units)
