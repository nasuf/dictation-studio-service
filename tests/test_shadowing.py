"""Shadowing websocket: auth, quota and relaying, with DashScope replaced by a fake upstream."""
import asyncio
import json
import time
from functools import partial

import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token

from conftest import set_plan
from payments import entitlements
from shadowing import server
from shadowing.upstream import UpstreamError

EMAIL = 'a@x'
PAID = {'name': 'Premium', 'expireTime': int(time.time() * 1000) + 365 * 86400000}


class FakeUpstream:
    """Echoes a partial per audio frame and a final transcript on commit."""

    def __init__(self, language):
        self.language = language
        self.frames = []
        self.queue = asyncio.Queue()
        self.closed = False

    async def append(self, pcm):
        self.frames.append(pcm)
        await self.queue.put(('partial', f'word{len(self.frames)}'))

    async def commit(self):
        await self.queue.put(('final', ' '.join(f'word{i + 1}' for i in range(len(self.frames)))))
        self.frames = []

    async def events(self):
        while True:
            item = await self.queue.get()
            if item is None:
                return
            yield item

    async def close(self):
        self.closed = True


@pytest.fixture
def token(redis):
    redis.hset(f'user:{EMAIL}', mapping={'email': EMAIL, 'role': 'User'})
    flask_app = Flask(__name__)
    flask_app.config['JWT_SECRET_KEY'] = 'test-secret-key-with-enough-length!!'
    JWTManager(flask_app)
    with flask_app.app_context():
        return create_access_token(identity=EMAIL)


def run(scenario, open_upstream=None):
    """Serve the handler on a free port and run `scenario(url, upstreams)` against it."""
    from websockets.asyncio.server import serve

    upstreams = []

    async def fake_open(language):
        upstream = FakeUpstream(language)
        upstreams.append(upstream)
        return upstream

    async def main():
        handler = partial(server.handler, open_upstream=open_upstream or fake_open)
        async with serve(handler, '127.0.0.1', 0) as srv:
            port = srv.sockets[0].getsockname()[1]
            return await asyncio.wait_for(scenario(f'ws://127.0.0.1:{port}', upstreams), 10)

    server._active.clear()
    return asyncio.run(main())


async def _recv(ws):
    return json.loads(await ws.recv())


async def _open(url, token, language='en'):
    from websockets.asyncio.client import connect

    ws = await connect(url)
    await ws.send(json.dumps({'type': 'auth', 'token': token, 'language': language}))
    return ws


def test_utterance_streams_partials_and_counts_one_use(token):
    async def scenario(url, upstreams):
        ws = await _open(url, token, 'ja')
        ready = await _recv(ws)
        await ws.send(json.dumps({'type': 'start'}))
        started = await _recv(ws)
        await ws.send(b'\x00\x01' * 800)
        await ws.send(b'\x00\x01' * 800)
        partials = [await _recv(ws), await _recv(ws)]
        await ws.send(json.dumps({'type': 'commit'}))
        final = await _recv(ws)
        await ws.close()
        return ready, started, partials, final, upstreams[0].language

    ready, started, partials, final, language = run(scenario)
    assert ready['type'] == 'ready' and ready['quota']['used'] == 0 and ready['quota']['period'] == 'total'
    assert started == {'type': 'started'} and language == 'ja'
    assert [p['text'] for p in partials] == ['word1', 'word2']
    assert final['type'] == 'final' and final['text'] == 'word1 word2' and final['quota']['used'] == 1
    assert entitlements.ai_quota(EMAIL, 'shadowing')['used'] == 1


def test_audio_outside_an_utterance_is_ignored_and_empty_commit_is_free(token):
    async def scenario(url, upstreams):
        ws = await _open(url, token)
        await _recv(ws)
        await ws.send(b'\x00\x01' * 100)
        await ws.send(json.dumps({'type': 'start'}))
        await _recv(ws)
        await ws.send(json.dumps({'type': 'commit'}))
        final = await _recv(ws)
        await ws.close()
        return final, upstreams[0].frames

    final, frames = run(scenario)
    assert final['text'] == '' and frames == []
    assert entitlements.ai_quota(EMAIL, 'shadowing')['used'] == 0


def test_trial_quota_blocks_new_utterances(token):
    for _ in range(entitlements.AI_LIMITS['shadowing'][0]):
        entitlements.record_ai_usage(EMAIL, 'shadowing')

    async def scenario(url, upstreams):
        ws = await _open(url, token)
        ready = await _recv(ws)
        await ws.send(json.dumps({'type': 'start'}))
        refused = await _recv(ws)
        await ws.close()
        return ready, refused

    ready, refused = run(scenario)
    assert ready['quota']['canProceed'] is False
    assert refused['type'] == 'error' and refused['code'] == 'quota'


def test_paid_members_get_the_monthly_quota(token):
    set_plan(PAID, EMAIL)

    async def scenario(url, upstreams):
        ws = await _open(url, token)
        ready = await _recv(ws)
        await ws.close()
        return ready

    quota = run(scenario)['quota']
    assert (quota['used'], quota['limit'], quota['period']) == (0, 1500, 'month') and quota['resetsAt'] > time.time() * 1000


def test_bad_tokens_and_revoked_tokens_are_rejected(token, redis):
    import jwt as pyjwt
    from core.auth_helpers import add_token_to_blacklist

    async def scenario(url, upstreams):
        ws = await _open(url, 'not-a-token')
        bad = await _recv(ws)
        await ws.wait_closed()
        add_token_to_blacklist(pyjwt.decode(token, options={'verify_signature': False})['jti'])
        ws = await _open(url, token)
        revoked = await _recv(ws)
        await ws.wait_closed()
        return bad, revoked, ws.close_code, upstreams

    bad, revoked, close_code, upstreams = run(scenario)
    assert bad['code'] == 'auth' and revoked['code'] == 'auth' and close_code == 4001
    assert upstreams == []


def test_new_session_replaces_the_old_one(token):
    from websockets.exceptions import ConnectionClosed

    async def scenario(url, upstreams):
        first = await _open(url, token)
        await _recv(first)
        second = await _open(url, token)
        ready = await _recv(second)
        try:
            await first.recv()
        except ConnectionClosed:
            pass
        code = first.close_code
        await second.close()
        await asyncio.sleep(0.1)
        return ready, code, upstreams

    ready, code, upstreams = run(scenario)
    assert ready['type'] == 'ready' and code == 4002
    assert all(u.closed for u in upstreams)
    assert server._active == {}


def test_upstream_failure_is_reported(token):
    async def failing_open(language):
        raise UpstreamError('connect failed')

    async def scenario(url, upstreams):
        ws = await _open(url, token)
        return await _recv(ws)

    assert run(scenario, open_upstream=failing_open)['code'] == 'upstream'
    assert server._active == {}


def test_session_closes_upstream_when_client_leaves(token):
    async def scenario(url, upstreams):
        ws = await _open(url, token)
        await _recv(ws)
        await ws.close()
        await asyncio.sleep(0.1)
        return upstreams[0].closed

    assert run(scenario) is True


def test_upstream_connect_retries_slow_handshakes(monkeypatch):
    from shadowing import upstream as up

    calls = []

    async def connect(url, **kwargs):
        calls.append(kwargs['open_timeout'])
        if len(calls) < 3:
            raise TimeoutError()
        return 'ws'

    assert asyncio.run(up._connect(connect, 'k')) == 'ws'
    assert calls == [up.CONNECT_TIMEOUT_S] * 3

    calls.clear()

    async def never(url, **kwargs):
        calls.append(1)
        raise TimeoutError()

    with pytest.raises(UpstreamError):
        asyncio.run(up._connect(never, 'k'))
    assert len(calls) == up.CONNECT_ATTEMPTS
