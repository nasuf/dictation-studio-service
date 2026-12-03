"""Shadowing: a websocket that relays the user's microphone to DashScope and streams the transcript back.

Runs as its own asyncio process next to gunicorn (port 4002, nginx /ds/shadowing).

Protocol (JSON text frames unless noted):
  client → {"type": "auth", "token": <access token>, "language": "en"}   first message
  server → {"type": "ready", "quota": {...}}
  client → {"type": "start"}                 begin an utterance (checks and reserves quota)
  server → {"type": "started"}
  client → binary frames: 16 kHz mono PCM16 little-endian
  client → {"type": "commit"}                the utterance is over
  server → {"type": "partial", "text"} ... {"type": "final", "text", "quota"}
  server → {"type": "error", "code": "auth"|"quota"|"upstream"|"bad_request", "message"}

The token goes in the first message rather than the URL so it never lands in access logs.
A user has one session: a new connection closes the previous one (code 4002).
One utterance counts as one use of the 'shadowing' quota once its final transcript arrives.
"""
import asyncio
import json
import logging
import os

import jwt

from config import JWT_SECRET_KEY
from shadowing.upstream import Upstream, UpstreamError

logger = logging.getLogger('shadowing')

PORT = int(os.environ.get('SHADOWING_PORT', '4002'))
ORIGINS = ['https://www.dictationstudio.com', 'https://dictationstudio.com', 'http://localhost:5173']
AUTH_TIMEOUT_S = 10
IDLE_TIMEOUT_S = 90            # close the session after this long without an utterance
MAX_UTTERANCE_S = 30           # commit automatically after this much audio
MAX_FRAME_BYTES = 64 * 1024
BYTES_PER_SECOND = 16000 * 2
QUOTA_KIND = 'shadowing'

_active = {}                   # email -> its open websocket: one session per user


class ClientError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def authenticate(token):
    """The email of a valid, unrevoked access token."""
    from core.auth_helpers import redis_blacklist_client

    try:
        claims = jwt.decode(token, JWT_SECRET_KEY, algorithms=['HS256'])
    except jwt.PyJWTError:
        raise ClientError('auth', 'Invalid or expired token')
    if claims.get('type') != 'access' or not claims.get('sub'):
        raise ClientError('auth', 'Invalid token')
    if redis_blacklist_client.exists(claims.get('jti', '')):
        raise ClientError('auth', 'Token revoked')
    return claims['sub']


def quota(email):
    from payments import entitlements
    return entitlements.ai_quota(email, QUOTA_KIND)


def record_use(email):
    from payments import entitlements
    entitlements.record_ai_usage(email, QUOTA_KIND)


async def _send(ws, kind, **fields):
    await ws.send(json.dumps({'type': kind, **fields}, ensure_ascii=False))


async def _first_message(ws):
    try:
        raw = await asyncio.wait_for(ws.recv(), AUTH_TIMEOUT_S)
    except TimeoutError:
        raise ClientError('auth', 'No auth message')
    try:
        message = json.loads(raw)
    except (TypeError, ValueError):
        raise ClientError('bad_request', 'Expected a JSON auth message')
    if not isinstance(message, dict) or message.get('type') != 'auth' or not isinstance(message.get('token'), str):
        raise ClientError('bad_request', 'Expected a JSON auth message')
    return message


class Session:
    def __init__(self, ws, email, upstream):
        self.ws = ws
        self.email = email
        self.upstream = upstream
        self.in_utterance = False
        self.audio_bytes = 0

    async def relay_transcripts(self):
        async for kind, text in self.upstream.events():
            if kind == 'partial' and self.in_utterance:
                await _send(self.ws, 'partial', text=text)
            elif kind == 'final':
                self.in_utterance = False
                await asyncio.to_thread(record_use, self.email)
                await _send(self.ws, 'final', text=text, quota=await asyncio.to_thread(quota, self.email))
            elif kind == 'error':
                await _send(self.ws, 'error', code='upstream', message=text)
        # DashScope closed the session (e.g. its own time limit): end ours too
        await self.ws.close(1011, 'speech recognition session ended')

    async def handle(self, raw):
        if isinstance(raw, bytes):
            if not self.in_utterance:
                return
            if len(raw) > MAX_FRAME_BYTES or len(raw) % 2:
                raise ClientError('bad_request', 'Bad audio frame')
            self.audio_bytes += len(raw)
            await self.upstream.append(raw)
            if self.audio_bytes >= MAX_UTTERANCE_S * BYTES_PER_SECOND:
                await self.commit()
            return
        try:
            kind = json.loads(raw).get('type')
        except (TypeError, ValueError, AttributeError):
            raise ClientError('bad_request', 'Bad message')
        if kind == 'start':
            if self.in_utterance:
                return
            status = await asyncio.to_thread(quota, self.email)
            if not status['canProceed']:
                await _send(self.ws, 'error', code='quota', message='Shadowing quota used up', quota=status)
                return
            self.in_utterance, self.audio_bytes = True, 0
            await _send(self.ws, 'started')
        elif kind == 'commit':
            await self.commit()
        elif kind == 'ping':
            await _send(self.ws, 'pong')

    async def commit(self):
        if not self.in_utterance:
            return
        if self.audio_bytes == 0:
            self.in_utterance = False
            await _send(self.ws, 'final', text='', quota=await asyncio.to_thread(quota, self.email))
            return
        self.audio_bytes = 0
        await self.upstream.commit()


async def handler(ws, open_upstream=Upstream.open):
    email = None
    try:
        message = await _first_message(ws)
        email = await asyncio.to_thread(authenticate, message['token'])
        # A newer connection (a reload, another tab) takes over: the old one may still be
        # setting up and would otherwise hold the slot until it times out
        previous = _active.get(email)
        _active[email] = ws
        if previous is not None:
            await previous.close(4002, 'replaced')
        status = await asyncio.to_thread(quota, email)
        try:
            upstream = await open_upstream(str(message.get('language') or 'en'))
        except UpstreamError as e:
            logger.error(f"Upstream setup failed: {e}")
            raise ClientError('upstream', 'Speech recognition is unavailable')
        session = Session(ws, email, upstream)
        relay = asyncio.create_task(session.relay_transcripts())
        try:
            await _send(ws, 'ready', quota=status)
            while True:
                try:
                    raw = await asyncio.wait_for(ws.recv(), IDLE_TIMEOUT_S)
                except TimeoutError:
                    if session.in_utterance:
                        await session.commit()
                        continue
                    await ws.close(1000, 'idle')
                    return
                await session.handle(raw)
        finally:
            relay.cancel()
            await upstream.close()
    except ClientError as e:
        try:
            await _send(ws, 'error', code=e.code, message=e.message)
            await ws.close(4000 if e.code != 'auth' else 4001, e.code)
        except Exception:
            pass
    except Exception as e:
        from websockets.exceptions import ConnectionClosed
        if not isinstance(e, ConnectionClosed):
            logger.error(f"Shadowing session failed: {type(e).__name__}: {e}")
    finally:
        if email and _active.get(email) is ws:
            del _active[email]


def _health(connection, request):
    if request.path == '/health':
        return connection.respond(200, 'ok\n')
    return None


async def main():
    from websockets.asyncio.server import serve

    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s %(message)s')
    async with serve(handler, '0.0.0.0', PORT, origins=ORIGINS, max_size=MAX_FRAME_BYTES,
                     process_request=_health) as server:
        logger.info(f"Shadowing websocket listening on {PORT}")
        await server.serve_forever()


if __name__ == '__main__':
    asyncio.run(main())
