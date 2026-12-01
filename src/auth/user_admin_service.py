"""Admin user management: list users, set plans and roles for a list of emails."""
import json
import logging
from datetime import datetime, timedelta, timezone

from auth import repository
from auth.errors import AuthError
from auth.login_service import parse_user_data

logger = logging.getLogger(__name__)


def _now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def list_users():
    users = [parse_user_data(user_data) for user_data in repository.iter_users()]
    logger.info(f"Retrieved {len(users)} users")
    return users


def _update_each(emails, field, value, what, success_message):
    """Set one field on every existing user. Returns (results, success_count, failure_count)."""
    results = []
    for email in emails:
        if not repository.user_exists(email):
            logger.warning(f"Attempted to update {what} for non-existent user: {email}")
            results.append({"email": email, "success": False, "message": "User not found"})
            continue
        try:
            repository.set_user_field(email, field, value)
            repository.set_user_field(email, 'updated_at', _now_ms())
            logger.info(f"Updated {what} for user {email} to {value}")
            results.append({"email": email, "success": True, "message": success_message})
        except Exception as e:
            logger.error(f"Error updating {what} for user {email}: {str(e)}")
            results.append({"email": email, "success": False, "message": f"Error updating {what}"})

    success_count = sum(1 for result in results if result['success'])
    return results, success_count, len(results) - success_count


def set_plans(emails, new_plan, duration):
    """Set {name, expireTime} on each user; expireTime is now + duration days, or None."""
    if not emails or not new_plan:
        raise AuthError("Emails list and plan are required", 400)

    expire_time = int((datetime.now(timezone.utc) + timedelta(days=duration)).timestamp() * 1000) if duration else None
    plan_json = json.dumps({"name": new_plan, "expireTime": expire_time})
    return _update_each(emails, 'plan', plan_json, 'plan', f"Plan updated to {new_plan} with expiration {expire_time}")


def set_roles(emails, new_role):
    if not emails or not new_role:
        raise AuthError("Emails list and role are required", 400)
    return _update_each(emails, 'role', new_role, 'role', f"Role updated to {new_role}")
