"""POST /ai/voice-token: quota check, one use per token, the shared token renewed in the background,
DashScope failures."""
import json
import time
from unittest import mock

import pytest
import requests
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from flask_restx import Api

from conftest import set_plan
from insights.routes import ai_ns
from payments import entitlements
from shadowing import tokens

EMAIL = 'a@x'


@pytest.fixture
def env(redis, monkeypatch):
    monkeypatch.setenv('DASHSCOPE_API_KEY', 'sk-test')
    # No renewal thread in tests: renewals run inline, and test_renewal_* drive them directly
    monkeypatch.setattr(tokens, '_renewal', {'started': True})
    monkeypatch.setattr(tokens, '_spawn', lambda work: work())
    monkeypatch.setattr(tokens, 'WAIT_S', 0.3)
    flask_app = Flask(__name__)
    flask_app.config['JWT_SECRET_KEY'] = 'test-secret-key-with-enough-length!!'
    JWTManager(flask_app)
    Api(flask_app).add_namespace(ai_ns, path='/ai')
    redis.hset(f'user:{EMAIL}', mapping={'email': EMAIL, 'role': 'User'})
    with flask_app.app_context():
        headers = {'Authorization': 'Bearer ' + create_access_token(identity=EMAIL)}
    return flask_app.test_client(), headers


def _response(token='st-abc', ttl=tokens.TOKEN_TTL_S):
    resp = mock.Mock(status_code=200)
    resp.raise_for_status.return_value = None
    resp.json.return_value = {'token': token, 'expires_at': int(time.time()) + ttl}
    return resp


def _store(redis, token, ttl):
    redis.set(tokens.REDIS_KEY, json.dumps({'token': token, 'expires_at': int(time.time()) + ttl}))


def test_token_counts_one_use_until_the_trial_is_used_up(env):
    client, headers = env
    limit = entitlements.AI_LIMITS['shadowing'][0]
    with mock.patch.object(tokens.requests, 'post', return_value=_response()) as post:
        for i in range(limit):
            resp = client.post('/ai/voice-token', headers=headers)
            assert resp.status_code == 200
            assert resp.headers['Cache-Control'] == 'no-store'
            body = resp.get_json()
            assert body['token'] == 'st-abc' and body['url'].startswith('wss://dashscope.aliyuncs.com/')
            assert body['quota']['used'] == i + 1
        resp = client.post('/ai/voice-token', headers=headers)
    assert resp.status_code == 403 and resp.get_json()['quota']['canProceed'] is False
    # One token is shared until it is due for renewal
    assert post.call_count == 1
    assert post.call_args.kwargs['headers'] == {'Authorization': 'Bearer sk-test'}
    assert post.call_args.kwargs['params'] == {'expire_in_seconds': tokens.TOKEN_TTL_S}


def test_full_access_gets_the_monthly_limit(env):
    client, headers = env
    set_plan({'name': 'Premium', 'expireTime': int(time.time() * 1000) + 365 * 86400000}, EMAIL)
    with mock.patch.object(tokens.requests, 'post', return_value=_response()):
        quota = client.post('/ai/voice-token', headers=headers).get_json()['quota']
    assert quota['period'] == 'month' and quota['limit'] == entitlements.AI_LIMITS['shadowing'][1]


def test_a_stored_token_is_handed_out_without_asking_dashscope(env, redis):
    client, headers = env
    _store(redis, 'st-shared', 900)
    with mock.patch.object(tokens.requests, 'post') as post:
        assert client.post('/ai/voice-token', headers=headers).get_json()['token'] == 'st-shared'
    assert post.call_count == 0


def test_no_token_and_dashscope_down_fails_fast_and_is_not_counted(env):
    client, headers = env
    with mock.patch.object(tokens.requests, 'post', side_effect=requests.Timeout()):
        started = time.time()
        assert client.post('/ai/voice-token', headers=headers).status_code == 503
    assert time.time() - started < 5
    assert entitlements.ai_quota(EMAIL, 'shadowing')['used'] == 0


def test_a_token_about_to_expire_is_not_handed_out(env, redis):
    client, headers = env
    _store(redis, 'st-old', tokens.MIN_REMAINING_S - 5)
    with mock.patch.object(tokens.requests, 'post', return_value=_response('st-new')):
        assert client.post('/ai/voice-token', headers=headers).get_json()['token'] == 'st-new'


def test_renewal_waits_until_the_token_is_due(env, redis):
    _store(redis, 'st-old', tokens.REFRESH_AHEAD_S + 100)
    with mock.patch.object(tokens.requests, 'post') as post:
        wait = tokens._renew_if_due()
    assert post.call_count == 0 and 95 <= wait <= 100

    _store(redis, 'st-old', tokens.REFRESH_AHEAD_S - 10)
    with mock.patch.object(tokens.requests, 'post', return_value=_response('st-new')):
        wait = tokens._renew_if_due()
    assert tokens._stored()[0] == 'st-new'
    assert tokens.TOKEN_TTL_S - tokens.REFRESH_AHEAD_S - 5 <= wait <= tokens.TOKEN_TTL_S - tokens.REFRESH_AHEAD_S
    assert redis.get(tokens.LOCK_KEY) is None


def test_a_failed_renewal_keeps_the_old_token_and_retries_soon(env, redis):
    client, headers = env
    _store(redis, 'st-old', 600)
    with mock.patch.object(tokens.requests, 'post', side_effect=requests.ConnectionError()):
        assert tokens._renew_if_due() == tokens.RETRY_S
        assert client.post('/ai/voice-token', headers=headers).get_json()['token'] == 'st-old'
    assert redis.get(tokens.LOCK_KEY) is None


def test_only_one_worker_renews_at_a_time(env, redis):
    redis.set(tokens.LOCK_KEY, 'other', ex=60)
    with mock.patch.object(tokens.requests, 'post') as post:
        assert tokens._renew_if_due() == tokens.RETRY_S
    assert post.call_count == 0


def test_quota_reads_without_using_any(env):
    client, headers = env
    limit = entitlements.AI_LIMITS['shadowing'][0]
    assert client.get('/ai/voice-quota', headers=headers).get_json() == {
        'used': 0, 'limit': limit, 'canProceed': True, 'period': 'total', 'resetsAt': None}
    with mock.patch.object(tokens.requests, 'post', return_value=_response()):
        client.post('/ai/voice-token', headers=headers)
    assert client.get('/ai/voice-quota', headers=headers).get_json()['used'] == 1
    assert client.get('/ai/voice-quota', headers=headers).get_json()['used'] == 1
