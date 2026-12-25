"""The safety check before generation: nothing users wrote reaches a model without an "allow"."""
import pytest
from conftest import TEST_EMAIL

from content.errors import ContentError
from core import waffo
from insights import moderation


def _actions(texts, **kwargs):
    return [v.action for v in moderation.screen(TEST_EMAIL, 'retelling', texts, **kwargs)]


def test_no_check_until_waffo_is_set_up(pg):
    assert _actions(['bad']) == ['allow']
    moderation.require_clear(TEST_EMAIL, 'k', ['bad'], 'ref')
    assert pg.execute('select count(*) as n from ai.checked_generations').fetchone()['n'] == 0


def test_texts_go_together_and_a_bad_one_stands_alone(sift):
    assert _actions(['one', 'two', ' ']) == ['allow'] * 3
    assert [p['prompt'] for p in sift] == ['one\ntwo']
    assert _actions(['three', 'bad', 'maybe']) == ['allow', 'block', 'review']
    assert [p['prompt'] for p in sift[1:]] == ['three\nbad\nmaybe', 'three', 'bad', 'maybe']


def test_only_cleared_texts_are_remembered_and_never_the_text(sift, pg):
    _actions(['fine'])
    _actions(['bad'])
    sift.clear()
    assert _actions(['fine']) == ['allow'] and not sift
    assert _actions(['bad']) == ['block'] and len(sift) == 1
    rows = pg.execute('select * from ai.prompt_checks').fetchall()
    assert 'fine' not in str(rows) and {r['action'] for r in rows} == {'allow', 'block'}


def test_a_check_that_is_down_never_clears(sift):
    assert _actions(['down']) == ['review'] and len(sift) == 1
    sift.clear()
    # Off the request it waits as long as it's told, and tries three times
    assert _actions(['down'], patient=True) == ['review']
    assert [p for p in sift if isinstance(p, int)] == [7, 7]
    moderation.refuse_blocked(TEST_EMAIL, 'k', ['down'])
    with pytest.raises(ContentError) as error:
        moderation.require_clear(TEST_EMAIL, 'k', ['down'], 'ref')
    assert (error.value.message, error.value.status) == ('content_check_unavailable', 503)


def test_a_degraded_answer_is_no_verdict(monkeypatch, waffo_env):
    monkeypatch.setattr(waffo, 'post', lambda *a, **k: {'action': 'review', 'reasonCode': 'service_degraded',
                                                        'requestId': 'REQ_1'})
    assert moderation.screen(TEST_EMAIL, 'k', ['a', 'b']) == [moderation.Verdict('review')] * 2


def test_long_texts_are_checked_in_full(sift):
    assert _actions(['a' * 12000 + 'bad']) == ['block']
    assert _actions(['b' * 6000, 'c' * 6000]) == ['allow'] * 2


def test_language_hints(sift):
    for text in ('hello', '价格上涨', 'これは本です', '가격이 올랐다'):
        _actions([text])
    assert [p.get('locale') for p in sift] == ['en', 'zh', 'ja', None]


def test_generations_keep_the_checks_that_cleared_them(sift, pg):
    moderation.require_clear(TEST_EMAIL, 'semantic_summary', ['one', 'two'], 'ref-1')
    row = pg.execute('select kind, reference, request_ids from ai.checked_generations').fetchone()
    assert row == {'kind': 'semantic_summary', 'reference': 'ref-1', 'request_ids': ['REQ_1']}
    with pytest.raises(ContentError) as error:
        moderation.require_clear(TEST_EMAIL, 'k', ['bad'], 'ref-2')
    assert (error.value.message, error.value.status) == ('content_blocked', 422)
