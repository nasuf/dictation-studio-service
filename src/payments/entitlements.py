"""Who may use AI features, and the trial allowance for everyone else.

Full AI access: an unexpired paid membership that isn't lifetime (new memberships include AI),
or an unexpired AI pack (sold only to lifetime members), or an admin.
Lifetime members keep unlimited dictation, but without an AI pack they get the trial like Free users.
"""
from datetime import datetime, timedelta, timezone

from payments import repository
from payments.plans import has_unlimited_dictation

AI_FEATURE = 'ai'

# Trial allowance without full AI access
TRIAL_OVERVIEW_VIDEOS = 3       # videos per 30 days whose overview can be opened
TRIAL_ANALYZED_SENTENCES = 3    # analyzed sentences at the start of each video
TRIAL_GLOSSARY_WORDS = 3        # explained words in the missed-words notebook

# Metered kinds: (trial allowance, full access per 30 days). The trial allowance is per day (from midnight
# Beijing time), or per 30 days for the kinds in TRIAL_PER_30_DAYS.
AI_LIMITS = {
    'shadowing': (5, 1500),
    'dictation_summary': (3, 100),
    # Videos practised in semantic dictation: the scoring and the overall summary count as one use
    'semantic_dictation': (2, 100),
}
TRIAL_PER_30_DAYS = {'dictation_summary', 'semantic_dictation'}

# Premium further out than this is a lifetime membership (lifetime codes add 36500 days)
LIFETIME_AFTER_MS = 365 * 50 * 86400000

BEIJING = timezone(timedelta(hours=8))


def _now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def is_lifetime_expiry(expire_time):
    """Whether an expiry (ms) is a lifetime one, a century out."""
    return isinstance(expire_time, (int, float)) and expire_time > _now_ms() + LIFETIME_AFTER_MS


def is_lifetime(plan):
    return is_lifetime_expiry((plan or {}).get('expireTime'))


def ai_expire_time(email):
    """ms when the user's AI pack ends, or None if they never had one."""
    return repository.get_entitlement(email, AI_FEATURE)


def is_admin(email):
    role = (repository.get_user_data(email) or {}).get('role', '')
    return role.strip('"').lower() == 'admin'


def ai_access(email):
    """'membership', 'ai_pack', 'admin' or None (trial)."""
    plan = repository.get_plan(email)
    if has_unlimited_dictation(plan) and not is_lifetime(plan):
        return 'membership'
    expire_time = ai_expire_time(email)
    if expire_time is not None and expire_time > _now_ms():
        return 'ai_pack'
    if is_admin(email):
        return 'admin'
    return None


def has_lifetime_ai(email):
    return is_lifetime_expiry(ai_expire_time(email))


def has_ai(email):
    return ai_access(email) is not None


def grant_ai(email, days, source, order_id=None, code=None):
    """Extend the AI pack by `days`; returns the new expire time (ms)."""
    return repository.grant_entitlement(email, AI_FEATURE, days, _now_ms(), source, order_id=order_id, code=code)


def overview_access(email, channel_id, video_id, unlock=False, full_access=None):
    """{allowed, used, limit}. A trial user spends one of TRIAL_OVERVIEW_VIDEOS when unlocking a video's
    overview (unlock=True); an unlocked video stays open. full_access skips the lookup if already known."""
    if full_access is None:
        full_access = has_ai(email)
    if full_access:
        return {'allowed': True, 'used': 0, 'limit': -1}
    since = datetime.now(timezone.utc) - timedelta(days=30)
    if unlock:
        allowed, used = repository.unlock_ai_video(email, channel_id, video_id, since, TRIAL_OVERVIEW_VIDEOS)
    else:
        allowed, used = repository.ai_video_unlock_status(email, channel_id, video_id, since)
    return {'allowed': allowed, 'used': used, 'limit': TRIAL_OVERVIEW_VIDEOS}


def glossary_access(email, words):
    """The ones among `words` a trial user may see explained: TRIAL_GLOSSARY_WORDS words in all, the first
    ones asked for, and an explained word stays explained."""
    return repository.unlock_glossary_words(email, words, TRIAL_GLOSSARY_WORDS) if words else set()


def ai_quota(email, kind):
    """{used, limit, canProceed, period} for a metered kind."""
    trial_limit, full_limit = AI_LIMITS[kind]
    now = datetime.now(timezone.utc)
    if has_ai(email):
        limit, period, since = full_limit, 'month', now - timedelta(days=30)
    elif kind in TRIAL_PER_30_DAYS:
        limit, period, since = trial_limit, 'month', now - timedelta(days=30)
    else:
        limit, period = trial_limit, 'day'
        since = now.astimezone(BEIJING).replace(hour=0, minute=0, second=0, microsecond=0)
    used = repository.count_ai_usage(email, kind, since)
    return {'used': used, 'limit': limit, 'canProceed': used < limit, 'period': period}


def record_ai_usage(email, kind, units=1):
    repository.record_ai_usage(email, kind, units)
