"""/auth/login and /auth/userinfo must only issue JWTs for the email verified by Supabase."""
import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, decode_token
from flask_restx import Api

from conftest import set_plan

from auth import login_service, routes as auth

VERIFIED_EMAIL = 'real@example.test'
VALID_SUPABASE_TOKEN = 'valid-supabase-token'


@pytest.fixture
def auth_client(redis, monkeypatch):
    monkeypatch.setattr(login_service, 'get_supabase_user_email',
                        lambda token: VERIFIED_EMAIL if token == VALID_SUPABASE_TOKEN else None)
    flask_app = Flask(__name__)
    flask_app.config['JWT_SECRET_KEY'] = 'test-secret-key-with-enough-length!!'
    JWTManager(flask_app)
    Api(flask_app).add_namespace(auth.auth_ns, path='/auth')
    return flask_app, flask_app.test_client()


def _identity(flask_app, resp):
    with flask_app.app_context():
        return decode_token(resp.headers['x-ds-access-token'])['sub']


@pytest.mark.parametrize('path', ['/auth/login', '/auth/userinfo'])
def test_token_is_issued_for_the_verified_email_not_the_claimed_one(auth_client, path):
    flask_app, client = auth_client
    resp = client.post(path, json={'email': 'admin@example.test', 'username': 'u', 'avatar': 'a',
                                   'supabase_access_token': VALID_SUPABASE_TOKEN})
    assert resp.status_code == 200, resp.json
    assert _identity(flask_app, resp) == VERIFIED_EMAIL
    assert resp.json['user']['email'] == VERIFIED_EMAIL


@pytest.mark.parametrize('path', ['/auth/login', '/auth/userinfo'])
def test_invalid_supabase_token_is_rejected(auth_client, redis, path):
    _, client = auth_client
    resp = client.post(path, json={'email': VERIFIED_EMAIL, 'username': 'u', 'avatar': 'a',
                                   'supabase_access_token': 'forged'})
    assert resp.status_code == 401
    assert 'x-ds-access-token' not in resp.headers
    assert not redis.exists(f'user:{VERIFIED_EMAIL}')


@pytest.mark.parametrize('path', ['/auth/login', '/auth/userinfo'])
def test_missing_supabase_token_is_rejected_when_required(auth_client, monkeypatch, path):
    _, client = auth_client
    monkeypatch.setattr(login_service, 'SUPABASE_AUTH_REQUIRED', True)
    resp = client.post(path, json={'email': VERIFIED_EMAIL, 'username': 'u', 'avatar': 'a'})
    assert resp.status_code == 401
    assert 'x-ds-access-token' not in resp.headers


def test_login_keeps_existing_user_data(auth_client, redis):
    flask_app, client = auth_client
    redis.hset(f'user:{VERIFIED_EMAIL}', mapping={'role': 'Admin', 'plan': '{"name": "Stale"}'})
    set_plan({'name': 'Pro'}, VERIFIED_EMAIL)
    resp = client.post('/auth/login', json={'username': 'u', 'avatar': 'a',
                                            'supabase_access_token': VALID_SUPABASE_TOKEN})
    assert resp.status_code == 200, resp.json
    assert resp.json['user']['role'] == 'Admin'
    assert resp.json['user']['plan'] == {'name': 'Pro'}


def test_new_user_keeps_the_explanation_language_picked_at_sign_up(auth_client, redis):
    flask_app, client = auth_client
    resp = client.post('/auth/login', json={'username': 'u', 'avatar': 'a', 'explanation_language': 'zhTraditional',
                                            'supabase_access_token': VALID_SUPABASE_TOKEN})
    assert resp.status_code == 200, resp.json
    assert resp.json['user']['explanation_language'] == 'zhTraditional'
    assert redis.hget(f'user:{VERIFIED_EMAIL}', 'explanation_language') == 'zhTraditional'
    # A later login doesn't change it
    client.post('/auth/login', json={'username': 'u', 'avatar': 'a', 'explanation_language': 'en',
                                     'supabase_access_token': VALID_SUPABASE_TOKEN})
    assert redis.hget(f'user:{VERIFIED_EMAIL}', 'explanation_language') == 'zhTraditional'


def test_a_new_account_without_a_valid_pick_reads_english_whatever_the_interface(auth_client, redis):
    flask_app, client = auth_client
    resp = client.post('/auth/userinfo', json={'username': 'u', 'avatar': 'a', 'explanation_language': 'xx',
                                               'supabase_access_token': VALID_SUPABASE_TOKEN})
    assert resp.status_code == 200, resp.json
    assert resp.json['user']['explanation_language'] == 'en'
    assert redis.hget(f'user:{VERIFIED_EMAIL}', 'explanation_language') == 'en'
    from users import explanation_language
    redis.hset(f'user:{VERIFIED_EMAIL}', 'language', 'zh')
    assert explanation_language.for_email(VERIFIED_EMAIL) == 'en'


@pytest.mark.parametrize('language', ['es', 'fr', 'de'])
def test_spanish_french_and_german_can_be_picked(auth_client, redis, language):
    flask_app, client = auth_client
    resp = client.post('/auth/login', json={'username': 'u', 'avatar': 'a', 'explanation_language': language,
                                            'supabase_access_token': VALID_SUPABASE_TOKEN})
    assert resp.json['user']['explanation_language'] == language


@pytest.mark.parametrize('path', ['/auth/login', '/auth/userinfo'])
@pytest.mark.parametrize('picked, stored', [('zh', 'zh'), ('de', 'de'), ('xx', 'en'), (None, 'en')])
def test_a_new_account_keeps_the_interface_language_chosen_before(auth_client, redis, path, picked, stored):
    flask_app, client = auth_client
    body = {'username': 'u', 'avatar': 'a', 'supabase_access_token': VALID_SUPABASE_TOKEN}
    resp = client.post(path, json={**body, 'language': picked})
    assert resp.status_code == 200, resp.json
    assert resp.json['user']['language'] == stored
    assert redis.hget(f'user:{VERIFIED_EMAIL}', 'language') == stored
    # Explanations are a choice of their own
    assert resp.json['user']['explanation_language'] == 'en'
    # A later sign-in, on a device set to something else, leaves the account as it is
    client.post(path, json={**body, 'language': 'ko'})
    assert redis.hget(f'user:{VERIFIED_EMAIL}', 'language') == stored


@pytest.mark.parametrize('path', ['/auth/login', '/auth/userinfo'])
def test_a_new_account_keeps_where_it_came_from(auth_client, redis, path):
    flask_app, client = auth_client
    body = {'username': 'u', 'avatar': 'a', 'supabase_access_token': VALID_SUPABASE_TOKEN}
    assert client.post(path, json={**body, 'source': 'Reddit'}).status_code == 200
    assert redis.hget(f'user:{VERIFIED_EMAIL}', 'signup_source') == 'reddit'
    client.post(path, json={**body, 'source': 'direct'})
    assert redis.hget(f'user:{VERIFIED_EMAIL}', 'signup_source') == 'reddit'
