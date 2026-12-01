import requests

from auth import supabase as supabase_auth


class _Resp:
    def __init__(self, status_code, body=None):
        self.status_code, self._body = status_code, body

    def json(self):
        return self._body


def test_returns_lowercased_email_for_valid_token(monkeypatch):
    seen = {}

    def fake_get(url, headers, timeout):
        seen.update(url=url, headers=headers)
        return _Resp(200, {'email': 'Real@Example.TEST'})

    monkeypatch.setattr(supabase_auth.requests, 'get', fake_get)
    assert supabase_auth.get_supabase_user_email('tok') == 'real@example.test'
    assert seen['url'].endswith('/auth/v1/user')
    assert seen['headers']['Authorization'] == 'Bearer tok'


def test_returns_none_when_supabase_rejects_or_is_unreachable(monkeypatch):
    monkeypatch.setattr(supabase_auth.requests, 'get', lambda *a, **kw: _Resp(403, {'msg': 'bad_jwt'}))
    assert supabase_auth.get_supabase_user_email('tok') is None

    def boom(*a, **kw):
        raise requests.ConnectionError('down')

    monkeypatch.setattr(supabase_auth.requests, 'get', boom)
    assert supabase_auth.get_supabase_user_email('tok') is None
    assert supabase_auth.get_supabase_user_email('') is None
