import time

from conftest import get_plan, plan_history, set_plan
from payments import plans as payment_plans

DAY_MS = 86400 * 1000


def _plan(redis, email):
    return get_plan(email)


def test_resets_only_expired_non_recurring_plans(redis):
    now = int(time.time() * 1000)
    plans = {
        'expired@example.test': {'name': 'Premium', 'expireTime': now - DAY_MS, 'isRecurring': False},
        'active@example.test': {'name': 'Pro', 'expireTime': now + DAY_MS, 'isRecurring': False},
        'recurring@example.test': {'name': 'Pro', 'expireTime': now - DAY_MS, 'isRecurring': 'true'},
        'recurring_bool@example.test': {'name': 'Pro', 'expireTime': now - DAY_MS, 'isRecurring': True},
        'cancelled@example.test': {'name': 'Pro', 'expireTime': now - DAY_MS, 'isRecurring': True, 'cancelAt': now},
        'free@example.test': {'name': 'Free', 'expireTime': None},
    }
    for email, plan in plans.items():
        set_plan(plan, email)

    result = payment_plans.check_expired_plans()

    assert result['expired'] == 2
    assert _plan(redis, 'expired@example.test')['name'] == 'Free'
    assert _plan(redis, 'cancelled@example.test')['name'] == 'Free'
    assert plan_history('expired@example.test')[-1]['source'] == 'expired'
    for email in ('active@example.test', 'recurring@example.test', 'recurring_bool@example.test'):
        assert _plan(redis, email) == plans[email]


def test_generate_custom_code_requires_admin(client, redis, auth_headers):
    redis.hset('user:user@example.test', 'role', 'User')
    resp = client.post('/payment/generate-custom-code', headers=auth_headers, json={'days': 30})
    assert resp.status_code == 403
