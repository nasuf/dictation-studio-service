"""Smoke test: the full app imports and every route module is mounted."""
import service


def _rules():
    return {r.rule for r in service.app.url_map.iter_rules()}


def test_each_route_module_is_registered():
    rules = _rules()
    # One route from each module that registers on the service namespace
    assert '/dictation-studio/service/channel' in rules            # channel.py
    assert '/dictation-studio/service/transcript' in rules         # transcript.py
    assert '/dictation-studio/service/admin/stats' in rules        # admin_stats.py
    assert '/dictation-studio/payment/zpay/notify' in rules        # payment_zpay.py


def test_swagger_spec_builds():
    resp = service.app.test_client().get('/swagger.json')
    assert resp.status_code == 200
    assert len(resp.get_json()['paths']) >= 66
