"""Shared fixtures: an in-memory Redis and a Flask app with the payment namespaces."""
import os

# Must be set before config.py is imported by any module under test
os.environ.setdefault('JWT_SECRET_KEY', 'test-secret-key-with-enough-length!!')
os.environ.setdefault('ZPAY_PID', 'testpid')
os.environ.setdefault('ZPAY_KEY', 'testkey')
os.environ.setdefault('ZPAY_NOTIFY_URL', 'https://example.test/notify')
os.environ.setdefault('ZPAY_RETURN_URL', 'https://example.test/')

import fakeredis
import pytest
import redis_manager

_fake = fakeredis.FakeRedis(decode_responses=True)
redis_manager.RedisManager.get_user_client = classmethod(lambda cls: _fake)

import auth_helpers  # noqa: E402
import plans  # noqa: E402
import payment_zpay  # noqa: E402
import payment  # noqa: E402

plans.redis_user_client = _fake
auth_helpers.redis_user_client = _fake
payment_zpay.redis_user_client = _fake
payment.redis_user_client = _fake

from flask import Flask  # noqa: E402
from flask_jwt_extended import JWTManager, create_access_token  # noqa: E402
from flask_restx import Api  # noqa: E402

TEST_EMAIL = 'user@example.test'


@pytest.fixture
def redis():
    _fake.flushall()
    yield _fake
    _fake.flushall()


@pytest.fixture
def app():
    flask_app = Flask(__name__)
    flask_app.config['JWT_SECRET_KEY'] = 'test-secret-key-with-enough-length!!'
    JWTManager(flask_app)
    api = Api(flask_app)
    api.add_namespace(payment_zpay.payment_zpay_ns, path='/zpay')
    api.add_namespace(payment.payment_ns, path='/payment')
    return flask_app


@pytest.fixture
def client(app, redis):
    return app.test_client()


@pytest.fixture
def auth_headers(app):
    with app.app_context():
        token = create_access_token(identity=TEST_EMAIL)
    return {'Authorization': f'Bearer {token}'}
