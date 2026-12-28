"""Smoke test: the full app imports and every route module is mounted."""
import app as service


def _rules():
    return {r.rule for r in service.app.url_map.iter_rules()}


def test_each_route_module_is_registered():
    rules = _rules()
    # One route from each module that registers on the service namespace
    assert '/dictation-studio/service/channel' in rules            # channel.py
    assert '/dictation-studio/service/transcript' in rules         # transcript.py
    assert '/dictation-studio/service/admin/stats' in rules        # admin_stats.py
    assert '/dictation-studio/payment/waffo/webhook' in rules      # payments/waffo.py


def test_swagger_spec_builds():
    resp = service.app.test_client().get('/swagger.json')
    assert resp.status_code == 200
    assert len(resp.get_json()['paths']) >= 65


def test_token_signed_with_another_key_is_rejected_with_401():
    import time
    import jwt as pyjwt
    import app as service
    now = int(time.time())
    token = pyjwt.encode({'sub': 'x@example.test', 'type': 'access', 'fresh': False, 'jti': 'j',
                          'iat': now, 'nbf': now, 'exp': now + 600}, 'your-secret-key', algorithm='HS256')
    resp = service.app.test_client().get('/dictation-studio/user/progress/channel',
                                          headers={'Authorization': f'Bearer {token}'})
    assert resp.status_code == 401
    assert resp.get_json()['error'] == 'Invalid or expired token'


def test_expired_token_is_rejected_with_401():
    from datetime import timedelta
    from flask_jwt_extended import create_access_token
    import app as service
    with service.app.app_context():
        token = create_access_token(identity='x@example.test', expires_delta=timedelta(seconds=-1))
    resp = service.app.test_client().get('/dictation-studio/user/progress/channel',
                                          headers={'Authorization': f'Bearer {token}'})
    assert resp.status_code == 401


def test_register_endpoint_is_gone():
    assert '/dictation-studio/auth/register' not in _rules()


def test_logged_out_token_is_rejected(redis):
    from flask_jwt_extended import create_access_token, decode_token
    from core import auth_helpers
    with service.app.app_context():
        token = create_access_token(identity='x@example.test')
        jti = decode_token(token)['jti']
    client = service.app.test_client()
    headers = {'Authorization': f'Bearer {token}'}
    assert client.post('/dictation-studio/auth/logout', headers=headers).status_code == 200
    assert auth_helpers.redis_blacklist_client.exists(jti)
    resp = client.post('/dictation-studio/auth/logout', headers=headers)
    assert resp.status_code == 401
    assert resp.get_json()['error'] == 'Invalid or expired token'


def test_authenticated_requests_record_last_active(redis):
    from flask_jwt_extended import create_access_token
    from core import auth_helpers
    with service.app.app_context():
        token = create_access_token(identity='x@example.test')
    client = service.app.test_client()
    client.get('/dictation-studio/user/progress/channel', headers={'Authorization': f'Bearer {token}'})
    assert auth_helpers.redis_user_client.zscore(auth_helpers.LAST_ACTIVE_KEY, 'x@example.test') > 0


def test_unhandled_errors_do_not_leak_exception_text(monkeypatch):
    from content import repository

    class Boom:
        def scan_iter(self, *a, **kw):
            raise RuntimeError('redis://secret-host:6380 AUTH failed')

    monkeypatch.setattr(repository, 'redis_resource_client', Boom())
    resp = service.app.test_client().get('/dictation-studio/service/channel')
    assert resp.status_code == 500
    assert 'secret-host' not in resp.get_data(as_text=True)
