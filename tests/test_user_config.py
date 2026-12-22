"""POST /user/config may only change client settings, never role or plan; /user/all is admin only."""
import json

import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from flask_restx import Api

import users.feedback  # noqa: F401  registers the routes on user_ns
import users.routes  # noqa: F401
from users.namespace import user_ns

EMAIL = 'user@example.test'


@pytest.fixture
def user_client(redis):
    flask_app = Flask(__name__)
    flask_app.config['JWT_SECRET_KEY'] = 'test-secret-key-with-enough-length!!'
    JWTManager(flask_app)
    Api(flask_app).add_namespace(user_ns, path='/user')
    redis.hset(f'user:{EMAIL}', mapping={'role': 'User', 'plan': json.dumps({'name': 'Free'}),
                                         'dictation_config': json.dumps({'playback_speed': 1, 'shortcuts': {'a': 1}})})
    with flask_app.app_context():
        headers = {'Authorization': 'Bearer ' + create_access_token(identity=EMAIL)}
    return flask_app.test_client(), headers


def test_config_updates_allowed_fields(user_client, redis):
    client, headers = user_client
    resp = client.post('/user/config', headers=headers,
                       json={'language': 'zh', 'dictation_config': {'playback_speed': 1.5}})
    assert resp.status_code == 200, resp.json
    assert redis.hget(f'user:{EMAIL}', 'language') == 'zh'
    assert json.loads(redis.hget(f'user:{EMAIL}', 'dictation_config')) == {'playback_speed': 1.5, 'shortcuts': {'a': 1}}


@pytest.mark.parametrize('field, value', [
    ('role', 'Admin'),
    ('plan', {'name': 'Premium', 'expireTime': 9999999999999}),
    ('quota', {}),
])
def test_config_rejects_server_managed_fields(user_client, redis, field, value):
    client, headers = user_client
    before = redis.hgetall(f'user:{EMAIL}')
    resp = client.post('/user/config', headers=headers, json={'language': 'zh', field: value})
    assert resp.status_code == 400
    assert redis.hgetall(f'user:{EMAIL}') == before


def test_all_users_requires_admin(user_client, redis):
    client, headers = user_client
    assert client.get('/user/all', headers=headers).status_code == 403
    redis.hset(f'user:{EMAIL}', 'role', 'Admin')
    resp = client.get('/user/all', headers=headers)
    assert resp.status_code == 200 and len(resp.json['users']) == 1


def test_feedback_of_another_user_requires_admin(user_client, redis):
    client, headers = user_client
    other = 'other@example.test'
    redis.hset(f'user:{other}', mapping={'role': 'User', 'feedback_messages': json.dumps([{'id': 'FB_1', 'message': 'secret'}])})
    redis.hset(f'user:{EMAIL}', 'feedback_messages', json.dumps([{'id': 'FB_2', 'message': 'mine'}]))
    assert client.get('/user/feedback', headers=headers).json[0]['message'] == 'mine'
    assert client.get('/user/feedback', headers=headers, query_string={'userEmail': EMAIL}).status_code == 200
    assert client.get('/user/feedback', headers=headers, query_string={'userEmail': other}).status_code == 403
    redis.hset(f'user:{EMAIL}', 'role', 'Admin')
    resp = client.get('/user/feedback', headers=headers, query_string={'userEmail': other})
    assert resp.status_code == 200 and resp.json[0]['message'] == 'secret'


def test_explanation_language_is_validated(user_client, redis):
    client, headers = user_client
    resp = client.post('/user/config', headers=headers, json={'explanation_language': 'zhTraditional'})
    assert resp.status_code == 200 and resp.json['config']['explanation_language'] == 'zhTraditional'
    assert redis.hget(f'user:{EMAIL}', 'explanation_language') == 'zhTraditional'
    assert client.post('/user/config', headers=headers, json={'explanation_language': 'xx'}).status_code == 400
    assert redis.hget(f'user:{EMAIL}', 'explanation_language') == 'zhTraditional'

    for language in ('ja', 'ko'):
        resp = client.post('/user/config', headers=headers, json={'explanation_language': language})
        assert resp.status_code == 200 and resp.json['config']['explanation_language'] == language


def test_changing_the_interface_language_keeps_the_explanation_language(user_client, redis):
    client, headers = user_client
    redis.hset(f'user:{EMAIL}', 'language', 'zh')
    resp = client.post('/user/config', headers=headers, json={'language': 'en'})
    assert resp.json['config']['language'] == 'en' and resp.json['config']['explanation_language'] == 'zh'
    assert redis.hget(f'user:{EMAIL}', 'explanation_language') == 'zh'
