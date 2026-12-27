"""Admin views of billing: orders, members, invite codes and the referral audit trail. Read-only."""
from config import USER_PREFIX
from core.redis_manager import RedisManager
from payments import audit, entitlements, repository

ORDER_STATUSES = ('pending', 'paid', 'failed', 'expired')
MAX_PAGE = 200

redis_user_client = RedisManager().get_user_client()


def _usernames(emails):
    """{email: username} from the user hashes, in one round trip."""
    emails = list(dict.fromkeys(e for e in emails if e))
    if not emails:
        return {}
    pipe = redis_user_client.pipeline()
    for email in emails:
        pipe.hget(f"{USER_PREFIX}{email}", 'username')
    return {email: (name or '').strip('"') for email, name in zip(emails, pipe.execute())}


def _membership(plan, ai_expire_time):
    """'lifetime_ai', 'lifetime', 'active', 'expired' or 'free'."""
    plan = plan or {}
    if entitlements.is_lifetime(plan):
        return 'lifetime_ai' if entitlements.is_lifetime_expiry(ai_expire_time) else 'lifetime'
    if plan.get('name', 'Free') == 'Free':
        return 'free'
    end = plan.get('expireTime') or plan.get('nextPaymentTime')
    return 'active' if isinstance(end, (int, float)) and end > entitlements._now_ms() else 'expired'


def list_orders(status=None, email=None, limit=50, offset=0):
    if status and status not in ORDER_STATUSES:
        raise ValueError("Unknown order status")
    rows = repository.admin_list_orders(status or None, email or None, min(max(int(limit), 1), MAX_PAGE),
                                        max(int(offset), 0))
    names = _usernames(r['user_email'] for r in rows)
    orders = [{
        'orderId': r['order_id'], 'email': r['user_email'], 'username': names.get(r['user_email'], ''),
        'planName': r['plan_name'], 'duration': r['duration'], 'amount': r['amount'],
        'currency': r['currency'], 'payType': r['pay_type'],
        'status': r['status'], 'createdAt': r['created_at'], 'paidAt': r['paid_at'], 'tradeNo': r['trade_no'],
        'paidSource': r['paid_source'], 'granted': r['plan_update_result'], 'referral': r['referral'],
    } for r in rows]
    return {'orders': orders, 'total': rows[0]['total'] if rows else 0}


def list_members(include_free=False, email=None):
    rows = repository.admin_list_members(include_free, email or None)
    names = _usernames(r['email'] for r in rows)
    return [{
        'email': r['email'], 'username': names.get(r['email'], ''), 'plan': r['plan'],
        'aiExpireTime': r['ai_expire_time'], 'membership': _membership(r['plan'], r['ai_expire_time']),
        'updatedAt': r['updated_at'], 'lastSource': r['last_source'], 'lastGrantedAt': r['last_granted_at'],
        'paidOrders': r['paid_orders'], 'paidTotal': r['paid_total'],
        'paidTotalUsd': r['paid_total_usd'], 'inviteCode': r['invite_code'],
    } for r in rows]


def member_detail(email):
    detail = repository.admin_member_detail(email)
    return {
        'email': email,
        'username': _usernames([email]).get(email, ''),
        'plan': detail['plan'],
        'aiExpireTime': detail['ai_expire_time'],
        'membership': _membership(detail['plan'], detail['ai_expire_time']),
        'inviteCode': detail['invite_code'],
        'planHistory': detail['plan_history'],
        'entitlementHistory': detail['entitlement_history'],
        'orders': detail['orders'],
        'referrals': repository.admin_list_referrals(email),
        'events': [_event(e) for e in repository.admin_list_referral_events(email)],
    }


def list_referrals(email=None):
    referrals = repository.admin_list_referrals(email or None)
    names = _usernames([r['invitee'] for r in referrals] + [r['inviter'] for r in referrals])
    for r in referrals:
        r['inviteeName'], r['inviterName'] = names.get(r['invitee'], ''), names.get(r['inviter'], '')
    return referrals


def list_inviters():
    rows = repository.admin_list_inviters()
    names = _usernames(r['email'] for r in rows)
    return [{
        'email': r['email'], 'username': names.get(r['email'], ''), 'code': r['code'], 'createdAt': r['created_at'],
        'invited': r['invited'], 'paid': r['paid'], 'membershipDays': r['membership_days'], 'aiDays': r['ai_days'],
        'revenue': r['revenue'], 'revenueUsd': r['revenue_usd'],
    } for r in rows]


def _event(r):
    return {'id': r['id'], 'event': r['event'], 'invitee': r['invitee_email'], 'inviter': r['inviter_email'],
            'code': r['code'], 'orderId': r['order_id'], 'detail': r['detail'], 'createdAt': r['created_at']}


def list_referral_events(email=None, limit=MAX_PAGE):
    return [_event(r) for r in repository.admin_list_referral_events(email or None, min(max(int(limit), 1), 500))]


def overview():
    """The numbers at the top of the admin billing page."""
    return repository.admin_billing_overview()


def audit_log(search=None, category=None, problems=False, limit=50, offset=0):
    if category and category not in audit.CATEGORIES:
        raise ValueError("Unknown audit category")
    rows = repository.admin_audit_log((search or '').strip() or None, category or None, problems,
                                      min(max(int(limit), 1), MAX_PAGE), max(int(offset), 0))
    return {'total': rows[0]['total'] if rows else 0, 'events': [{
        'id': r['id'], 'time': r['time'], 'event': r['event'], 'outcome': r['outcome'], 'source': r['source'],
        'actor': r['actor'], 'email': r['email'], 'orderId': r['order_id'], 'subscriptionId': r['subscription_id'],
        'detail': r['detail']} for r in rows]}
