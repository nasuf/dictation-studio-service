"""Invite codes, for new users only. An account that never had a membership or AI (not even one
granted by an admin or a code) may bind someone's code; its first paid order is discounted
(30% off when the inviter is a lifetime member, else 20% off). Once it's paid and its refund period is over, the
inviter is rewarded: 30 days of membership (7 if the friend pays by the month), or as many of AI for a lifetime member, or
nothing when they have lifetime AI too. Every step is recorded in billing.referral_events for the admin pages."""
import logging
import secrets
from decimal import ROUND_HALF_UP, ROUND_UP, Decimal

from payments import entitlements, repository
from payments.errors import PaymentError
from payments.plans import update_user_plan

logger = logging.getLogger(__name__)

# No 0/O or 1/I, which are easily mixed up when read out or typed
CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
CODE_LENGTH = 6

DISCOUNT = Decimal('0.80')
LIFETIME_INVITER_DISCOUNT = Decimal('0.70')
REWARD_DAYS = 30
# For a friend who pays by the month: a full month would be worth more than what they paid
MONTHLY_REWARD_DAYS = 7



class InviteError(PaymentError):
    """A refused invite code. reason: not_found, own_code, already_bound, existing_member or race."""
    def __init__(self, message, status, reason):
        super().__init__(message, status)
        self.reason = reason


def normalize(code):
    """The code as stored (uppercase, no spaces), or None if it can't be one."""
    code = ''.join(str(code or '').split()).upper()
    if len(code) != CODE_LENGTH or any(c not in CODE_ALPHABET for c in code):
        return None
    return code


def get_or_create_code(email):
    """The user's invite code, created the first time."""
    for _ in range(8):
        code = repository.create_invite_code(
            email, ''.join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH)))
        if code:
            return code
    raise RuntimeError("Could not find a free invite code")


def discount_for(inviter_plan):
    return LIFETIME_INVITER_DISCOUNT if entitlements.is_lifetime(inviter_plan) else DISCOUNT


def discounted(price, discount, rounding=ROUND_HALF_UP):
    """'29.00' at 0.80 -> '23.20'."""
    return str((Decimal(price) * discount).quantize(Decimal('0.01'), rounding=rounding))


def discounted_by_waffo(price, discount):
    """The first payment of a subscription, where Waffo takes the discount off itself: it rounds what it takes
    off down, so '5.99' at 0.80 -> '4.80'."""
    return discounted(price, discount, ROUND_UP)


def bind(invitee, code, source):
    """Bind the invitee to an invite code. Returns {code, discount}; raises PaymentError with the reason
    otherwise. Refusals for an existing code are recorded too, so the admin can see why one didn't apply."""
    entered = code
    code = normalize(code)
    owner = repository.invite_code_owner(code) if code else None
    if not owner:
        raise InviteError("Invite code not found", 404, 'not_found')

    def refuse(message, status, reason):
        # What was typed, capped: it may carry any amount of whitespace
        repository.record_referral_event('bind_rejected', invitee, owner, code,
                                         detail={'reason': reason, 'source': source, 'entered': str(entered)[:32]})
        raise InviteError(message, status, reason)

    if owner == invitee:
        refuse("You can't use your own invite code", 400, 'own_code')
    state = repository.referral_state(invitee)
    if state['binding']:
        refuse("An invite code is already applied to this account", 409, 'already_bound')
    if state['was_member']:
        refuse("Invite codes are only for new users", 409, 'existing_member')
    if not repository.bind_referral(invitee, owner, code, source):
        # Bound, or got a membership, in the meantime
        refuse("An invite code can no longer be applied to this account", 409, 'race')
    logger.info(f"Bound {invitee} to the invite code of {owner} ({source})")
    return {'code': code, 'discount': str(discount_for(repository.get_plan(owner)))}


def bind_at_login(email, code, is_new):
    """The invite code sent with a login: {bound, code, discount} or {bound: False, error, reason}.
    None if there's nothing to tell: no code, or the one already applied (an email sign-up keeps its code
    in the Supabase profile, so every login sends it again)."""
    if not code:
        return None

    def bound_to_it():
        binding = repository.referral_state(email)['binding']
        return bool(binding) and binding['code'] == normalize(code)

    try:
        if bound_to_it():
            return None
        return {'bound': True, **bind(email, code, 'signup' if is_new else 'link')}
    except InviteError as e:
        # An email sign-in sends the code twice at once (the form and the session listener): the
        # one that lost the race has nothing to tell either
        if e.reason in ('already_bound', 'race') and bound_to_it():
            return None
        return {'bound': False, 'error': e.message, 'reason': e.reason}
    except Exception as e:
        logger.error(f"Error binding an invite code at login: {type(e).__name__}")
        return {'bound': False, 'error': "Invite code could not be applied", 'reason': 'error'}


def offer_for(email, state=None):
    """{inviter, code, discount} when the user's next order is discounted, else None: they're bound and
    still new (no membership since, from that order or any other way)."""
    state = state or repository.referral_state(email)
    binding = state['binding']
    if not binding or state['was_member'] or binding.get('firstOrderId'):
        return None
    return {'inviter': binding['inviter'], 'code': binding['code'],
            'discount': discount_for(binding.get('inviterPlan'))}


def _reward_for(inviter, bought_days):
    """(type, days) the inviter gets now: membership days, AI days for a lifetime member, or nothing."""
    days = MONTHLY_REWARD_DAYS if bought_days <= 31 else REWARD_DAYS
    if not entitlements.is_lifetime(repository.get_plan(inviter)):
        return 'membership', days
    if entitlements.has_lifetime_ai(inviter):
        return 'none', 0
    return 'ai', days


def complete_order(order_id, order_data):
    """After a discounted order granted the invitee: record it as their first order. Safe to call again on a retry.
    The inviter's reward follows once it can't be refunded any more, see release_due."""
    referral = (order_data.get('metadata') or {}).get('referral')
    if not referral:
        return
    invitee = order_data['user_email']
    if not repository.complete_referral_order(invitee, order_id, referral['discount'], referral['regularAmount'],
                                              order_data['amount']):
        # A second discounted order paid after the first (both were open): no second reward
        repository.record_referral_event('extra_discounted_order', invitee, referral.get('inviter'),
                                         referral.get('code'), order_id, {'amount': order_data['amount']})
        logger.warning(f"Order {order_id} was discounted, but {invitee} had paid a discounted order already")


def release_due(refund_state) -> int:
    """Reward the inviters whose friends' refund period is over. Run by jobs/reconcile_orders.py. refund_state(order)
    asks the provider: 'none', 'pending', 'refunded' or 'failed' (the money stays with us), or None if it can't be
    asked. Returns how many were rewarded."""
    released = 0
    for due in repository.due_rewards():
        try:
            order = repository.get_order(due['order_id'])
            state = refund_state(order)
            if state == 'refunded':
                repository.cancel_referral_reward(due['invitee'], due['order_id'])
                logger.info(f"No reward for order {due['order_id']}: it was refunded")
            elif state in ('none', 'failed'):
                released += _reward(due, order)
            # Else asked again the next time
        except Exception as e:
            logger.error(f"Could not reward the inviter for order {due['order_id']}: {type(e).__name__}: {e}")
    return released


def _reward(due, order) -> bool:
    """What the inviter gets depends on what they are now, not on the day the friend paid."""
    invitee, inviter, order_id = due['invitee'], due['inviter'], due['order_id']
    reward_type, days = _reward_for(inviter, int(order['duration']))
    if not repository.claim_referral_reward(invitee, order_id, reward_type, days):
        return False  # Rewarded already
    # Recorded under its own id: the history tables let an id grant once, so a retry after a grant that
    # went through but failed afterwards doesn't grant it again
    reward_id = f"referral:{order_id}"
    try:
        if reward_type == 'membership' and not repository.plan_granted_by_order(reward_id):
            # Basic, unless they have a higher tier, which update_user_plan keeps
            update_user_plan(inviter, 'Basic', days, False, from_order=reward_id, from_code=due['code'],
                             source='referral')
        elif reward_type == 'ai' and not repository.entitlement_granted_by_order(reward_id):
            entitlements.grant_ai(inviter, days, 'referral', order_id=reward_id, code=due['code'])
    except Exception:
        repository.unclaim_referral_reward(invitee, order_id)
        raise
    repository.record_referral_event('rewarded', invitee, inviter, due['code'], order_id,
                                     {'rewardType': reward_type, 'rewardDays': days})
    logger.info(f"Rewarded {inviter} with {days} days of {reward_type} for the first order of {invitee}")
    return True


def summary_for(email):
    """The user's invite page: their code, the discount it gives, the people who used it, and the
    code applied to their own account, if any."""
    state = repository.referral_state(email)
    code = state['code'] or get_or_create_code(email)
    invitees = state['invitees']
    binding = state['binding']
    offer = offer_for(email, state)
    waiting = [i['rewardDueAt'] for i in invitees if i['rewardDueAt']]
    lifetime_ai = entitlements.is_lifetime(state['plan']) and entitlements.is_lifetime_expiry(state['ai_expire'])
    return {
        'code': code,
        'discount': str(discount_for(state['plan'])),
        # What a friend's first payment earns them now
        'reward': ('none' if lifetime_ai else 'ai' if entitlements.is_lifetime(state['plan']) else 'membership'),
        'rewardDays': 0 if lifetime_ai else REWARD_DAYS,
        'rewardDaysMonthly': 0 if lifetime_ai else MONTHLY_REWARD_DAYS,
        # Added this long after the payment, once it can't be refunded any more
        'rewardAfterDays': repository.REWARD_HOLD_DAYS,
        # Rewards on their way, and when the next one is due
        'waiting': 0 if lifetime_ai else len(waiting),
        'nextRewardAt': min(waiting) if waiting and not lifetime_ai else None,
        'invited': len(invitees),
        'paid': sum(1 for i in invitees if i['paidAt'] and not i['refundedAt']),
        'membershipDays': sum(i['rewardDays'] or 0 for i in invitees if i['rewardType'] == 'membership'),
        'aiDays': sum(i['rewardDays'] or 0 for i in invitees if i['rewardType'] == 'ai'),
        'applied': binding and {'code': binding['code'], 'used': bool(binding.get('firstOrderId')),
                                'discount': str(offer['discount']) if offer else None},
        # A code can still be applied to this account
        'canApply': not binding and not state['was_member'],
    }
