"""Verify a Supabase access token by asking Supabase who it belongs to."""
import logging

import requests

from config import SUPABASE_ANON_KEY, SUPABASE_URL

logger = logging.getLogger(__name__)

SUPABASE_VERIFY_TIMEOUT_SECONDS = 10


def get_supabase_user_email(access_token):
    """Return the verified email for a Supabase access token, or None if the token is invalid."""
    if not access_token:
        return None
    try:
        resp = requests.get(
            f"{SUPABASE_URL}/auth/v1/user",
            headers={'apikey': SUPABASE_ANON_KEY, 'Authorization': f'Bearer {access_token}'},
            timeout=SUPABASE_VERIFY_TIMEOUT_SECONDS,
        )
    except requests.RequestException as e:
        logger.error(f"Supabase token verification request failed: {e}")
        return None
    if resp.status_code != 200:
        logger.warning(f"Supabase rejected access token: HTTP {resp.status_code}")
        return None
    email = (resp.json() or {}).get('email')
    return email.lower() if email else None
