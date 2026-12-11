"""Short-lived DashScope tokens so the browser can stream speech straight to Beijing.

Relaying audio through the US server added seconds of delay, so the browser connects to DashScope
itself with a temporary token. Each token is one use of the 'shadowing' quota, and the browser
uses it for one utterance. The real API key never leaves the server.

The link from the VPS to Beijing is unreliable: a token request often stalls in the TLS handshake for
10-15 s, and most attempts with a short timeout fail. So one token, shared by every worker through
Redis, is renewed in the background long before it expires, and a user's request only reads it.
Only when there is none at all (the first start, or Beijing unreachable for twenty minutes) does a
request wait, and never longer than WAIT_S, well inside gunicorn's 30 s worker timeout.
"""
import json
import logging
import os
import random
import threading
import time

import requests

from core.redis_manager import RedisManager
from payments import entitlements
from shadowing.upstream import MODEL, URL as REALTIME_URL

logger = logging.getLogger(__name__)

TOKEN_URL = 'https://dashscope.aliyuncs.com/api/v1/tokens'
# The longest DashScope allows
TOKEN_TTL_S = 1800
# Renewal starts once this much is left, and retries every RETRY_S until it gets through
REFRESH_AHEAD_S = 1200
RETRY_S = 15
# A token handed out must stay valid this long: the browser opens its websocket right away
MIN_REMAINING_S = 60
# Each attempt may take long, as it runs in the background: a connection that gets through often
# takes 20 s or more, and DNS gives four addresses, tried in turn
REQUEST_TIMEOUT = (25, 25)
# A request finding no token waits this long for the renewal it started
WAIT_S = 12
REDIS_KEY = 'voice_token'
LOCK_KEY = 'voice_token:renewing'
# Longer than one attempt can take (four addresses at 25 s, then the read)
LOCK_S = 150
QUOTA_KIND = 'shadowing'


class TokenError(Exception):
    pass


def issue(email):
    """(credentials, quota). credentials is None when the quota is used up."""
    start_renewal()
    status = entitlements.ai_quota(email, QUOTA_KIND)
    if not status['canProceed']:
        return None, status
    token, expires_at = _fetch_token()
    entitlements.record_ai_usage(email, QUOTA_KIND)
    used = status['used'] + 1
    status = {**status, 'used': used, 'canProceed': used < status['limit']}
    return {'url': REALTIME_URL, 'model': MODEL, 'token': token, 'expiresAt': expires_at}, status


def _redis():
    return RedisManager.get_user_client()


def _stored():
    """(token, expires_at) from Redis, or None."""
    raw = _redis().get(REDIS_KEY)
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return data['token'], int(data['expires_at'])
    except (ValueError, KeyError, TypeError):
        return None


def _usable():
    stored = _stored()
    return stored if stored and stored[1] - time.time() > MIN_REMAINING_S else None


def _spawn(work):
    """Run work in the background (tests replace this to run it inline)."""
    threading.Thread(target=work, daemon=True, name='voice-token-renewal').start()


def _fetch_token():
    token = _usable()
    if token:
        return token
    _spawn(_renew_if_due)
    deadline = time.time() + WAIT_S
    while True:
        token = _usable()
        if token:
            return token
        if time.time() >= deadline:
            raise TokenError('no token yet: DashScope unreachable')
        time.sleep(0.25)


def _renew_if_due():
    """Renew the shared token when it is due and no other worker is renewing it. Returns how long to
    wait before checking again."""
    stored = _stored()
    remaining = stored[1] - time.time() if stored else 0
    if remaining > REFRESH_AHEAD_S:
        return remaining - REFRESH_AHEAD_S
    if not _redis().set(LOCK_KEY, os.getpid(), nx=True, ex=LOCK_S):
        return RETRY_S
    try:
        token, expires_at = _request_token()
    except TokenError as e:
        logger.warning(f"Voice token renewal failed, retrying in {RETRY_S} s: {e}")
        return RETRY_S
    finally:
        _redis().delete(LOCK_KEY)
    _redis().set(REDIS_KEY, json.dumps({'token': token, 'expires_at': expires_at}),
                 ex=max(1, int(expires_at - time.time())))
    logger.info(f"Voice token renewed, valid for {int(expires_at - time.time())} s")
    return max(1, expires_at - REFRESH_AHEAD_S - time.time())


def _renewal_loop():
    while True:
        try:
            wait = _renew_if_due()
        except Exception as e:
            logger.error(f"Voice token renewal crashed: {type(e).__name__}: {e}")
            wait = RETRY_S
        # Workers spread out, so they don't all try at the same moment
        time.sleep(wait + random.uniform(0, 3))


_renewal = {'started': False}
_renewal_lock = threading.Lock()


def start_renewal():
    """Keep the shared token renewed from this process (started when the app loads, and again by any
    voice request in case it wasn't)."""
    with _renewal_lock:
        if _renewal['started']:
            return
        _renewal['started'] = True
    threading.Thread(target=_renewal_loop, daemon=True, name='voice-token-renewal-loop').start()


def _request_token():
    api_key = os.environ.get('DASHSCOPE_API_KEY')
    if not api_key:
        raise TokenError('DASHSCOPE_API_KEY is not set')
    try:
        resp = requests.post(TOKEN_URL, params={'expire_in_seconds': TOKEN_TTL_S},
                             headers={'Authorization': f'Bearer {api_key}'}, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
        return data['token'], int(data.get('expires_at') or time.time() + TOKEN_TTL_S)
    except (requests.RequestException, ValueError, KeyError) as e:
        status = getattr(getattr(e, 'response', None), 'status_code', None)
        raise TokenError(f'token request failed: {type(e).__name__} {status or ""}'.strip()) from e
