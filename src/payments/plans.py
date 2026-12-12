"""Membership plans and dictation quota: every plan grant goes through update_user_plan."""
import json
import logging
from datetime import datetime, timedelta, timezone

from config import USER_PLAN_DEFAULT
from payments import repository

logger = logging.getLogger(__name__)

# Videos a Free user can start per 30-day cycle
FREE_DICTATION_LIMIT = 8

def get_plan_name_by_duration(days_duration):
    """
    Determine the plan name based on membership duration in days
    
    Args:
        days_duration (int): Membership duration in days, -1 indicates permanent/lifetime
        
    Returns:
        str: Plan name (Premium/Pro/Basic/Free)
    """
    if days_duration == -1:  # Permanent/lifetime membership
        return "Premium"
    elif days_duration >= 90:  # 90 days or more
        return "Premium"
    elif days_duration >= 60:  # 60-89 days
        return "Pro"
    elif days_duration >= 30:  # 30-59 days
        return "Basic"
    elif days_duration > 0:  # Less than 30 days but greater than 0
        return "Basic"
    else:  # 0 or negative (except -1)
        return "Free"

def _granted_plan(current_plan, plan_name, duration, isRecurring, user_email):
    """The plan after adding `duration` days to current_plan (None if the user has none)."""
    # 计算新的过期时间
    now = datetime.now(timezone.utc)
    new_expire_time = now + timedelta(days=duration)

    # 如果有当前计划且未过期，累加时长
    if current_plan and current_plan.get('expireTime'):
        try:
            expire_time_value = current_plan['expireTime']

            # Handle only millisecond timestamp format
            if isinstance(expire_time_value, (int, float)):
                current_expire_timestamp_ms = int(expire_time_value)
                current_expire_time = datetime.fromtimestamp(current_expire_timestamp_ms / 1000, tz=timezone.utc)
            else:
                raise ValueError(f"Invalid expireTime format: expected int/float, got {type(expire_time_value)}")

            # 如果当前计划未过期，从当前过期时间开始累加
            if current_expire_time > now:
                new_expire_time = current_expire_time + timedelta(days=duration)

            # 确定最终的计划名称（保留较高级别的计划）
            current_plan_name = current_plan.get('name', 'Free')
            plan_levels = {'Premium': 3, 'Pro': 2, 'Basic': 1, 'Free': 0}
            if plan_levels.get(current_plan_name, 0) >= plan_levels.get(plan_name, 0):
                plan_name = current_plan_name

            # 保持原有的recurring状态，如果当前是recurring的话
            # Older plans store it as the string 'false', which is truthy
            isRecurring = str(current_plan.get('isRecurring', isRecurring)).lower() == 'true'
        except (ValueError, TypeError, OSError) as e:
            logger.warning(f"Error parsing current expire time for user {user_email}: {str(e)}")
            # 如果解析当前过期时间失败，使用新计算的值

    return {
        "name": plan_name,
        "expireTime": int(new_expire_time.timestamp() * 1000) if not isRecurring else None,
        "nextPaymentTime": int(new_expire_time.timestamp() * 1000) if isRecurring else None,
        "isRecurring": isRecurring,
        "status": "active"
    }


def update_user_plan(user_email, plan_name, duration, isRecurring=False, from_order=None, from_code=None,
                     source='admin'):
    """
    Add `duration` days of `plan_name` to the user's plan, keeping the higher tier, and record it.

    Args:
        user_email (str): User's email
        plan_name (str): Plan name (Premium/Pro/Basic/Free)
        duration (int): Number of days to add
        isRecurring (bool): Whether the plan is recurring
        from_order (str, optional): Order number that triggered this update (at most one grant per order)
        from_code (str, optional): Verification code that triggered this update
        source (str): What granted it: zpay_order, code, stripe or admin

    Returns:
        dict: Updated plan data
    """
    history = {
        'time': _now_ms(),
        'days_added': duration,
        'order_id': from_order,
        'code': from_code,
        'source': source,
    }
    # The user's row stays locked from the read to the write, so concurrent grants stack
    plan_data = repository.grant_plan(
        user_email, lambda current: (_granted_plan(current, plan_name, duration, isRecurring, user_email), history))

    # 如果用户获得了付费计划（不是Free），删除quota信息
    if plan_name != 'Free':
        repository.delete_quota(user_email)
        logger.info(f"Deleted quota information for user {user_email} after upgrading to {plan_name} plan")

    return plan_data


def _now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def get_plan(user_email):
    """The user's plan dict, or None if they have none."""
    return repository.get_plan(user_email)


def ensure_plan(user_email):
    """The user's plan, giving them the default plan first if they have none (new users)."""
    return repository.ensure_plan(user_email, json.loads(USER_PLAN_DEFAULT))


def set_plan(user_email, plan_data, source):
    """Replace the plan as is (admin set). update_user_plan is for adding days."""
    repository.save_plan(user_email, plan_data, {'time': _now_ms(), 'source': source})


def with_plan(user_info, plan):
    """Put the stored plan into a user dict built from the Redis hash, whose own 'plan' field is stale."""
    user_info.pop('plan', None)
    if plan is not None:
        user_info['plan'] = plan
    return user_info


def attach_plan(user_info, user_email):
    """with_plan for one user (one query); {} stays {}."""
    if not user_info:
        return user_info
    return with_plan(user_info, repository.get_plan(user_email))


def get_all_plans():
    """{email: plan} for every user with a plan."""
    return repository.get_all_plans()


def attach_plans(users):
    """with_plan for a list of user dicts with an 'email' key (one query for all)."""
    plans = repository.get_all_plans()
    for user_info in users:
        with_plan(user_info, plans.get(user_info.get('email')))
    return users

def is_plan_valid(user_info):
    """Check if user's plan is valid"""
    # If user has permanent plan, always return True
    if user_info.get("isPermanent", False):
        return True
    
    # Check expiration time for non-permanent plans
    expire_time_value = user_info.get("expireTime")
    if not expire_time_value:
        return False
    
    try:
        current_timestamp_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        
        # Handle only millisecond timestamp format
        if isinstance(expire_time_value, (int, float)):
            expire_timestamp_ms = int(expire_time_value)
        else:
            return False
            
        return expire_timestamp_ms > current_timestamp_ms
    except (ValueError, TypeError, OSError):
        return False

def has_unlimited_dictation(plan):
    """A paid plan that hasn't expired. The default plan for new users is named 'Free' and gets the quota.
    expireTime None on a paid plan means no end date (admin set without duration, Stripe recurring)."""
    if not plan or plan.get('name') in (None, '', 'Free'):
        return False
    expire_time = plan.get('expireTime')
    if expire_time is None:
        return True
    return isinstance(expire_time, (int, float)) and expire_time > _now_ms()


def opened_videos(user_id):
    """The "<channel_id>:<video_id>" keys a Free user has opened on the quota (they stay open), or None
    when every video is open to them: a paid plan, or an admin."""
    user_data = repository.get_user_data(user_id) or {}
    if has_unlimited_dictation(repository.get_plan(user_id)) or user_data.get('role', '').strip('"').lower() == 'admin':
        return None
    try:
        quota = json.loads(user_data.get('quota') or '{}')
    except (json.JSONDecodeError, UnicodeDecodeError):
        quota = {}
    return set(quota.get('history', []))


def init_quota(user_email):
    if not repository.user_exists(user_email):
        return {"error": "User not found"}, 404
    quota = {
        "init_time": int(datetime.now(timezone.utc).timestamp() * 1000),
        "cycle_init_time": int(datetime.now(timezone.utc).timestamp() * 1000),
        "videos": [],
        "history": []
    }
    repository.save_quota(user_email, quota)
    return quota

def check_dictation_quota(user_id, channel_id, video_id):
    """
    Check if a user has sufficient dictation quota
    
    Args:
        user_id (str): User ID
        channel_id (str): Channel ID
        video_id (str): Video ID
        
    Returns:
        dict: Dictionary containing quota information
    """
    user_data = repository.get_user_data(user_id)
    plan_info = repository.get_plan(user_id)

    # Paid plans have no limit
    if has_unlimited_dictation(plan_info):
        return {
            "used": 0,
            "limit": -1,  # Use -1 to represent unlimited
            "canProceed": True,
            "notifyQuota": False,
        }
    
    # Video key
    video_key = f"{channel_id}:{video_id}"
    
    # Get quota information from user data
    quota_info = None
    if user_data and 'quota' in user_data:
        try:
            quota_info = json.loads(user_data['quota'])
        except (json.JSONDecodeError, UnicodeDecodeError):
            quota_info = None
    else:
        quota_info = init_quota(user_id)  # also saves it
        # Calculate end date for display (30 days after cycle start)
        cycle_start_ms = quota_info["cycle_init_time"]
        cycle_start_date = datetime.fromtimestamp(cycle_start_ms / 1000, tz=timezone.utc)
        end_date = cycle_start_date + timedelta(days=30)
        
        return {
            "used": 0,
            "limit": FREE_DICTATION_LIMIT,
            "canProceed": True,
            "notifyQuota": True,
            "startDate": int(cycle_start_date.timestamp() * 1000),
            "endDate": int(end_date.timestamp() * 1000)
        }
    
    # Check if current video is already in history
    video_in_history = video_key in quota_info.get("history", [])
    
    # Get first use time
    try:
        cycle_init_timestamp = quota_info["cycle_init_time"]
        cycle_init_time = datetime.fromtimestamp(cycle_init_timestamp / 1000, tz=timezone.utc)
    except (ValueError, KeyError, TypeError):
        cycle_init_time = datetime.now(timezone.utc)
        cycle_init_timestamp = int(cycle_init_time.timestamp() * 1000)
        quota_info["cycle_init_time"] = cycle_init_timestamp
    
    now = datetime.now(timezone.utc)
    
    # Calculate end date of 30-day period
    end_date = cycle_init_time + timedelta(days=30)
    
    # If current time has passed end date, reset first use time and quota
    if now > end_date:
        # Calculate how many complete 30-day cycles have passed
        days_passed = (now - cycle_init_time).days
        cycles = days_passed // 30
        
        # Update first use time to start of most recent cycle
        cycle_init_time = cycle_init_time + timedelta(days=cycles * 30)
        quota_info["cycle_init_time"] = int(cycle_init_time.timestamp() * 1000)
        
        # Update end date
        end_date = cycle_init_time + timedelta(days=30)
        
        # Clear quota records for current cycle (keep history records)
        quota_info["videos"] = []

        # Update latesquota in redis
        logger.info(f"Updated quota for user {user_id} to {quota_info}")
        repository.save_quota(user_id, quota_info)
    # Get user's used quota for current cycle
    used_videos = quota_info.get("videos", [])
    used_count = len(used_videos)
    
    # If video is already in history, allow continue but don't count in used quota
    if video_in_history:
        return {
            "used": used_count,
            "limit": FREE_DICTATION_LIMIT,
            "canProceed": True,
            "notifyQuota": False,
            "startDate": int(cycle_init_time.timestamp() * 1000),
            "endDate": int(end_date.timestamp() * 1000)
        }
    
    # If not reached limit, can proceed
    if used_count < FREE_DICTATION_LIMIT:
        return {
            "used": used_count,
            "limit": FREE_DICTATION_LIMIT,
            "canProceed": True,
            "notifyQuota": True,
            "startDate": int(cycle_init_time.timestamp() * 1000),
            "endDate": int(end_date.timestamp() * 1000)
        }
    else:
        return {
            "used": used_count,
            "limit": FREE_DICTATION_LIMIT,
            "canProceed": False,
            "notifyQuota": True,
            "startDate": int(cycle_init_time.timestamp() * 1000),
            "endDate": int(end_date.timestamp() * 1000)
        }

def register_dictation_video(user_id, channel_id, video_id):
    """
    Register a video to user's dictation quota
    
    Args:
        user_id (str): User ID
        channel_id (str): Channel ID
        video_id (str): Video ID
        
    Returns:
        bool: Whether registration was successful
    """
    logger.info(f"Registering video for user {user_id}")
    
    user_data = repository.get_user_data(user_id)
    plan_info = repository.get_plan(user_id)

    # Paid plans don't use the quota, return success directly
    if has_unlimited_dictation(plan_info):
        return True
    
    video_key = f"{channel_id}:{video_id}"
    
    # Get quota information from user data
    quota_info = None
    if user_data and 'quota' in user_data:
        try:
            quota_info = json.loads(user_data['quota'])
        except (json.JSONDecodeError, UnicodeDecodeError):
            quota_info = None
    
    # If no quota information, initialize
    if not quota_info:
        quota_info = {
            "cycle_init_time": int(datetime.now(timezone.utc).timestamp() * 1000),
            "videos": [],
            "history": []
        }
    
    # Check if video is already in history
    if video_key in quota_info.get("history", []):
        return True
    
    # Get first use time
    try:
        cycle_init_timestamp = quota_info["cycle_init_time"]
        cycle_init_time = datetime.fromtimestamp(cycle_init_timestamp / 1000, tz=timezone.utc)
    except (ValueError, KeyError, TypeError):
        cycle_init_time = datetime.now(timezone.utc)
        cycle_init_timestamp = int(cycle_init_time.timestamp() * 1000)
        quota_info["cycle_init_time"] = cycle_init_timestamp
    
    now = datetime.now(timezone.utc)
    
    # Calculate end date of 30-day period
    end_date = cycle_init_time + timedelta(days=30)
    
    # If current time has passed end date, reset first use time and quota
    if now > end_date:
        # Calculate how many complete 30-day cycles have passed
        days_passed = (now - cycle_init_time).days
        cycles = days_passed // 30
        
        # Update first use time to start of most recent cycle
        cycle_init_time = cycle_init_time + timedelta(days=cycles * 30)
        quota_info["cycle_init_time"] = int(cycle_init_time.timestamp() * 1000)
        
        # Clear quota records for current cycle (keep history records)
        quota_info["videos"] = []
    
    # Get user's used quota for current cycle
    used_videos = quota_info.get("videos", [])
    used_count = len(used_videos)
    
    # If limit reached, return failure
    if used_count >= FREE_DICTATION_LIMIT:
        return False
    
    # Add video to current cycle quota list
    if video_key not in used_videos:
        used_videos.append(video_key)
        quota_info["videos"] = used_videos
    
    # Add video to permanent history record
    history = quota_info.get("history", [])
    if video_key not in history:
        history.append(video_key)
        quota_info["history"] = history
    
    # Save updated quota information to user record
    repository.save_quota(user_id, quota_info)
    
    return True

def check_expired_plans():
    """Reset expired non-recurring plans to Free. Run from cron, see jobs/check_expired_plans.py."""
    try:
        current_timestamp_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        # Anything 50+ years out is a permanent membership
        permanent_threshold_ms = current_timestamp_ms + (365 * 50 * 24 * 60 * 60 * 1000)
        expired_count = 0

        for user_email, plan_data in repository.iter_user_plans():

            expire_time_value = plan_data.get('expireTime')
            if not expire_time_value:
                continue

            # Handle only millisecond timestamp format
            if not isinstance(expire_time_value, (int, float)):
                logger.warning(f"Invalid expireTime format for user {user_email}: expected int/float, got {type(expire_time_value)}")
                continue
            expire_timestamp_ms = int(expire_time_value)

            if expire_timestamp_ms > permanent_threshold_ms or current_timestamp_ms <= expire_timestamp_ms:
                continue

            # if it is a recurring payment and not cancelled, do not change the status
            if str(plan_data.get('isRecurring')).lower() == 'true' and 'cancelAt' not in plan_data:
                continue

            repository.save_plan(user_email, {'name': 'Free', 'expireTime': None, 'isRecurring': 'false'},
                                 {'time': current_timestamp_ms, 'source': 'expired'})
            logger.info(f"Plan expired for user {user_email}, reset to Free plan")
            expired_count += 1
        return {"message": "Expired plans check completed", "expired": expired_count}
    except Exception as e:
        logger.error(f"Error checking expired plans: {str(e)}")
        return {"error": f"An error occurred while checking expired plans: {str(e)}"}
