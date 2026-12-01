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
from core import redis_manager

# Every module gets its Redis clients from RedisManager at import time, so swapping the
# factory here (before anything else is imported) puts the whole app on one in-memory server.
_server = fakeredis.FakeServer()
redis_manager.RedisManager._get_client = classmethod(
    lambda cls, db, max_connections: cls._clients.setdefault(
        db, fakeredis.FakeRedis(server=_server, db=db, decode_responses=True)))

from payments import zpay as payment_zpay  # noqa: E402
from payments import routes as payment  # noqa: E402

from flask import Flask  # noqa: E402
from flask_jwt_extended import JWTManager, create_access_token  # noqa: E402
from flask_restx import Api  # noqa: E402

TEST_EMAIL = 'user@example.test'


@pytest.fixture
def redis():
    """The user DB (0). Flushes every DB before and after the test."""
    client = redis_manager.RedisManager.get_user_client()
    client.flushall()
    yield client
    client.flushall()


@pytest.fixture
def resource_redis(redis):
    """The resource DB (1): channels and videos."""
    return redis_manager.RedisManager.get_resource_client()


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
