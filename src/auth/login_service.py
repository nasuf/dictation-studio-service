"""Login: resolve the verified email, then create or update the user record."""
import json
import logging
from datetime import datetime, timezone

from auth import avatars, repository
from auth.errors import AuthError
from auth.supabase import get_supabase_user_email
from payments import plans, referrals
from users import explanation_language
from visits import sources
from config import (SUPABASE_AUTH_REQUIRED, USER_DICTATION_CONFIG_DEFAULT, USER_LANGUAGE_DEFAULT,
                    USER_PLAN_DEFAULT, USER_ROLE_DEFAULT)

logger = logging.getLogger(__name__)


def _now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def parse_user_data(user_data):
    """The user hash without the password, with JSON fields (config, ...) decoded and the explanation
    language filled in. Its 'plan' field is stale (plans moved to Postgres); callers overlay the real one."""
    user_info = {}
    for k, v in user_data.items():
        if k != 'password':
            try:
                user_info[k] = json.loads(v)
            except json.JSONDecodeError:
                user_info[k] = v
    user_info[explanation_language.FIELD] = explanation_language.of_user(user_data)
    return user_info


def _signup_language(value):
    """The interface language of a new account: the one chosen before signing up, else the default.
    The interface comes in the languages explanations do."""
    return value if explanation_language.is_valid(value) else USER_LANGUAGE_DEFAULT


def _signup_explanation_language(value):
    """What a new account stores: the explanation language picked at sign-up, else the default."""
    return {explanation_language.FIELD: value if explanation_language.is_valid(value) else explanation_language.DEFAULT}


def _signup_source(value):
    """Where a new account came from, if the browser said."""
    return {sources.FIELD: sources.clean(value)} if value else {}


def resolve_login_email(data):
    """Return the email to log in as.

    The email must come from a verified Supabase access token, never from the request body alone,
    otherwise anyone could get a JWT for any account.
    """
    supabase_token = data.get('supabase_access_token')
    claimed_email = data.get('email')
    if supabase_token:
        email = get_supabase_user_email(supabase_token)
        if not email:
            raise AuthError("Invalid or expired login session", 401)
        if claimed_email and claimed_email.lower() != email:
            logger.warning("Login email does not match the Supabase session; using the verified email")
        return email
    if SUPABASE_AUTH_REQUIRED:
        raise AuthError("Login session is required", 401)
    logger.warning("Legacy login without Supabase token")
    return claimed_email


def save_userinfo(email, data):
    """/auth/userinfo: update name and avatar of an existing user, or create one with defaults.
    Returns the user info to send back."""
    if repository.user_exists(email):
        repository.save_user(email, {
            'email': email,
            'avatar': avatars.hosted(data['avatar']),
            'username': data['username'],
            'updated_at': _now_ms()
        })
        return _with_invite(_with_plan(parse_user_data(repository.get_user(email)), email),
                            email, data.get('invite_code'), is_new=False)

    now = _now_ms()
    user_info = {
        'email': email,
        'avatar': avatars.hosted(data['avatar']),
        'username': data['username'],
        'plan': json.loads(USER_PLAN_DEFAULT),
        'role': USER_ROLE_DEFAULT,
        'dictation_config': json.loads(USER_DICTATION_CONFIG_DEFAULT),
        'language': _signup_language(data.get('language')),
        **_signup_explanation_language(data.get(explanation_language.FIELD)),
        **_signup_source(data.get('source')),
        'updated_at': now,
        'created_at': now
    }
    # Redis stores the JSON fields as strings
    redis_data = user_info.copy()
    redis_data['plan'] = USER_PLAN_DEFAULT
    redis_data['dictation_config'] = USER_DICTATION_CONFIG_DEFAULT
    repository.save_user(email, redis_data)
    user_info[explanation_language.FIELD] = explanation_language.of_user(redis_data)
    return _with_invite(plans.with_plan(user_info, plans.ensure_plan(email)), email, data.get('invite_code'),
                        is_new=True)


def login(email, username, avatar, picked_explanation_language=None, invite_code=None, picked_language=None,
          source=None):
    """/auth/login: create the user with defaults, or update name and avatar keeping every other field.
    Returns the stored user info."""
    if not all([email, username, avatar]):
        raise AuthError("Username, email and avatar are required", 400)

    existing_user = repository.get_user(email)
    user_data = {"email": email, "username": username, "avatar": avatars.hosted(avatar)}

    if not existing_user:
        user_data["plan"] = USER_PLAN_DEFAULT
        user_data["role"] = USER_ROLE_DEFAULT
        user_data["dictation_config"] = USER_DICTATION_CONFIG_DEFAULT
        user_data["language"] = _signup_language(picked_language)
        user_data.update(_signup_explanation_language(picked_explanation_language))
        user_data.update(_signup_source(source))
        user_data["created_at"] = _now_ms()
        logger.info(f"Creating new user: {email}")
    else:
        for key, value in existing_user.items():
            if key not in user_data and key != 'password':
                user_data[key] = value
        user_data["updated_at"] = _now_ms()
        logger.info(f"Updating existing user: {email}")

    repository.save_user(email, user_data)
    return _with_invite(_with_plan(parse_user_data(repository.get_user(email)), email), email, invite_code,
                        is_new=not existing_user)


def _with_invite(user_info, email, invite_code, is_new):
    """Apply the invite code sent with the login (from sign-up or an invite link); the outcome goes back
    as user_info['invite'] so the page can say whether it applied. A bad code never blocks the login."""
    result = referrals.bind_at_login(email, invite_code, is_new)
    if result is not None:
        user_info['invite'] = result
    return user_info


def _with_plan(user_info, email):
    """The plan lives in Postgres; users created before it get the default plan here."""
    return plans.with_plan(user_info, plans.ensure_plan(email))


def get_user_info(email):
    return plans.attach_plan(parse_user_data(repository.get_user(email)), email)


def email_exists(email):
    if not email:
        raise AuthError("Email is required", 400)
    exists = repository.user_exists(email)
    logger.info(f"Email check: {email} {'already exists' if exists else 'is available'}")
    return exists
