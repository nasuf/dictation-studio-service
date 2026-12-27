"""Characterization tests for /auth (login and token checks are in test_auth_login.py) and /service/admin."""
import json
import time

import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token, create_refresh_token
from flask_restx import Api

import admin.stats  # noqa: F401  registers routes on the service ns
from auth import login_service, routes as auth
from conftest import get_plan, plan_history, set_plan
from content.namespace import ns

ADMIN = 'admin@example.test'
USER = 'user@example.test'
TOKEN = 'valid-supabase-token'


@pytest.fixture
def env(redis, monkeypatch):
    monkeypatch.setattr(login_service, 'get_supabase_user_email', lambda token: USER if token == TOKEN else None)
    flask_app = Flask(__name__)
    flask_app.config['JWT_SECRET_KEY'] = 'test-secret-key-with-enough-length!!'
    JWTManager(flask_app)
    api = Api(flask_app)
    api.add_namespace(auth.auth_ns, path='/auth')
    api.add_namespace(ns, path='/service')
    redis.hset(f'user:{ADMIN}', mapping={'email': ADMIN, 'role': 'Admin', 'password': 'secret'})
    with flask_app.app_context():
        admin = {'Authorization': 'Bearer ' + create_access_token(identity=ADMIN)}
        refresh = {'Authorization': 'Bearer ' + create_refresh_token(identity=ADMIN)}
    return flask_app.test_client(), admin, refresh


def _login_body(**extra):
    return {'username': 'u', 'avatar': 'a', 'supabase_access_token': TOKEN, **extra}


# Login

def test_userinfo_creates_then_updates_user(env, redis):
    client, _, _ = env
    resp = client.post('/auth/userinfo', json=_login_body())
    user = resp.json['user']
    assert resp.status_code == 200 and resp.json['message'] == 'User information processed successfully'
    assert user['role'] == 'User' and isinstance(user['plan'], dict) and isinstance(user['dictation_config'], dict)
    assert user['created_at'] == user['updated_at'] and resp.headers['x-ds-refresh-token']
    stored = redis.hgetall(f'user:{USER}')
    assert get_plan(USER) == user['plan'] == {'name': 'Free', 'expireTime': None, 'isRecurring': False,
                                              'status': 'active'}
    assert stored['language'] == user['language']

    redis.hset(f'user:{USER}', mapping={'role': 'Admin', 'password': 'p'})
    user = client.post('/auth/userinfo', json=_login_body(username='new', avatar='b')).json['user']
    assert (user['username'], user['avatar'], user['role']) == ('new', 'b', 'Admin')
    assert 'password' not in user


def test_login_creates_new_user_with_defaults(env, redis):
    client, _, _ = env
    resp = client.post('/auth/login', json=_login_body())
    assert resp.status_code == 200 and resp.json['message'] == 'Login successful'
    user = resp.json['user']
    assert user['role'] == 'User' and isinstance(user['plan'], dict) and 'updated_at' not in user
    assert client.post('/auth/login', json={'supabase_access_token': TOKEN}).status_code == 400


def test_refresh_token_returns_new_access_token_and_user(env):
    client, admin, refresh = env
    resp = client.post('/auth/refresh-token', headers=refresh)
    assert resp.status_code == 200 and resp.headers['x-ds-access-token']
    assert json.loads(resp.data) == {'email': ADMIN, 'role': 'Admin', 'explanation_language': 'en'}


def test_check_email(env):
    client, _, _ = env
    assert client.post('/auth/check-email', json={'email': ADMIN}).json == {'exists': True, 'message': 'Email already exists'}
    assert client.post('/auth/check-email', json={'email': 'x@y'}).json == {'exists': False, 'message': 'Email is available'}
    assert client.post('/auth/check-email', json={}).status_code == 400


# Admin user management

def test_users_list_is_admin_only_and_hides_passwords(env, redis):
    client, admin, _ = env
    redis.hset(f'user:{USER}', mapping={'email': USER, 'role': 'User', 'plan': '{"name": "Stale"}', 'created_at': '5'})
    set_plan({'name': 'Pro'}, USER)
    with client.application.app_context():
        user = {'Authorization': 'Bearer ' + create_access_token(identity=USER)}
    assert client.get('/auth/users', headers=user).status_code == 403
    users = {u['email']: u for u in client.get('/auth/users', headers=admin).json['users']}
    assert users[ADMIN] == {'email': ADMIN, 'role': 'Admin', 'explanation_language': 'en'}
    assert users[USER]['plan'] == {'name': 'Pro'} and users[USER]['created_at'] == 5


def test_admin_sets_plan_with_expiry(env, redis):
    client, admin, _ = env
    redis.hset(f'user:{USER}', mapping={'email': USER})
    before = int(time.time() * 1000)
    resp = client.put('/auth/user/plan', headers=admin, json={'emails': [USER, 'nope@x'], 'plan': 'Pro', 'duration': 30})
    assert resp.status_code == 200 and resp.json['message'] == 'Plan update completed. 1 successful, 1 failed.'
    assert [(r['email'], r['success']) for r in resp.json['results']] == [(USER, True), ('nope@x', False)]
    plan = get_plan(USER)
    assert plan['name'] == 'Pro' and plan['expireTime'] - before >= 30 * 86400 * 1000 - 5000
    assert redis.hget(f'user:{USER}', 'updated_at')

    client.put('/auth/user/plan', headers=admin, json={'emails': [USER], 'plan': 'Free'})
    assert get_plan(USER) == {'name': 'Free', 'expireTime': None}
    assert [h['source'] for h in plan_history(USER)] == ['admin_set', 'admin_set']
    assert client.put('/auth/user/plan', headers=admin, json={'emails': [], 'plan': 'Pro'}).status_code == 400


def test_admin_sets_role(env, redis):
    client, admin, _ = env
    redis.hset(f'user:{USER}', mapping={'email': USER, 'role': 'User'})
    resp = client.put('/auth/user/role', headers=admin, json={'emails': [USER, 'nope@x'], 'role': 'Admin'})
    assert resp.json['message'] == 'Role update completed. 1 successful, 1 failed.'
    assert resp.json['results'][0] == {'email': USER, 'success': True, 'message': 'Role updated to Admin'}
    assert redis.hget(f'user:{USER}', 'role') == 'Admin'
    assert client.put('/auth/user/role', headers=admin, json={'emails': [USER]}).status_code == 400


# Admin statistics

def test_admin_stats_and_analytics(env, resource_redis, redis):
    client, admin, _ = env
    redis.hset('user:learner@example.test', 'role', 'User')
    listening = client.get('/service/admin/analytics/listening', headers=admin).json
    assert (listening['weeks'], listening['drills'], listening['reports']) == ([], [], [])
    with client.application.app_context():
        learner = {'Authorization': 'Bearer ' + create_access_token(identity='learner@example.test')}
    assert client.get('/service/admin/analytics/listening', headers=learner).status_code == 403
    resource_redis.hset('channel:c1', mapping={'name': 'One'})
    resource_redis.hset('channel:c2', mapping={'name': 'Two'})
    resource_redis.hset('video:c1:v1', mapping={'visibility': 'public', 'is_refined': 'true'})
    resource_redis.hset('video:c1:v2', mapping={'visibility': 'hidden'})
    resource_redis.hset('video:c9:v3', mapping={'visibility': 'PUBLIC'})

    stats = client.get('/service/admin/stats', headers=admin).json
    assert (stats['total_channels'], stats['total_videos']) == (2, 3) and stats['timestamp'] > 0

    data = client.get('/service/admin/analytics/videos', headers=admin).json
    assert data['summary'] == {'total_videos': 3, 'public_videos': 2, 'private_videos': 1,
                               'refined_videos': 1, 'unrefined_videos': 2}
    assert data['channels'] == [
        {'channel_id': 'c1', 'total_videos': 2, 'public_videos': 1, 'private_videos': 1, 'refined_videos': 1,
         'channel_name': 'One'},
        {'channel_id': 'c9', 'total_videos': 1, 'public_videos': 1, 'private_videos': 0, 'refined_videos': 0,
         'channel_name': 'Unknown Channel (c9)'},
    ]
