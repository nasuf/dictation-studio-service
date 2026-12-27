"""Admin user management: list users, set plans and roles for a list of emails."""
import logging
from datetime import datetime, timedelta, timezone

from auth import repository
from auth.errors import AuthError
from auth.login_service import parse_user_data
from payments import audit, plans

logger = logging.getLogger(__name__)


def _now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def list_users():
    users = plans.attach_plans([parse_user_data(user_data) for user_data in repository.iter_users()])
    logger.info(f"Retrieved {len(users)} users")
    return users


def _update_each(emails, update, what, success_message):
    """Run update(email) for every existing user. Returns (results, success_count, failure_count)."""
    results = []
    for email in emails:
        if not repository.user_exists(email):
            logger.warning(f"Attempted to update {what} for non-existent user: {email}")
            results.append({"email": email, "success": False, "message": "User not found"})
            continue
        try:
            update(email)
            repository.set_user_field(email, 'updated_at', _now_ms())
            logger.info(f"Updated {what} for user {email}: {success_message}")
            results.append({"email": email, "success": True, "message": success_message})
        except Exception as e:
            logger.error(f"Error updating {what} for user {email}: {str(e)}")
            results.append({"email": email, "success": False, "message": f"Error updating {what}"})

    success_count = sum(1 for result in results if result['success'])
    return results, success_count, len(results) - success_count


def set_plans(emails, new_plan, duration, actor=None):
    """Set the plan {name, expireTime} of each user; expireTime is now + duration days, or None. actor: the admin."""
    if not emails or not new_plan:
        raise AuthError("Emails list and plan are required", 400)

    expire_time = int((datetime.now(timezone.utc) + timedelta(days=duration)).timestamp() * 1000) if duration else None
    plan_data = {"name": new_plan, "expireTime": expire_time}

    def update(email):
        before = plans.get_plan(email) or {}
        plans.set_plan(email, plan_data, 'admin_set')
        audit.record('admin.set_plan', 'admin', actor=actor, email=email, plan=new_plan, expireTime=expire_time,
                     before=before.get('name'), beforeExpireTime=before.get('expireTime'))
    return _update_each(emails, update, 'plan',
                        f"Plan updated to {new_plan} with expiration {expire_time}")


def set_roles(emails, new_role, actor=None):
    if not emails or not new_role:
        raise AuthError("Emails list and role are required", 400)

    def update(email):
        repository.set_user_field(email, 'role', new_role)
        audit.record('admin.set_role', 'admin', actor=actor, email=email, role=new_role)
    return _update_each(emails, update, 'role',
                        f"Role updated to {new_role}")
