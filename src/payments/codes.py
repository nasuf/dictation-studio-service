"""Membership verification codes: admins generate them, users or admins redeem them once."""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from config import VERIFICATION_CODE_EXPIRE_SECONDS
from payments import audit, repository
from payments.errors import PaymentError
from payments.plans import get_plan_name_by_duration, update_user_plan

# Membership duration presets (days). No new permanent codes; already issued ones keep their stored days.
DURATION_MAPPING = {
    '30days': 30,
    '60days': 60,
    '90days': 90,
}


def _hash_part(random_part, duration, timestamp):
    return hashlib.sha256(f"{random_part}:{duration}:{timestamp}".encode()).hexdigest()[:8]


def generate_code(duration, days, actor=None):
    """Store a new code for `days` of membership and return the full code. actor: the admin."""
    random_part = secrets.token_hex(8)
    timestamp = datetime.now(timezone.utc).timestamp()
    repository.save_verification_code(random_part, {'timestamp': timestamp, 'duration': duration, 'days': days})
    # Only its start: the whole code is worth a membership until it's used
    audit.record('admin.code_created', 'admin', actor=actor, codeStart=random_part[:4], days=days)
    return f"{random_part}-{_hash_part(random_part, duration, timestamp)}"


def _check_code(code):
    """Return (random_part, code_data) for a valid stored code, else raise PaymentError."""
    if not code or '-' not in code:
        raise PaymentError("Invalid verification code format", 400)
    random_part, hash_part = code.split('-')
    code_data = repository.get_verification_code(random_part)
    if not code_data:
        raise PaymentError("Verification code not found or expired", 404)
    if hash_part != _hash_part(random_part, code_data.get('duration'), code_data.get('timestamp')):
        raise PaymentError("Invalid verification code", 400)
    return random_part, code_data


def _grant_with_code(random_part, code_data, grant):
    """Use the code up first, so two requests can't both redeem it; put it back if the grant fails."""
    if not repository.claim_verification_code(random_part):
        raise PaymentError("Verification code not found or expired", 404)
    try:
        return grant()
    except Exception:
        repository.restore_verification_code(random_part, code_data)
        raise


def redeem_code(user_email, code):
    """A user redeems a code for themselves: always a Premium plan."""
    random_part, code_data = _check_code(code)
    return _grant_with_code(random_part, code_data,
                            lambda: update_user_plan(user_email, "Premium", code_data.get('days'), False,
                                                     from_code=code, source='code'))


def assign_code(user_email, code, actor=None):
    """An admin (actor) assigns a code to a user: the plan tier follows the number of days."""
    if not repository.user_exists(user_email):
        raise PaymentError(f"User with email {user_email} not found", 404)
    random_part, code_data = _check_code(code)
    days = code_data.get('days')
    # 续期、保留较高级别计划、记录历史都由 update_user_plan 统一处理
    plan = _grant_with_code(random_part, code_data,
                            lambda: update_user_plan(user_email, get_plan_name_by_duration(days), days, False,
                                                     from_code=code, source='code'))
    audit.record('admin.code_assigned', 'admin', actor=actor, email=user_email, code=code, days=days)
    return plan


def list_active_codes():
    codes = []
    for random_part, code_info in repository.iter_verification_codes():
        created_time = datetime.fromtimestamp(code_info.get('timestamp', 0))
        expires_at = created_time + timedelta(seconds=VERIFICATION_CODE_EXPIRE_SECONDS)
        remaining_seconds = (expires_at - datetime.now()).total_seconds()
        if remaining_seconds <= 0:
            continue
        duration = code_info.get('duration')
        codes.append({
            'code_part': random_part,
            'full_code': f"{random_part}-{_hash_part(random_part, duration, code_info.get('timestamp'))}",
            'duration': duration,
            'days': code_info.get('days'),
            'created_at': int(created_time.timestamp() * 1000),
            'expires_at': int(expires_at.timestamp() * 1000),
            'remaining_seconds': int(remaining_seconds)
        })
    return codes
