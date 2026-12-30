"""Use the deployed HTTP contracts, local PostgreSQL migrations and deterministic model doubles."""
import json
from uuid import uuid4

import pytest

from conftest import set_plan
from content.difficulty import transcript_hash
from insights import coach_repository, semantic, summary
from insights.generator import GenerationError
from test_semantic_dictation import CH, EMAIL, PAID, FakeChat, env as semantic_env

env = semantic_env


@pytest.fixture
def ready(env, resource_redis):
    set_plan(PAID, EMAIL)
    source = f'video:{CH}:v1'
    resource_redis.hset(f'channel:{CH}', 'videos', json.dumps(['v1', 'v2', 'v3']))
    resource_redis.hset(source, 'difficulty', json.dumps({'grade': {'level': 3}}))
    return *env, transcript_hash(resource_redis.hget(source, 'transcript'))


def event(index=1, score=75, **other):
    return dict(id=str(uuid4()), index=index, score=score, units=4, keys=['numbers'],
                errors=['numbers'] if score < 100 else [], impact=score < 100, **other)


def test_history_idempotent_first_review_and_retention(ready, pg):
    c, h, version = ready
    url = f'/ai/coach/attempts/{CH}/v1'
    def post(e):
        return c.post(url, headers=h, json=dict(events=[e], transcriptVersion=version))

    first = event()
    assert post(first).status_code == post(first).status_code == 200
    assert post(event(2, 100)).status_code == 200
    assert post(event(1, 100)).status_code == 200
    profile = c.get('/ai/coach/profile?language=en&level=3&days=7', headers=h).json
    assert profile['first']['sentences'] == 2 and profile['first']['accuracy'] == 88
    assert profile['first']['skills']['numbers'] == {'total': 2, 'errors': 1}
    assert profile['review']['accuracy'] == 100 and profile['review']['sentences'] == 1
    assert c.get('/ai/coach/profile?language=ko', headers=h).json['first']['sentences'] == 0
    assert c.get('/ai/coach/drills', headers=h).json['items'] == []
    pg.execute("update ai.coach_attempts set recorded_at=now()-interval '8 days'")
    assert c.get('/ai/coach/profile?days=7', headers=h).json['previous']['sentences'] == 2
    assert coach_repository.stats('other', 30, None, None) == []


def test_review_and_new_example_public_only(ready, resource_redis):
    c, h, version = ready
    resource_redis.hset(f'video:{CH}:v3', 'visibility', 'private')
    c.post(f'/ai/coach/attempts/{CH}/v1', headers=h, json=dict(events=[event()], transcriptVersion=version))
    items = c.get('/ai/coach/drills?skill=numbers&minutes=5', headers=h).json['items']
    assert [i['videoId'] for i in items] == ['v1', 'v2']
    assert items[0]['index'] == 1 and items[1]['fresh'] and items[0]['transcript'] != items[1]['transcript']
    resource_redis.hset(f'video:{CH}:v1', 'visibility', 'private')
    assert not c.get('/ai/coach/drills', headers=h).json['items']


def test_entitlement_and_validation(env, resource_redis):
    c, h = env
    assert c.get('/ai/coach/profile').status_code == 401
    assert not c.get('/ai/coach/profile', headers=h).json['full']
    assert c.get('/ai/coach/profile?days=8', headers=h).status_code == 400
    assert c.get('/ai/coach/drills', headers=h).status_code == 403
    # Retelling and dictating together is open to everyone, in the videos they have
    assert c.get(f'/ai/semantic/{CH}/v1?joint=1', headers=h).json['seen'] == []
    assert c.post(f'/ai/semantic/{CH}/v1/joint', headers=h, json={}).status_code == 400
    assert c.get('/ai/access', headers=h).json['limits']['semantic_dictation'] == dict(trial=5, full=80)
    url = f'/ai/coach/attempts/{CH}/v1'
    version = transcript_hash(resource_redis.hget(f'video:{CH}:v1', 'transcript'))
    assert c.post(url, headers=h, json=dict(events=[event()], transcriptVersion="old")).status_code == 409
    for bad in [None, {}, event(30), event(True), event(1, 120), {**event(), 'errors':['fake']}]:
        assert c.post(url, headers=h, json=dict(events=[bad], transcriptVersion=version)).status_code == 400


def test_summary_grounding_cache_expiry_and_failure(ready, pg, redis, monkeypatch):
    c, h, version = ready
    url = f'/ai/dictation-summary/{CH}/v1'
    payload = dict(wrong=[dict(typed='50%', correct='forged', index=1, impact=True)], answered=4, accuracy=81,
                   skills={'numbers': {'total': 3, 'errors': 1}}, correctIndexes=[0], transcriptVersion=version)
    calls = []

    def fake(key, system, user):
        calls.append(user)
        return {'summary': 'Review the number', 'tips': ['Replay'], 'coaching': [
            {'index': 1, 'note': 'Check'}, {'index': 832, 'note': 'Invalid'}]}, {}

    monkeypatch.setattr(summary, '_chat', fake)
    for body in [{**payload, 'wrong': []}, {**payload, 'answered': 1, 'correctIndexes': []}]:
        assert c.post(url, headers=h, json=body).json['skipped']
    assert c.post(url, headers=h, json={**payload, 'correctIndexes':[1]}).status_code == 400
    assert not calls
    lock = coach_repository.acquire(EMAIL)
    assert c.post(url, headers=h, json=payload).status_code == 409
    coach_repository.release(EMAIL, lock)
    result = c.post(url, headers=h, json=payload).json
    assert result['coaching'] == [{'index':1, 'note':'Check'}]
    assert 'forged' not in calls[0] and 'Sentence number 1' in calls[0] and '1 errors in 3' in calls[0]
    assert c.post(url, headers=h, json=payload).json['cached']
    assert len(calls) == 1
    assert c.get('/ai/coach/profile', headers=h).json['reports'][0]['summary'] == result['summary']
    assert not coach_repository.history('other@example.test')
    redis.hset(f'user:{EMAIL}', 'explanation_language', 'ja')
    assert not c.post(url, headers=h, json=payload).json['cached']
    assert len(calls) == 2
    monkeypatch.setattr(summary, '_chat', lambda *args: (_ for _ in ()).throw(GenerationError('down')))
    assert c.post(url, headers=h, json={**payload,'answerId':'other'}).status_code == 503
    assert pg.execute("select count(*) as n from ai.report_leases").fetchone()['n'] == 0
    assert c.get('/ai/dictation-summary-quota', headers=h).json['used'] == 2
    pg.execute("update billing.ai_usage set units=100")
    assert c.post(url, headers=h, json=payload).json['cached']
    assert c.post(url, headers=h, json={**payload,'answerId':'different'}).status_code == 403


def test_trial_does_not_auto_spend(env, monkeypatch):
    c, h = env
    monkeypatch.setattr(summary, '_chat', lambda *args: pytest.fail('automatic trial called the model'))
    response = c.post(f'/ai/dictation-summary/{CH}/v1', headers=h,
                      json=dict(automatic=True, wrong=[dict(correct='hi', typed='by')]))
    assert response.status_code == 200 and response.json['quota']['used'] == 0


def test_joint_uses_one_existing_video_and_both_dimensions(ready, monkeypatch):
    c, h, version = ready
    chat = FakeChat()
    monkeypatch.setattr(semantic, '_chat', chat)
    url = f'/ai/semantic/{CH}/v1'
    def joint(index):
        return dict(index=index, retelling='a claim', measurement=event(index))
    body = dict(transcriptVersion=version, answers=[joint(i) for i in range(5)])
    r = c.post(url+'/joint', headers=h, json=body)
    assert r.status_code == 200, r.json
    assert len(chat.scoring_calls) == 1
    assert r.json['quota']['used'] == 1 and r.json['answers'][0]['pairedScore'] == 75
    assert r.json['seen'] == list(range(5))
    assert c.post(url+'/joint', headers=h, json=body).status_code == 400
    assert len(chat.scoring_calls) == 1
    first = c.get('/ai/coach/profile', headers=h).json['first']
    assert first['sentences'] == first['semantic']['count'] == 5
    assert first['semantic']['details'] == 67 and first['accuracy'] == 75
    assert c.post(url+'/summary', headers=h).json['summary']['status'] == 'ready'
    c.post(url+'/answers', headers=h, json=dict(index=1, retelling='corrected'))
    # The summary of the answers before stays readable, marked as out of date
    assert c.get(url,headers=h).json['summary']['scored'] == 0
    assert c.post(url+'/summary', headers=h).json['summary']['status'] == 'ready'
    assert c.get(url,headers=h).json['answers'][1]['pairedScore'] is None
    assert c.get(url+"?joint=1",headers=h).json["answers"][1]["pairedScore"] == 75
    assert c.get('/ai/semantic-quota',headers=h).json['used'] == 1


def test_pairs_sent_one_at_a_time_are_scored_together(ready, monkeypatch):
    c, h, version = ready
    chat = FakeChat()
    monkeypatch.setattr(semantic, '_chat', chat)
    url = f'/ai/semantic/{CH}/v1'
    for i in range(5):
        r = c.post(url+'/joint', headers=h, json=dict(transcriptVersion=version, answers=[
            dict(index=i, retelling='a claim', measurement=event(i))]))
        assert r.status_code == 200, r.json
        assert r.json['answers'][i]['pairedScore'] == 75
        assert len(chat.scoring_calls) == (1 if i == 4 else 0)
    assert r.json['quota']['used'] == 1
    # Mixed with a plain retelling, which carries no second score
    assert c.post(url+'/answers', headers=h, json=dict(index=6, retelling='another', transcriptVersion=version)).status_code == 200
    answers = {a['index']: a for a in c.get(url, headers=h).json['answers']}
    assert answers[0]['result'] and answers[6]['pairedScore'] is None


def test_joint_protects_exposure_and_recovers_failed_batch(ready, redis, monkeypatch):
    c, h, version = ready
    redis.hset(f'user:{EMAIL}', 'dictation_progress', json.dumps({f'{CH}:v1':{'userInput':{'4':'old'}}}))
    url = f'/ai/semantic/{CH}/v1'
    monkeypatch.setattr(semantic, '_chat', FakeChat(fail=True))
    assert c.get(url+'?joint=1',headers=h).json['seen'] == [4]
    def submit(index):
        return c.post(url+'/joint', headers=h, json=dict(transcriptVersion=version,
                      answers=[dict(index=index, retelling='one', measurement=event(index))]))
    assert submit(4).status_code == 400
    assert submit(5).json['quota']['used'] == 0
    chat = FakeChat()
    monkeypatch.setattr(semantic, '_chat', chat)
    for _ in range(2):
        r = c.post(url+'/joint', headers=h, json=dict(transcriptVersion=version, retry=True))
        assert r.json['answers'][0]['result'] and r.json['quota']['used'] == 1
    assert len(chat.scoring_calls) == 1


def test_reservation_and_claim_ownership(ready, pg):
    from insights import semantic_repository as repo
    c, headers, version = ready
    for video in ('v1', 'v2'):
        c.post(f'/ai/semantic/{CH}/{video}/answers', headers=headers, json=dict(index=0, retelling='test'))
    claimed = repo.claim_pending(EMAIL, CH, 'v1', 5)
    slot = repo.reserve(EMAIL, CH, 'v1', 1)
    assert slot and repo.reserve(EMAIL, CH, 'v2', 1) is None
    assert not repo.complete_batch(EMAIL, CH, 'v1', claimed, {}, slot)
    assert repo.reserve(EMAIL, CH, 'v2', 1)
    assert pg.execute("select count(*) as n from billing.ai_usage").fetchone()['n'] == 0


def test_summary_rejects_incomplete_semantics_and_caches_by_language(ready, monkeypatch, redis):
    c, headers, _ = ready
    url = f'/ai/semantic/{CH}/v1'
    chat = FakeChat(skip={2})
    monkeypatch.setattr(semantic, '_chat', chat)
    for index in range(5):
        c.post(url+'/answers', headers=headers, json={'index':index, 'retelling':'A guess'})
    assert c.post(url+'/summary', headers=headers).json['summary']['status'] == 'failed'
    assert len(chat.scoring_calls) == len(chat.calls)
    chat.skip = ()
    for lang in ['zh', 'ko', 'zh']:
        redis.hset(f'user:{EMAIL}','explanation_language',lang)
        assert c.post(url+'/summary',headers=headers).json['summary']['status'] == 'ready'
    assert len(chat.calls) - len(chat.scoring_calls) == 2
    archived = c.get('/ai/coach/profile',headers=headers).json['reports']
    assert len(archived) == 2 and all(r['mode'] == 'semantic' for r in archived)


def test_observed_differences_do_not_assert_mishearing():
    assert summary._wording("你把 increased 听成 decreased", "zh") == "你把 increased 写成 decreased"
    assert summary._wording("You misheard the number", "en") == "you wrote a different version of the number"
    assert summary._wording("漏聽", "zhTraditional") == "漏寫"


def test_background_report_reopen_and_i18n(ready, monkeypatch, redis):
    from insights import service
    c, h, version = ready
    queued = []
    monkeypatch.setattr(service, '_spawn', queued.append)
    monkeypatch.setattr(summary, '_chat', lambda *args: ({'summary':'Reviewed'}, {}))
    base = f'/ai/dictation-summary/{CH}/v1'
    data = dict(automatic=True, background=True, transcriptVersion=version, answered=3, accuracy=91,
                skills={}, wrong=[dict(typed='no', index=1, impact=True)])
    post = c.post(base,headers=h,json=data).json
    result = '/ai/coach/reports/' + post['pending']
    assert c.post(base,headers=h,json=data).json['pending'] == post['pending'] and len(queued)==1
    assert c.get(result,headers=h).json['pending'] and post['quota']['used'] == 0
    assert not coach_repository.status('someone else', post['pending'])
    queued.pop()()
    assert c.get(result,headers=h).json['summary'] == 'Reviewed'
    assert c.post(base,headers=h,json=data).json['quota']['used'] == 1 and not queued
    redis.hset(f'user:{EMAIL}', 'explanation_language', 'ja')
    ticket = c.post(base,headers=h,json=data).json['pending']
    assert ticket != post['pending']
    monkeypatch.setattr(summary, '_chat', lambda *args: ({'summary':''}, {}))
    queued.pop()()
    assert c.get('/ai/coach/reports/'+ticket,headers=h).status_code == 404
    assert c.get('/ai/dictation-summary-quota',headers=h).json['used'] == 1


def test_no_credit_for_reversing_the_only_point():
    result = semantic._result(dict(main_idea=0, details=3, accuracy=1, feedback="Opposite outcome",
                                   points=[dict(text="Unchanged fare", status="wrong")]))
    assert result['score'] == 0 and result['details'] == 0


def test_language_switched_mid_batch_has_one_actual_scoring_language(env, redis, pg, monkeypatch):
    c, h = env
    chat = FakeChat()
    monkeypatch.setattr(semantic, '_chat', chat)
    for index in range(5):
        if index == 3:
            redis.hset(f'user:{EMAIL}', 'explanation_language', 'ko')
        c.post(f'/ai/semantic/{CH}/v1/answers', headers=h, json=dict(index=index, retelling='sample'))
    assert len(chat.scoring_calls) == 1 and 'Korean' in chat.scoring_calls[0]['system']
    assert pg.execute("select distinct explanation_language from ai.semantic_answers").fetchall() == [
        {'explanation_language':'ko'}]
