"""Who may use AI features, and how much of them.

Full AI access: an unexpired paid membership that isn't lifetime (new memberships include AI),
or an unexpired AI pack (also what a new lifetime membership comes with), or an admin.

Everyone else has a free part, once and for all: AI_LIMITS' first numbers, and the AI features of FREE_DICTATION_LIMIT
videos. For a Free user those are the videos opened for dictation, whichever way they are practised. Lifetime members
without an AI pack dictate every video, and choose the ones to use AI in.
"""
from datetime import datetime, timedelta, timezone

from payments import plans, repository
from payments.plans import FREE_DICTATION_LIMIT, has_unlimited_dictation

AI_FEATURE = 'ai'

# Metered kinds: (free in all, with full access per PERIOD). Keep in step with server/pricing.mjs in the website
AI_LIMITS = {
    'shadowing': (100, 1500),           # voice inputs
    'dictation_summary': (5, 100),      # AI summaries, of either kind of dictation
    # Videos practised by meaning; practising one again is free. The free ones are the videos that are open
    'semantic_dictation': (FREE_DICTATION_LIMIT, 80),
    'report_retry': (20, 100),          # sentences of a report scored again
}
FREE_GLOSSARY_WORDS = 50                # explained words in the missed-words notebook
# A member's allowance starts again every 30 days, counted from the day the access began
PERIOD = timedelta(days=30)
# Not told to anyone: new analyses one member can set off per PERIOD. Those in the library already are free to all
GENERATION_KIND = 'insight_generation'
MAX_GENERATIONS = 40

# Premium further out than this is a lifetime membership (lifetime codes add 36500 days)
LIFETIME_AFTER_MS = 365 * 50 * 86400000

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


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
    """'membership', 'ai_pack', 'admin' or None (the free part)."""
    return _source(email, repository.get_plan(email), lambda: ai_expire_time(email))


def _source(email, plan, pack_ends):
    if has_unlimited_dictation(plan) and not is_lifetime(plan):
        return 'membership'
    expire_time = pack_ends()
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


class Account:
    """What one user may use and has used, read in a single query: the database is far away."""

    def __init__(self, email, channel_id='', video_id=''):
        self.email, self.video = email, (channel_id, video_id)
        self._data = repository.ai_account(email, channel_id, video_id)
        self.plan = self._data['plan']
        self.source = _source(email, self.plan, lambda: self._data['pack_ends'])
        self.trial = self.source is None
        self.since, self.until = EPOCH, None
        if not self.trial:
            grants = {'membership': 'plan_grants', 'ai_pack': 'pack_grants'}.get(self.source)
            began = (_access_began(self._data[grants]) if grants else None) or EPOCH
            self.since = began + (datetime.now(timezone.utc) - began) // PERIOD * PERIOD
            self.until = self.since + PERIOD

    def video_access(self):
        """Whether the AI features of the video are open to the user: {allowed, used, limit}."""
        if not self.trial:
            return {'allowed': True, 'used': 0, 'limit': -1}
        if has_unlimited_dictation(self.plan):
            return {'allowed': self._data['unlocked'], 'used': self._data['ai_videos'], 'limit': FREE_DICTATION_LIMIT}
        quota = plans.check_dictation_quota(self.email, *self.video, plan=self.plan)
        return {'allowed': not quota['notifyQuota'], 'used': quota['used'], 'limit': quota['limit']}

    def used(self, kind):
        if self.trial:
            return self.video_access()['used'] if kind == 'semantic_dictation' else self._data['trial_used'].get(kind, 0)
        since = self.since.timestamp()
        return sum(units for at, units in self._data['recent'].get(kind, ()) if at >= since)

    def quota(self, kind):
        """{used, limit, canProceed, period, resetsAt}. period: 'total' for the free part, which never comes back, or
        'month', which starts again at resetsAt (ms)."""
        used, limit = self.used(kind), AI_LIMITS[kind][0 if self.trial else 1]
        return {'used': used, 'limit': limit, 'canProceed': used < limit, 'period': 'total' if self.trial else 'month',
                'resetsAt': int(self.until.timestamp() * 1000) if self.until else None}


def unlock_video(email, channel_id, video_id):
    """Spend one of the free videos on this one, if it isn't open and one is left. Whether it is open now."""
    account = Account(email, channel_id, video_id)
    if account.video_access()['allowed']:
        return True
    if has_unlimited_dictation(account.plan):
        return repository.unlock_ai_video(email, channel_id, video_id, FREE_DICTATION_LIMIT)
    return plans.register_dictation_video(email, channel_id, video_id)


def release_video(email, channel_id, video_id):
    """Give back a lifetime member's free AI video that was opened for something that then failed."""
    repository.lock_ai_video(email, channel_id, video_id)


def glossary_access(email, words):
    """The ones among `words` a user without full access may see explained: FREE_GLOSSARY_WORDS words in all, the
    first ones asked for, and an explained word stays explained."""
    return repository.unlock_glossary_words(email, words, FREE_GLOSSARY_WORDS) if words else set()


def _access_began(grants):
    """When the access that runs now began: at the first grant since it last ended. grants: [[granted_at (ms),
    days_added, source]], oldest first. Datetime or None."""
    began = until = None
    for grant in grants:
        at, days, source = grant
        if source == 'expired':
            until = at
        elif days is None:  # Set directly by an admin
            began, until = at, float('inf')
        else:
            if until is None or at >= until:
                began = until = at
            until += days * 86400000
    return datetime.fromtimestamp(began / 1000, timezone.utc) if began else None


def ai_quota(email, kind):
    """Account.quota of a metered kind."""
    return Account(email).quota(kind)


def ai_usage(email):
    """Everything metered at once, for the plans page: {full, resetsAt, items: {kind: Account.quota}}."""
    account = Account(email)
    items = {kind: account.quota(kind) for kind in AI_LIMITS}
    return {'full': not account.trial, 'resetsAt': items['shadowing']['resetsAt'], 'items': items}


def may_generate(email):
    """Whether the user may set off one more new video analysis."""
    account = Account(email)
    # Free users only have their few videos
    return account.trial or account.source == 'admin' or account.used(GENERATION_KIND) < MAX_GENERATIONS


def record_ai_usage(email, kind, units=1):
    repository.record_ai_usage(email, kind, units, trial=not has_ai(email))
