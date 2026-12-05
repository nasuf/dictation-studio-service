"""JWT blacklist, last-active tracking and admin-role checks."""
import json
import logging
import time
from functools import wraps

from flask_jwt_extended import get_jwt_identity

from config import JWT_ACCESS_TOKEN_EXPIRES, USER_PREFIX
from core.redis_manager import RedisManager

redis_manager = RedisManager()
redis_blacklist_client = redis_manager.get_blacklist_client()
redis_user_client = redis_manager.get_user_client()

logger = logging.getLogger(__name__)

# Sorted set in the user DB: member email, score the last authenticated request (ms)
LAST_ACTIVE_KEY = "last_active"

def add_token_to_blacklist(jti): 
    redis_blacklist_client.set(jti, 'true', ex=JWT_ACCESS_TOKEN_EXPIRES)

def is_token_revoked(jwt_header, jwt_payload):
    """flask-jwt-extended token_in_blocklist_loader: reject tokens revoked at logout.
    Runs on every authenticated request, so it also records when the user was last active."""
    revoked = bool(redis_blacklist_client.exists(jwt_payload['jti']))
    if not revoked and jwt_payload.get('sub'):
        redis_user_client.zadd(LAST_ACTIVE_KEY, {jwt_payload['sub']: int(time.time() * 1000)})
    return revoked

def check_admin_role(user_email, redis_client=None):
    """
    Check if a user has admin role
    
    Args:
        user_email (str): User's email to check
        redis_client: Redis client instance (optional, will use default if not provided)
        
    Returns:
        tuple: (is_admin: bool, user_data: dict, error_response: tuple or None)
        - is_admin: True if user is admin, False otherwise
        - user_data: User data dictionary from Redis
        - error_response: Tuple of (error_dict, status_code) if error, None if success
    """
    if redis_client is None:
        redis_client = redis_user_client
    
    try:
        user_key = f"{USER_PREFIX}{user_email}"
        user_data = redis_client.hgetall(user_key)
        
        if not user_data:
            logger.error(f"User data not found for: {user_email}")
            return False, {}, ({"error": "User not found"}, 404)
        
        # Get role, handle both string and JSON formats for compatibility
        role = user_data.get('role', 'user')
        try:
            # Try to parse as JSON if it's a JSON string
            role = json.loads(role)
        except (json.JSONDecodeError, TypeError):
            # If not JSON, use as is
            pass
        
        # Use case-insensitive comparison for consistency
        is_admin = str(role).lower() == 'admin'
        
        if not is_admin:
            logger.warning(f"Non-admin user {user_email} attempted admin action")
            return False, user_data, ({"error": "Admin access required"}, 403)
        
        return True, user_data, None
        
    except Exception as e:
        logger.error(f"Error checking admin role for user {user_email}: {str(e)}")
        return False, {}, ({"error": "An error occurred while checking admin permissions"}, 500)

def is_admin(user_email):
    """Whether the user has the admin role. Unlike check_admin_role, a plain user is not logged as a refusal."""
    role = redis_user_client.hget(f"{USER_PREFIX}{user_email}", 'role') or ''
    try:
        role = json.loads(role)
    except (json.JSONDecodeError, TypeError):
        pass
    return str(role).lower() == 'admin'

def require_admin_role(user_email, redis_client=None):
    """
    Decorator-style function that checks admin role and returns error response if not admin
    
    Args:
        user_email (str): User's email to check
        redis_client: Redis client instance (optional)
        
    Returns:
        tuple or None: (error_dict, status_code) if not admin, None if admin
    """
    is_admin, user_data, error_response = check_admin_role(user_email, redis_client)
    return error_response

def admin_required(include_user_data=False):
    """
    Decorator for admin-only endpoints
    
    Args:
        include_user_data (bool): If True, admin user data will be passed to the decorated function
        
    Usage:
        @admin_required()
        def admin_only_endpoint(self):
            # Only admin can access this
            
        @admin_required(include_user_data=True)  
        def admin_endpoint_with_data(self, admin_data):
            # Admin user data is passed as additional parameter
            admin_name = admin_data.get('username', 'Admin')
    """
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            # Get current user from JWT
            try:
                current_user_email = get_jwt_identity()
            except Exception as e:
                logger.error(f"Error getting JWT identity: {str(e)}")
                return {"error": "Authentication required"}, 401
            
            # Check admin role
            is_admin, admin_data, error_response = check_admin_role(current_user_email)
            if not is_admin:
                return error_response
            
            # If admin user data is requested, pass it as additional parameter
            if include_user_data:
                # By keyword, so it can't collide with URL parameters such as recommendation_id
                return func(*args, admin_data=admin_data, **kwargs)
            else:
                return func(*args, **kwargs)
                
        return wrapper
    return decorator
