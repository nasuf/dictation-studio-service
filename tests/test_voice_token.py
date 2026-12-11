"""POST /ai/voice-token: quota check, one use per token, DashScope failures."""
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
    monkeypatch.setattr(tokens, '_cache', {'token': None, 'expires_at': 0})
    # No background renewal thread in tests (test_renewal_* drive it directly)
    monkeypatch.setattr(tokens, '_refresher', {'started': True})
    flask_app = Flask(__name__)
    flask_app.config['JWT_SECRET_KEY'] = 'test-secret-key-with-enough-length!!'
    JWTManager(flask_app)
    Api(flask_app).add_namespace(ai_ns, path='/ai')
    redis.hset(f'user:{EMAIL}', mapping={'email': EMAIL, 'role': 'User'})
    with flask_app.app_context():
        headers = {'Authorization': 'Bearer ' + create_access_token(identity=EMAIL)}
    return flask_app.test_client(), headers


def _response(token='st-abc', ttl=120):
    resp = mock.Mock(status_code=200)
    resp.raise_for_status.return_value = None
    resp.json.return_value = {'token': token, 'expires_at': int(time.time()) + ttl}
    return resp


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
    # The token is shared until it is close to expiring
    assert post.call_count == 1
    assert post.call_args.kwargs['headers'] == {'Authorization': 'Bearer sk-test'}


def test_full_access_gets_the_monthly_limit(env):
    client, headers = env
    set_plan({'name': 'Premium', 'expireTime': int(time.time() * 1000) + 365 * 86400000}, EMAIL)
    with mock.patch.object(tokens.requests, 'post', return_value=_response()):
        quota = client.post('/ai/voice-token', headers=headers).get_json()['quota']
    assert quota['period'] == 'month' and quota['limit'] == entitlements.AI_LIMITS['shadowing'][1]


def test_dashscope_failure_is_retried_and_not_counted(env):
    client, headers = env
    with mock.patch.object(tokens.requests, 'post', side_effect=[requests.Timeout(), _response()]):
        assert client.post('/ai/voice-token', headers=headers).status_code == 200
    tokens._cache.update(token=None, expires_at=0)
    with mock.patch.object(tokens.requests, 'post', side_effect=requests.Timeout()) as post:
        assert client.post('/ai/voice-token', headers=headers).status_code == 503
    assert post.call_count == tokens.ATTEMPTS
    assert entitlements.ai_quota(EMAIL, 'shadowing')['used'] == 1



def test_token_close_to_expiry_is_replaced(env):
    client, headers = env
    with mock.patch.object(tokens.requests, 'post', side_effect=[_response('st-1', ttl=20), _response('st-2')]):
        first = client.post('/ai/voice-token', headers=headers).get_json()['token']
        second = client.post('/ai/voice-token', headers=headers).get_json()['token']
    assert (first, second) == ('st-1', 'st-2')


def test_quota_reads_without_using_any(env):
    client, headers = env
    limit = entitlements.AI_LIMITS['shadowing'][0]
    assert client.get('/ai/voice-quota', headers=headers).get_json() == {
        'used': 0, 'limit': limit, 'canProceed': True, 'period': 'day'}
    with mock.patch.object(tokens.requests, 'post', return_value=_response()):
        client.post('/ai/voice-token', headers=headers)
    assert client.get('/ai/voice-quota', headers=headers).get_json()['used'] == 1
    assert client.get('/ai/voice-quota', headers=headers).get_json()['used'] == 1


def test_renewal_replaces_the_token_before_it_expires(env):
    tokens._cache.update(token='st-old', expires_at=int(time.time()) + tokens.REFRESH_AHEAD_S + 100)
    with mock.patch.object(tokens.requests, 'post') as post:
        wait = tokens._refresh_once()
    assert post.call_count == 0 and 95 <= wait <= 100
    tokens._cache.update(expires_at=int(time.time()) + tokens.REFRESH_AHEAD_S - 10)
    with mock.patch.object(tokens.requests, 'post', return_value=_response('st-new', ttl=tokens.TOKEN_TTL_S)):
        wait = tokens._refresh_once()
    assert tokens._cache['token'] == 'st-new'
    assert tokens.TOKEN_TTL_S - tokens.REFRESH_AHEAD_S - 5 <= wait <= tokens.TOKEN_TTL_S - tokens.REFRESH_AHEAD_S


def test_a_failed_renewal_keeps_the_old_token_and_retries_soon(env):
    client, headers = env
    tokens._cache.update(token='st-old', expires_at=int(time.time()) + 120)
    with mock.patch.object(tokens.requests, 'post', side_effect=requests.ConnectionError()):
        assert tokens._refresh_once() == tokens.RETRY_S
        # The old token is still handed out meanwhile, without waiting on DashScope
        assert client.post('/ai/voice-token', headers=headers).get_json()['token'] == 'st-old'
