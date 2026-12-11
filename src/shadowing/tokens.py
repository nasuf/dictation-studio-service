"""Short-lived DashScope tokens so the browser can stream speech straight to Beijing.

Relaying audio through the US server added seconds of delay, so the browser connects to DashScope
itself with a temporary token. Each token is one use of the 'shadowing' quota, and the browser
uses it for one utterance. The real API key never leaves the server.
"""
import logging
import os
import threading
import time

import requests

from payments import entitlements
from shadowing.upstream import MODEL, URL as REALTIME_URL

logger = logging.getLogger(__name__)

TOKEN_URL = 'https://dashscope.aliyuncs.com/api/v1/tokens'
# A token only has to be valid when the browser opens its websocket; an open session outlives it.
# The link from the US server to Beijing is unreliable (connecting has taken 1-12 s, with packet
# loss), so a shared token is kept ready and renewed in the background REFRESH_AHEAD_S before it
# expires: a user's request only waits for DashScope when no token is ready at all.
TOKEN_TTL_S = 600
REFRESH_AHEAD_S = 240
MIN_REMAINING_S = 30
# After a failed background renewal, try again this soon
RETRY_S = 15
QUOTA_KIND = 'shadowing'
ATTEMPTS = 2


class TokenError(Exception):
    pass


def issue(email):
    """(credentials, quota). credentials is None when the quota is used up."""
    status = entitlements.ai_quota(email, QUOTA_KIND)
    if not status['canProceed']:
        return None, status
    token, expires_at = _fetch_token()
    entitlements.record_ai_usage(email, QUOTA_KIND)
    used = status['used'] + 1
    status = {**status, 'used': used, 'canProceed': used < status['limit']}
    return {'url': REALTIME_URL, 'model': MODEL, 'token': token, 'expiresAt': expires_at}, status


_cache = {'token': None, 'expires_at': 0}
_lock = threading.Lock()
_refresher = {'started': False}


def _fetch_token():
    with _lock:
        if not (_cache['token'] and _cache['expires_at'] - time.time() > MIN_REMAINING_S):
            token, expires_at = _request_token()
            _cache.update(token=token, expires_at=expires_at)
        _start_refresher()
        return _cache['token'], _cache['expires_at']


def _refresh_once():
    """Renew the shared token if it is close to expiring; returns how long to wait before checking again."""
    wait = _cache['expires_at'] - REFRESH_AHEAD_S - time.time()
    if wait > 0:
        return wait
    try:
        token, expires_at = _request_token()
    except TokenError as e:
        logger.warning(f"Voice token renewal failed, retrying in {RETRY_S} s: {e}")
        return RETRY_S
    with _lock:
        _cache.update(token=token, expires_at=expires_at)
    return max(1, expires_at - REFRESH_AHEAD_S - time.time())


def _refresh_loop():
    while True:
        try:
            time.sleep(_refresh_once())
        except Exception as e:
            logger.error(f"Voice token renewal crashed: {type(e).__name__}: {e}")
            time.sleep(RETRY_S)


def _start_refresher():
    """From the first voice-input request on, each worker keeps its token renewed (started lazily, after
    gunicorn forks). Called with _lock held."""
    if _refresher['started']:
        return
    _refresher['started'] = True
    threading.Thread(target=_refresh_loop, daemon=True, name='voice-token-refresh').start()


def _request_token():
    api_key = os.environ.get('DASHSCOPE_API_KEY')
    if not api_key:
        raise TokenError('DASHSCOPE_API_KEY is not set')
    for attempt in range(ATTEMPTS):
        try:
            resp = requests.post(TOKEN_URL, params={'expire_in_seconds': TOKEN_TTL_S},
                                 headers={'Authorization': f'Bearer {api_key}'}, timeout=(5, 6))
            resp.raise_for_status()
            data = resp.json()
            return data['token'], int(data.get('expires_at') or time.time() + TOKEN_TTL_S)
        except (requests.RequestException, ValueError, KeyError) as e:
            # A rejected key won't work on retry
            status = getattr(getattr(e, 'response', None), 'status_code', None)
            if status in (401, 403) or attempt == ATTEMPTS - 1:
                raise TokenError(f'token request failed: {type(e).__name__} {status or ""}'.strip()) from e
