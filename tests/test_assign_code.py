import hashlib
import time

from flask_jwt_extended import create_access_token

from conftest import TEST_EMAIL, code_exists, get_plan, plan_history, save_code, set_plan

DAY_MS = 86400 * 1000
ADMIN_EMAIL = 'admin@example.test'


def _admin_headers(app, redis):
    redis.hset(f'user:{ADMIN_EMAIL}', mapping={'role': 'Admin'})
    with app.app_context():
        return {'Authorization': 'Bearer ' + create_access_token(identity=ADMIN_EMAIL)}


def _make_code(redis, days, duration='30days'):
    random_part, timestamp = 'abc123', 1700000000.0
    save_code(random_part, {'timestamp': timestamp, 'duration': duration, 'days': days})
    return f"{random_part}-{hashlib.sha256(f'{random_part}:{duration}:{timestamp}'.encode()).hexdigest()[:8]}"


def _assign(client, headers, code):
    return client.post('/payment/assign-code', headers=headers, json={'code': code, 'userEmail': TEST_EMAIL})


def _plan(redis):
    return get_plan()


def test_assign_code_stacks_days_and_keeps_higher_tier(app, client, redis):
    now = int(time.time() * 1000)
    redis.hset(f'user:{TEST_EMAIL}', 'email', TEST_EMAIL)
    set_plan({'name': 'Premium', 'expireTime': now + 100 * DAY_MS})
    code = _make_code(redis, 30)
    resp = _assign(client, _admin_headers(app, redis), code)
    assert resp.status_code == 200, resp.json
    plan = _plan(redis)
    assert plan['name'] == 'Premium'
    assert abs(plan['expireTime'] - (now + 130 * DAY_MS)) < 60_000
    assert not code_exists('abc123')


def test_assign_code_records_history(app, client, redis):
    redis.hset(f'user:{TEST_EMAIL}', 'email', TEST_EMAIL)
    code = _make_code(redis, 90, '90days')
    assert _assign(client, _admin_headers(app, redis), code).status_code == 200
    assert _plan(redis)['name'] == 'Premium'
    history = plan_history()
    assert history[-1]['code'] == code and history[-1]['days_added'] == 90


def test_assign_code_rejects_tampered_code(app, client, redis):
    redis.hset(f'user:{TEST_EMAIL}', 'email', TEST_EMAIL)
    _make_code(redis, 30)
    assert _assign(client, _admin_headers(app, redis), 'abc123-deadbeef').status_code == 400
    assert code_exists('abc123')


def test_assign_code_requires_admin(app, client, redis, auth_headers):
    redis.hset(f'user:{TEST_EMAIL}', 'email', TEST_EMAIL)
    code = _make_code(redis, 30)
    assert _assign(client, auth_headers, code).status_code == 403
