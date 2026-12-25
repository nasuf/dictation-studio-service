"""Signed requests to Waffo's API, and the signatures of its webhooks. Used by payments/waffo_service.py and
insights/moderation.py. Docs: https://docs.waffo.ai/api-reference/authentication.md
"""
import base64
import hashlib
import json
import time

import requests
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

import config

API_URL = 'https://api.waffo.ai'
# A retried webhook keeps its first signature, and the last retry comes half an hour after the first
WEBHOOK_TOLERANCE_MS = 45 * 60 * 1000


class WaffoError(Exception):
    """status is the HTTP status, or None if there was no answer. retry_after is in seconds, if Waffo said."""
    def __init__(self, message, status=None, retry_after=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def configured() -> bool:
    return bool(config.WAFFO_MERCHANT_ID and config.WAFFO_PRIVATE_KEY)


def _pem(text: str, kind: str) -> bytes:
    """The key as PEM. The dashboard's copy may come without the BEGIN and END lines."""
    text = text.replace('\\n', '\n').strip()
    if not text.startswith('-----BEGIN'):
        text = f"-----BEGIN {kind} KEY-----\n{''.join(text.split())}\n-----END {kind} KEY-----"
    return text.encode()


def _signature(method, path, timestamp, body: str) -> str:
    digest = base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
    key = serialization.load_pem_private_key(_pem(config.WAFFO_PRIVATE_KEY, 'PRIVATE'), password=None)
    signed = key.sign(f"{method}\n{path}\n{timestamp}\n{digest}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return base64.b64encode(signed).decode()


def post(path: str, payload: dict, *, timeout: float = 10, idempotency_key: str | None = None) -> dict:
    """The `data` of the reply. Raises WaffoError for anything else."""
    if not configured():
        raise WaffoError('Waffo is not configured')
    body = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
    timestamp = str(int(time.time()))
    try:
        headers = {'Content-Type': 'application/json', 'X-Merchant-Id': config.WAFFO_MERCHANT_ID,
                   'X-Timestamp': timestamp, 'X-Signature': _signature('POST', path, timestamp, body)}
        if idempotency_key:
            headers['X-Idempotency-Key'] = idempotency_key
        response = requests.post(API_URL + path, data=body.encode(), headers=headers, timeout=timeout)
    except (requests.RequestException, ValueError, TypeError) as e:
        # Never the exception's text: for a bad key it could quote the key
        raise WaffoError(f"Request failed: {type(e).__name__}") from None
    try:
        reply = response.json()
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        reply = {}
    data = reply.get('data')
    if response.status_code >= 400 or reply.get('errors') or not isinstance(data, dict):
        errors = reply.get('errors')
        first = errors[0] if isinstance(errors, list) and errors and isinstance(errors[0], dict) else {}
        retry_after = response.headers.get('Retry-After', '')
        raise WaffoError(str(first.get('message') or 'Unexpected reply')[:200], response.status_code,
                         int(retry_after) if retry_after.isdigit() else None)
    return data


def verify_webhook(raw: bytes, header: str | None) -> bool:
    """Whether the body carries a valid, recent signature of the environment's webhook key."""
    parts = dict(p.strip().split('=', 1) for p in (header or '').split(',') if '=' in p)
    timestamp, signature = parts.get('t', ''), parts.get('v1', '')
    if not config.WAFFO_WEBHOOK_PUBLIC_KEY or not timestamp.isdigit() or not signature:
        return False
    if abs(time.time() * 1000 - int(timestamp)) > WEBHOOK_TOLERANCE_MS:
        return False
    try:
        serialization.load_pem_public_key(_pem(config.WAFFO_WEBHOOK_PUBLIC_KEY, 'PUBLIC')).verify(
            base64.b64decode(signature), timestamp.encode() + b'.' + raw, padding.PKCS1v15(), hashes.SHA256())
        return True
    except (InvalidSignature, ValueError):
        return False
