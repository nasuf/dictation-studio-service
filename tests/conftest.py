"""Shared fixtures: an in-memory Redis, a local Postgres for billing, and a Flask app with the payment namespaces."""
import os

# Must be set before config.py is imported by any module under test
os.environ.setdefault('JWT_SECRET_KEY', 'test-secret-key-with-enough-length!!')
os.environ.setdefault('ZPAY_PID', 'testpid')
os.environ.setdefault('ZPAY_KEY', 'testkey')
os.environ.setdefault('ZPAY_NOTIFY_URL', 'https://example.test/notify')
os.environ.setdefault('ZPAY_RETURN_URL', 'https://example.test/')
# Billing tests need a throwaway Postgres, e.g.
#   docker run -d --name ds-test-pg -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=ds_test -p 5433:5432 postgres:15-alpine
os.environ['DATABASE_URL'] = os.environ.get('TEST_DATABASE_URL',
                                            'postgresql://postgres:postgres@localhost:5433/ds_test')

import fakeredis
import pytest
from core import redis_manager

# Every module gets its Redis clients from RedisManager at import time, so swapping the
# factory here (before anything else is imported) puts the whole app on one in-memory server.
_server = fakeredis.FakeServer()
redis_manager.RedisManager._get_client = classmethod(
    lambda cls, db, max_connections: cls._clients.setdefault(
        db, fakeredis.FakeRedis(server=_server, db=db, decode_responses=True)))

from payments import waffo as payment_waffo  # noqa: E402
from payments import zpay as payment_zpay  # noqa: E402
from payments import routes as payment  # noqa: E402

import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402
from core import db  # noqa: E402
from jobs import migrate  # noqa: E402

from flask import Flask  # noqa: E402
from flask_jwt_extended import JWTManager, create_access_token  # noqa: E402
from flask_restx import Api  # noqa: E402

TEST_EMAIL = 'user@example.test'


BILLING_TABLES = ('billing.audit_events, billing.subscriptions, billing.plan_history, billing.user_plans, billing.zpay_orders, billing.redeem_codes, '
                  'billing.entitlements, billing.entitlement_history, billing.ai_usage, billing.ai_video_unlocks, billing.ai_glossary_unlocks, '
                  'billing.invite_codes, billing.referrals, billing.referral_events, ai.video_insights, '
                  'ai.semantic_sessions, ai.semantic_answers, ai.semantic_points, ai.coach_attempts, '
                  'ai.coach_reports, ai.report_leases, ai.word_contexts, '
                  'ai.listening_sources, ai.listening_reports, ai.listening_days, '
                  'ai.listening_imports, ai.listening_saved, ai.listening_retries, '
                  'ai.prompt_checks, ai.checked_generations, stats.visits')


@pytest.fixture(scope='session')
def _billing_schema():
    """A fresh billing schema, built by the real migrations."""
    with psycopg.connect(db.conninfo(), autocommit=True, row_factory=dict_row) as conn:
        conn.execute("drop schema if exists billing cascade")
        conn.execute("drop schema if exists ai cascade")
        conn.execute("drop schema if exists stats cascade")
        conn.execute("drop schema if exists ds_meta cascade")
        migrate.apply_migrations(conn)
    yield
    db.close()


@pytest.fixture(autouse=True)
def pg(_billing_schema):
    """Empty billing tables for every test; yields a connection for direct checks."""
    with db.connection() as conn:
        conn.execute(f"truncate {BILLING_TABLES}")
        yield conn


@pytest.fixture(autouse=True)
def _no_real_tagging(monkeypatch):
    """Generating an overview also tags the video: never with the real model in tests."""
    from content import tags

    def no_model(*args, **kwargs):
        raise AssertionError("tests must not call the tagging model")
    monkeypatch.setattr(tags, '_chat', no_model)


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


@pytest.fixture(autouse=True)
def _no_waffo(monkeypatch):
    """Whatever the machine's environment has: no test reaches Waffo unless it sets this up."""
    import config
    for name in ('WAFFO_MERCHANT_ID', 'WAFFO_PRIVATE_KEY', 'WAFFO_STORE_ID', 'WAFFO_WEBHOOK_PUBLIC_KEY'):
        monkeypatch.setattr(config, name, None)


@pytest.fixture(scope='session')
def _waffo_keys():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
    public = key.public_key().public_bytes(serialization.Encoding.PEM,
                                           serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    return key, private, public


@pytest.fixture
def waffo_env(monkeypatch, _waffo_keys):
    """Waffo set up in test mode, with one key pair for requests and webhooks. Returns the private key."""
    import config
    key, private, public = _waffo_keys
    monkeypatch.setattr(config, 'WAFFO_MERCHANT_ID', 'MER_test')
    monkeypatch.setattr(config, 'WAFFO_PRIVATE_KEY', private.replace('\n', '\\n'))
    monkeypatch.setattr(config, 'WAFFO_STORE_ID', 'STO_test')
    monkeypatch.setattr(config, 'WAFFO_ENVIRONMENT', 'test')
    monkeypatch.setattr(config, 'WAFFO_WEBHOOK_PUBLIC_KEY', public)
    return key


@pytest.fixture
def sift(monkeypatch, waffo_env):
    """Blocks prompts with "bad", holds ones with "maybe", is down for "down". Records the prompts."""
    from core import waffo
    from insights import moderation
    prompts = []

    def post(path, payload, timeout):
        prompt = payload['prompt']
        prompts.append(payload)
        assert path == moderation.PATH and len(prompt) <= moderation.MAX_PROMPT
        if 'down' in prompt:
            raise waffo.WaffoError('busy', 429, 7)
        action = 'block' if 'bad' in prompt else 'review' if 'maybe' in prompt else 'allow'
        return {'action': action, 'reasonCode': 'x', 'requestId': f'REQ_{len(prompts)}'}
    monkeypatch.setattr(waffo, 'post', post)
    monkeypatch.setattr(moderation.time, 'sleep', lambda s: prompts.append(s))
    return prompts


@pytest.fixture
def app():
    flask_app = Flask(__name__)
    flask_app.config['JWT_SECRET_KEY'] = 'test-secret-key-with-enough-length!!'
    JWTManager(flask_app)
    api = Api(flask_app)
    api.add_namespace(payment_zpay.payment_zpay_ns, path='/zpay')
    api.add_namespace(payment_waffo.payment_waffo_ns, path='/waffo')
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


# Billing data helpers (Postgres), for tests that set up or check plans, orders and codes directly

def get_plan(email=TEST_EMAIL):
    from payments import repository
    return repository.get_plan(email)


def set_plan(plan, email=TEST_EMAIL):
    from payments import repository
    repository.save_plan(email, plan, {'time': 0, 'source': 'test'})


def plan_history(email=TEST_EMAIL):
    from payments import repository
    return repository.get_plan_history(email)


def order_field(order_id, field):
    from payments import repository
    return repository.get_order(order_id).get(field)


def code_exists(random_part):
    from payments import repository
    return repository.get_verification_code(random_part) is not None


def save_code(random_part, code_data):
    from payments import repository
    repository.save_verification_code(random_part, code_data)
