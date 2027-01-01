"""Authenticated end-to-end contracts with real Postgres claims, mock Redis and synthetic responses."""
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from flask_jwt_extended import create_access_token

from conftest import set_plan
from content.difficulty import transcript_hash
from insights import generator, listening_reports as reports, listening_repository as store, semantic
from test_semantic_dictation import EMAIL, PAID, FakeChat, env as semantic_env

env = semantic_env
BASE = '/ai/listening-reports'


@pytest.fixture
def client_info(env, resource_redis, monkeypatch):
    calls = []

    def fake_chat(api_key, system, user, **kwargs):
        assert kwargs['retries'] == 0 and kwargs['max_tokens'] <= 850
        assert EMAIL not in user and 'fifty' not in user and 'video_id' not in user
        calls.append((system, user))
        return {'summary': '核对表达变化，关注数量。', 'tips': ['重放原句，写下金额。'],
                'notes': [{'key': e['key'], 'note': '不看字幕重放原句。'} for e in json.loads(user)['weak']]}, {}

    monkeypatch.setattr(generator, '_chat', fake_chat)
    monkeypatch.setattr(reports, '_spawn', lambda job: job())
    # Most tests want the report at once; test_a_report_waits_until_the_video_is_left covers the wait
    monkeypatch.setattr(reports, 'IDLE_MINUTES', 0)
    for lang in ('en', 'ja'):
        ch = 'ch-' + lang
        resource_redis.hset(f'channel:{ch}', mapping={'visibility':'public', 'language':lang, 'id':ch})
        for i in range(1, 17):
            vid = 'v' + str(i)
            lines = [dict(start=j, end=j+1, transcript=f'Ride {i} cost fifteen dollars on day {j}.') for j in range(20)]
            resource_redis.hset(f'video:{ch}:{vid}', mapping={
                'transcript': json.dumps(lines), 'visibility':'public', 'title':f'Video {i}',
                'difficulty':json.dumps({'grade':{'level':2}})})
    return *env, resource_redis, calls


def event(i, review=False):
    return {'index':i, 'review':review, 'id':str(uuid4()), 'score':100 if i or review else 78, 'units':8,
            'keys':['numbers'], 'errors':[] if i or review else ['numbers'], 'impact':not i,
            'details':{'words':8,'gap':0,'ok':8 if i or review else 7,'done':True,'plays':1,
                       'skills':{'numbers':[1 if i or review else 0,1]},'causes':[] if i or review else ['sound']},
            'wrongWords':[] if i or review else [{'word':'fifteen','typed':'fifty'}, {'word':'invented'}]}


def record(info, number, indices=range(10), lang='en', review=False):
    client, headers, resources, _ = info
    ch, vid = f'ch-{lang}', f'v{number}'
    version = transcript_hash(resources.hget(f'video:{ch}:{vid}', 'transcript'))
    response = client.post(f'/ai/coach/attempts/{ch}/{vid}', headers=headers, json={
        'events':[event(i,review) for i in indices], 'transcriptVersion':version})
    assert response.status_code == 200, response.json
    return response.json


def seed(info, count=5, lang='en'):
    for n in range(1, count+1):
        record(info,n,lang=lang)


def test_auto_gate_one_trial_globally_upgrade_and_no_single_video_debit(client_info, pg, redis):
    c,h,_,calls = client_info
    seed(client_info,4)
    record(client_info,5,range(4))
    record(client_info,5,range(4,10),review=True)
    record(client_info,6,range(4))
    assert not calls
    assert c.get(BASE,headers=h).json['languages'][0]['videos'] == 4
    seed(client_info,2,'ja')
    record(client_info,5,range(4,9))
    assert not calls
    assert record(client_info,5,[9])['reportPending']
    assert len(calls) == 1
    data = c.get(BASE, headers=h).json
    assert data['trialUsed'] and not data['full'] and len(data['history']) == 1
    row = data['history'][0]
    assert row['milestone'] == 5 and row['trial'] and row['unread']
    assert c.get(BASE+'/badge',headers=h).json == {'pending':False,'unread':True}
    url = BASE + '/' + str(row['id'])
    report = c.get(url, headers=h).json['content']
    assert report['videos'] == 5 and report['sentences'] == 50 and report['ai'] is True
    assert len(report['plan']) == 7 and report['words'][0]['word'] == 'fifteen'
    assert all(w['word'] != 'invented' for w in report['words'])
    assert c.post(url+'/read',headers=h).status_code == 200
    assert not c.get(BASE+'/badge',headers=h).json['unread']
    for i in range(6,11):
        record(client_info,i)
    for i in range(3,6):
        record(client_info,i,lang='ja')
    assert len(c.get(BASE,headers=h).json['history']) == len(calls) == 1
    assert c.get(BASE+'/trend?language=en',headers=h).status_code == 403
    set_plan(PAID,EMAIL)
    redis.hset(f'user:{EMAIL}','explanation_language','zhTraditional')
    data = c.get(BASE,headers=h).json
    assert data['full'] and len(calls) == 3
    assert {(r['language'],r['milestone']) for r in data['history']} == {('en',5),('ja',5),('en',10)}
    assert c.get(url,headers=h).json['content'] == report
    assert c.get(BASE+'/trend?language=en&level=2&days=7',headers=h).json['points'][0]['sentences'] == 100
    assert pg.execute("select count(*) as n from billing.ai_usage").fetchone()['n'] == 0
    assert c.get(BASE+'/trend?language=en&days=60',headers=h).status_code == 400


def test_report_scope_and_evidence_ownership(client_info, resource_redis):
    c,h,_,_ = client_info
    seed(client_info)
    url = BASE + '/' + str(c.get(BASE, headers=h).json['history'][0]['id'])
    assert c.get(BASE).status_code == 401
    with c.application.app_context():
        other={'Authorization':'Bearer '+create_access_token(identity='elsewhere@invalid.test')}
    for method, suffix, payload in [('get','',{}), ('post','/read',{}),
                                    ('post','/clips',{'day':1}),('post','/complete',{'day':1})]:
        assert getattr(c,method)(url+suffix,headers=other,json=payload).status_code == 404
    assert not c.get(BASE,headers=other).json['history']
    assert c.get(BASE+'/badge',headers=other).json == {'pending':False,'unread':False}
    evidence = c.get(url,headers=h).json['content']['focus'][0]['evidence'][0]
    def play(**fields):
        return c.post(url+'/clips',headers=h,json=fields)
    assert len(play(word='fifteen').json['items']) == 5
    assert play(evidence=evidence).json['items'][0]['index'] == evidence['index']
    assert play(evidence={**evidence,'index':18}).status_code == 400
    for bad in [dict(skill='unused'),dict(day=8),dict(day=True),dict(day=3,word='x'),dict(word='no')]:
        assert play(**bad).status_code == 400
    resource_redis.hset(f"video:ch-en:{evidence['videoId']}", 'visibility','private')
    assert play(evidence=evidence).json['items'] == []


def test_day_requires_actual_attempts_and_stays_complete(client_info):
    c,h,_,calls = client_info
    seed(client_info)
    url = BASE + '/' + str(c.get(BASE,headers=h).json['history'][0]['id'])
    def done():
        return c.post(url+'/complete',headers=h,json={'day':1})
    assert done().status_code == 409
    clips=c.post(url+'/clips',headers=h,json={'day':1}).json['items']
    assert len(clips)>=2
    assert done().status_code==409
    for clip in clips:
        record(client_info,int(clip['videoId'][1:]),[clip['index']],review=True)
    assert done().json['completedDays']==[1] and done().json['completedDays']==[1]
    assert c.get(url,headers=h).json['completedDays']==[1]
    transfer=c.post(url+'/clips',headers=h,json={'day':3}).json['items']
    assert transfer[0]['fresh'] and transfer[0]['index']>=10
    assert len(calls)==1


def test_every_new_block_of_five_and_repeat_events(client_info,redis):
    c,h,_,calls=client_info
    set_plan(PAID,EMAIL)
    seed(client_info)
    for i in range(6,16):
        record(client_info,i,range(5))
        assert len(calls)==i//5
    seed(client_info,5)
    assert len(calls)==3
    data=c.get(BASE,headers=h).json
    assert [x['milestone'] for x in data['history']]==[15,10,5]
    assert data['languages'][0]['next']==20
    redis.hset(f'user:{EMAIL}','explanation_language','ko')
    assert len(c.get(BASE,headers=h).json['history'])==len(calls)==3


def test_joint_can_be_the_last_qualifying_video(client_info,monkeypatch):
    c,h,r,calls=client_info
    set_plan(PAID,EMAIL)
    seed(client_info,4)
    record(client_info,1,range(10,15))
    monkeypatch.setattr(semantic,'_chat',FakeChat())
    res = c.post('/ai/semantic/ch-en/v5/joint',headers=h,json={
        'transcriptVersion':transcript_hash(r.hget('video:ch-en:v5','transcript')),
        'answers':[dict(index=i,retelling='an answer',measurement=event(i)) for i in range(5)]})
    assert res.status_code==200 and res.json['reportPending'] and len(calls)==1
    assert c.get(BASE,headers=h).json['history'][0]['milestone']==5


def test_atomic_trial_claim_with_two_languages(client_info):
    def claim(lang):
        return store.reserve(EMAIL,lang,5,True,'en',[])
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(claim, ['en','ja']))
    assert sum(bool(row) for row in results)==1
    winner=next(row for row in results if row)
    store.finish(winner,None)
    # The winner is nondeterministic. It remains in its own retry cooldown,
    # but a job which never produced a report must free the account-wide slot.
    assert claim(winner['language']) is None
    assert claim('ja' if winner['language'] == 'en' else 'en')


def _opened(redis, *videos):
    redis.hset(f'user:{EMAIL}', 'quota', json.dumps({'history': list(videos)}))


def test_five_free_videos_in_several_languages_are_enough_for_the_report(client_info, redis):
    client, headers, _, calls = client_info
    progress = lambda number, lang='en': client.get(f'/ai/listening-reports/progress/ch-{lang}/v{number}', headers=headers).json
    _opened(redis, 'ch-en:v1', 'ch-en:v2', 'ch-en:v3', 'ch-ja:v1')
    for number in (1, 2, 3):
        record(client_info, number, range(20))
    # A fifth video could still be in either language
    assert progress(1)['next'] == 5 and not calls
    _opened(redis, 'ch-en:v1', 'ch-en:v2', 'ch-en:v3', 'ch-ja:v1', 'ch-ja:v2')
    assert progress(1)['next'] == 3 and progress(1, 'ja')['next'] == 5
    record(client_info, 1, range(20), 'ja')
    client.get('/ai/listening-reports/badge?left=1', headers=headers)
    data = client.get(BASE, headers=headers).json
    assert data['trialUsed'] and [(r['language'], r['milestone']) for r in data['history']] == [('en', 3)] and len(calls) == 1
    # Only the one
    record(client_info, 2, range(20), 'ja')
    assert len(client.get(BASE, headers=headers).json['history']) == 1


def test_four_free_videos_of_one_language_all_count(client_info, redis):
    client, headers, _, calls = client_info
    _opened(redis, *(f'ch-en:v{i}' for i in range(1, 5)), 'ch-ja:v1')
    for number in (1, 2, 3):
        record(client_info, number, range(20))
    client.get(BASE, headers=headers)
    assert not calls
    record(client_info, 4, range(20))
    client.get(BASE, headers=headers)
    assert client.get(BASE, headers=headers).json['history'][0]['milestone'] == 4


def test_no_model_on_refresh_or_pending(client_info,monkeypatch):
    c,h,_,calls=client_info
    jobs=[]
    monkeypatch.setattr(reports,'_spawn', jobs.append)
    seed(client_info)
    assert len(jobs)==1 and not calls
    for _ in range(3):
        assert c.get(BASE,headers=h).json['pending']==['en']
        assert c.get(BASE+'/badge',headers=h).json['pending']
    jobs[0]()
    assert len(calls)==1 and c.get(BASE,headers=h).json['history'][0]['trial']


def test_first_at_seven_then_twelve_and_no_early_generation(client_info):
    c,h,_,calls=client_info
    set_plan(PAID,EMAIL)
    for n in range(1,7):
        record(client_info,n,range(7))
    assert not calls and c.get(BASE,headers=h).json['languages'][0]['sentences']==42
    record(client_info,7,range(8))
    data=c.get(BASE,headers=h).json
    assert data['history'][0]['milestone']==7 and data['languages'][0]['next']==12
    first=c.get(BASE+'/'+str(data['history'][0]['id']),headers=h).json['content']
    assert first['sentences']==50 and first['videos']==7
    for n in range(8,12):
        record(client_info,n,range(5))
    assert len(calls)==1
    record(client_info,12,range(5))
    assert len(calls)==2
    assert c.get(BASE,headers=h).json['languages'][0]['next']==17


def test_stale_lease_recovers_without_buying_a_second_completion(client_info,monkeypatch,pg):
    c,h,_,calls=client_info
    queued=[]
    monkeypatch.setattr(reports,'_spawn',queued.append)
    seed(client_info)
    assert len(queued)==1
    pg.execute("update ai.listening_reports set claimed_at=now()-interval '6 minutes'")
    assert c.get(BASE+'/badge',headers=h).json['pending']
    assert len(queued)==2
    queued.pop()()
    assert not calls
    queued.pop()()
    assert not calls
    info=c.get(BASE,headers=h).json
    assert len(info['history'])==1 and info['failed']==['en']
    assert info['trialUsed'] and info['retryAfterSeconds']['en']>0
    assert c.post(BASE+'/retry',headers=h,json={'language':'en'}).status_code==429
    report_id=info['history'][0]['id']
    assert c.get(BASE+'/'+str(report_id),headers=h).json['content']['ai'] is False
    pg.execute("update ai.listening_reports set claimed_at=now()-interval '2 minutes'")
    assert c.post(BASE+'/retry',headers=h,json={'language':'en'}).status_code==200
    queued.pop()()
    assert c.get(BASE+'/'+str(report_id),headers=h).json['content']['ai'] is True
    assert c.post(BASE+'/retry',headers=h,json={'language':'en'}).status_code==409
    assert len(c.get(BASE,headers=h).json['history'])==1


def test_overdue_final_claim_does_not_block_new_milestone(client_info,pg):
    c,h,_,calls=client_info
    seed(client_info)
    pg.execute("""update ai.listening_reports set state='pending',content=null,created_at=null,
                  claimed_at=now()-interval '6 minutes',attempts=3""")
    data=c.get(BASE,headers=h).json
    assert not data['trialUsed'] and data['exhausted']==['en']
    assert c.post(BASE+'/retry',headers=h,json={'language':'en'}).status_code==429
    for n in range(6,11):
        record(client_info,n,range(5))
    data=c.get(BASE,headers=h).json
    assert len(calls)==2 and data['trialUsed'] and data['history'][0]['milestone']==10
    assert data['exhausted']==[]


def test_global_budget_and_failed_output_never_call_on_refresh(client_info,monkeypatch,pg):
    c,h,_,calls=client_info
    monkeypatch.setattr(store,'HOURLY_LIMIT',0)
    seed(client_info)
    data=c.get(BASE,headers=h).json
    assert data['failed']==['en'] and data['trialUsed']
    assert len(data['history'])==1
    for _ in range(3):
        assert not c.get(BASE+'/badge',headers=h).json['pending']
    assert not calls
    assert not c.get(BASE+'/'+str(data['history'][0]['id']),headers=h).json['content']['ai']
    assert pg.execute('select count(*) as n from billing.ai_usage').fetchone()['n']==0


def test_repeated_id_does_not_increment_valid_video_progress(client_info,pg):
    c,h,r,calls=client_info
    version=transcript_hash(r.hget('video:ch-en:v1','transcript'))
    batch=[event(i) for i in range(10)]
    for _ in range(3):
        res=c.post('/ai/coach/attempts/ch-en/v1',headers=h,json={'events':batch,'transcriptVersion':version})
        assert res.status_code==200
    assert c.get(BASE,headers=h).json['languages'][0]['sentences']==10
    assert pg.execute('select count(*) as n from ai.coach_attempts').fetchone()['n']==10
    assert not calls


def test_multiple_channels_one_video_and_version_do_not_grant_multiple_qualifications(client_info):
    c,h,r,calls=client_info
    seed(client_info,4)
    raw = r.hget('video:ch-en:v1','transcript')
    r.hset('channel:copy',mapping=dict(id='copy',visibility='public',language='en'))
    r.hset('video:copy:v1',mapping=dict(visibility='public',transcript=raw,video_id='v1'))
    assert c.post('/ai/coach/attempts/copy/v1',headers=h,
                  json=dict(transcriptVersion=transcript_hash(raw),events=[event(i) for i in range(10)])).status_code==200
    assert c.get(BASE,headers=h).json['languages'][0]['videos']==4
    assert not calls


def test_joint_timing_keeps_the_last_batch_and_does_not_count_it_twice(client_info,monkeypatch,pg):
    from insights import semantic_service
    c,h,r,_=client_info
    set_plan(PAID,EMAIL)
    seed(client_info,4)
    record(client_info,1,range(10,15))
    monkeypatch.setattr(semantic,'_chat',FakeChat())
    grades,stages=[],[]
    monkeypatch.setattr(semantic_service,'_spawn',grades.append)
    monkeypatch.setattr(reports,'_spawn',stages.append)
    r1=c.post('/ai/semantic/ch-en/v5/joint',headers=h,json={
        'transcriptVersion':transcript_hash(r.hget('video:ch-en:v5','transcript')),
        'answers':[dict(index=i,retelling='a test',measurement=event(i)) for i in range(5)]})
    assert r1.status_code==200 and len(stages)==len(grades)==1
    job=pg.execute('select * from ai.listening_reports').fetchone()
    assert store.waiting_for_pairs(job)
    grades[0]()
    stages[0]()
    assert not store.waiting_for_pairs(job)
    report=c.get(BASE+'/'+str(job['id']),headers=h).json['content']
    assert report['semanticCount']==5
    pg.execute("update ai.coach_attempts set recorded_at=now()-interval '5 minutes' where mode='semantic'")
    assert sum(a['mode']=='semantic' for a in store.measurements(job))==5


def test_limited_rule_fallback_does_not_consume_remote_budget(client_info,monkeypatch,pg):
    c,h,_,calls=client_info
    set_plan(PAID, EMAIL)
    monkeypatch.setattr(store,'HOURLY_LIMIT',1)
    seed(client_info,10)
    assert len(calls)==1
    assert pg.execute("select sum(cardinality(model_calls)) as n from ai.listening_reports").fetchone()['n']==1
    pg.execute("""update ai.listening_reports set claimed_at=now()-interval '4 minutes',
                  model_calls=array[now()-interval '61 minutes'] where state='ready'""")
    seed(client_info,5,'ja')
    assert len(calls)==2
    assert len(c.get(BASE,headers=h).json['history'])==3


def test_fallback_cannot_claim_free_reports_in_other_languages(client_info,monkeypatch):
    c,h,_,calls=client_info
    monkeypatch.delenv('DEEPSEEK_API_KEY',raising=False)
    seed(client_info,5)
    seed(client_info,5,'ja')
    data=c.get(BASE, headers=h).json
    assert not calls
    assert data['trialUsed'] and len(data['history'])==1
    assert data['history'][0]['language']=='en'
    assert data['failed']==['en']


@pytest.mark.parametrize('comment', ['bad', 'down'])
def test_a_report_without_a_cleared_comment_keeps_the_measured_feedback(client_info, sift, monkeypatch, comment):
    from insights import listening_analysis as analysis, moderation
    checked = []
    original = moderation.screen_output

    def screen_output(email, kind, items, reference):
        checked.append(kind)
        return original(email, kind, [comment], reference)
    monkeypatch.setattr(moderation, 'screen_output', screen_output)
    monkeypatch.setattr(analysis.generator, '_chat', lambda *a, **k: (
        {'summary': '关注数量。', 'tips': ['重放原句。'],
         'notes': [{'key': e['key'], 'note': '再听一遍。'} for e in json.loads(a[2])['weak']]}, {}))
    seed(client_info)
    client, headers, *_ = client_info
    report_id = client.get(BASE, headers=headers).json['history'][0]['id']
    content = client.get(f'{BASE}/{report_id}', headers=headers).json['content']
    assert checked == ['listening_report'] and content['ai'] is False and '关注数量' not in str(content)


def test_a_report_waits_until_the_video_is_left(client_info, monkeypatch, pg):
    c, h, _, calls = client_info
    monkeypatch.setattr(reports, 'IDLE_MINUTES', 10)
    seed(client_info)
    assert not calls and c.get(BASE + '/badge', headers=h).json == {'pending': False, 'unread': False}
    record(client_info, 5, range(10, 14))
    assert c.get(BASE + '/badge?left=1', headers=h).json['pending'] and len(calls) == 1
    row = c.get(BASE, headers=h).json['history'][0]
    # Everything written before leaving is in it, not only the first lines of the last video
    assert row['sampleCount'] == 54


@pytest.mark.parametrize('ending', ['pause', 'finish', 'page'])
def test_a_pause_the_last_line_or_the_reports_page_also_ends_the_wait(client_info, monkeypatch, pg, ending):
    c, h, _, calls = client_info
    monkeypatch.setattr(reports, 'IDLE_MINUTES', 10)
    seed(client_info)
    if ending == 'pause':
        pg.execute("update ai.coach_attempts set recorded_at=recorded_at-interval '11 minutes'")
        c.get(BASE + '/badge', headers=h)
    elif ending == 'finish':
        assert record(client_info, 5, range(10, 20))['reportPending']
    else:
        c.get(BASE, headers=h)
    assert len(calls) == 1


def test_unfinished_answers_do_not_count_towards_the_first_report(client_info):
    c, h, r, calls = client_info
    seed(client_info, 4)
    version = transcript_hash(r.hget('video:ch-en:v5', 'transcript'))
    events = [event(i) for i in range(10)]
    events[3]['details'].update(gap=6, ok=1, done=False, causes=['gap'])
    c.post('/ai/coach/attempts/ch-en/v5', headers=h, json={'events': events, 'transcriptVersion': version})
    row = c.get(BASE, headers=h).json['languages'][0]
    assert not calls and (row['videos'], row['sentences'], row['complete']) == (5, 50, 49)
    record(client_info, 5, [10])
    assert len(calls) == 1


def test_the_days_of_a_plan_do_not_repeat_sentences(client_info, monkeypatch, pg):
    c, h, _, _ = client_info
    set_plan(PAID, EMAIL)

    def wrong(i, review=False):
        return {**made(i, review), 'score': 60 + i, 'errors': ['numbers'],
                'details': {'words': 8, 'gap': 0, 'ok': 7, 'done': True, 'skills': {'numbers': [0, 1]}, 'causes': ['sound']}}
    made = event
    monkeypatch.setitem(globals(), 'event', wrong)
    seed(client_info)
    url = BASE + '/' + str(c.get(BASE, headers=h).json['history'][0]['id'])
    plan = c.get(url, headers=h).json['content']['plan']

    def day(n):
        return [(i['videoId'], i['index']) for i in c.post(url + '/clips', headers=h, json={'day': n}).json['items']]
    review = [step['day'] for step in plan if step['kind'] in ('review', 'mixed')]
    assert len(review) == 4 and plan[0]['cause'] == 'sound'
    picked = {n: day(n) for n in reversed(review)}
    lines = [line for found in picked.values() for line in found]
    assert len(lines) == len(set(lines)) == sum(step['minutes'] for step in plan if step['day'] in review)
    # Each day visits several videos, and opening it again gives the same sentences
    assert all(len({video for video, _ in found}) == 5 for found in picked.values())
    assert {n: day(n) for n in review} == picked
    fresh = {step['day']: day(step['day']) for step in plan if step['day'] not in review}
    unseen = [line for found in fresh.values() for line in found]
    assert len(unseen) == len(set(unseen)) and not set(unseen) & set(lines)
    assert all(len({video for video, _ in found}) == 5 for found in fresh.values())


def test_a_type_of_difference_can_be_practised_on_its_own(client_info):
    c, h, _, _ = client_info
    seed(client_info)
    url = BASE + '/' + str(c.get(BASE, headers=h).json['history'][0]['id'])
    cause = c.get(url, headers=h).json['content']['diagnosis']['causes'][0]
    assert cause['key'] == 'sound' and cause['sentences'] == 5
    items = c.post(url + '/clips', headers=h, json={'cause': 'sound', 'view': 'words'}).json['items']
    assert len(items) == 5 and {i['index'] for i in items} == {0}
    assert c.post(url + '/clips', headers=h, json={'evidence': cause['evidence'][0]}).json['items']
    for bad in ({'cause': 'gap'}, {'cause': 'sound', 'day': 1}, {'cause': 'sound', 'mode': 'semantic'}):
        assert c.post(url + '/clips', headers=h, json=bad).status_code == 400


def test_a_second_listen_is_stored_apart(client_info, pg):
    c, h, r, _ = client_info
    version = transcript_hash(r.hget('video:ch-en:v1', 'transcript'))
    first, second = event(0), event(0)
    second['details'].update(second=True, plays=250, rate=0.75)
    for e in (first, second):
        assert c.post('/ai/coach/attempts/ch-en/v1', headers=h,
                      json={'events': [e], 'transcriptVersion': version}).status_code == 200
    rows = pg.execute('select first_try,details from ai.coach_attempts order by recorded_at').fetchall()
    assert [r['first_try'] for r in rows] == [True, False]
    assert rows[1]['details'] | {'second': True, 'plays': 99, 'rate': 0.75} == rows[1]['details']
    set_plan(PAID, EMAIL)
    profile = c.get('/ai/coach/profile', headers=h).json
    assert profile['first']['sentences'] == 1 and profile['review']['sentences'] == 0
    assert c.get(BASE + '/trend?language=en', headers=h).json['points'][0]['review'] is None


@pytest.mark.parametrize('change', [{'words': 0}, {'gap': 9}, {'ok': 9}, {'done': 1}, {'skills': {'numbers': [2, 1]}},
                                    {'skills': {'invented': [1, 1]}}, {'causes': 'sound'}])
def test_counts_that_do_not_add_up_are_dropped_and_the_score_kept(client_info, pg, change):
    c, h, r, _ = client_info
    version = transcript_hash(r.hget('video:ch-en:v1', 'transcript'))
    e = event(0)
    e['details'].update(change)
    assert c.post('/ai/coach/attempts/ch-en/v1', headers=h, json={'events': [e], 'transcriptVersion': version}).status_code == 200
    assert pg.execute('select score,details from ai.coach_attempts').fetchone() == {'score': 78, 'details': None}


def test_progress_is_shown_without_setting_off_a_report(client_info, monkeypatch):
    c, h, _, calls = client_info
    monkeypatch.setattr(reports, 'IDLE_MINUTES', 10)
    seed(client_info, 4)
    record(client_info, 5, range(3))
    url = BASE + '/progress/ch-en/v5'
    data = c.get(url, headers=h).json
    assert data == dict(language='en', videos=4, next=5, first=True, complete=40, minSentences=50, minPerVideo=5,
                        here=3, locked=False)
    record(client_info, 5, range(3, 10))
    data = c.get(url, headers=h).json
    assert (data['videos'], data['complete'], data['here']) == (5, 50, 10) and not calls
    c.get(BASE, headers=h)
    data = c.get(url, headers=h).json
    assert len(calls) == 1 and data['locked'] and not data['first'] and data['next'] == 10
    assert c.get(BASE + '/progress/unknown/v1', headers=h).status_code == 404
    assert c.get(url).status_code == 401
    assert c.get(BASE, headers=h).json['stages'] == {'early': 50, 'full': 150}


def test_admin_totals_follow_second_listens_and_finished_drills(client_info, pg):
    from admin import stats_service
    c, h, r, _ = client_info
    seed(client_info)
    version = transcript_hash(r.hget('video:ch-en:v1', 'transcript'))
    again = event(0)
    again.update(score=100, errors=[])
    again['details'].update(second=True, causes=[], ok=8, skills={'numbers': [1, 1]})
    c.post('/ai/coach/attempts/ch-en/v1', headers=h, json={'events': [again], 'transcriptVersion': version})
    url = BASE + '/' + str(c.get(BASE, headers=h).json['history'][0]['id'])
    # Five sentences of the ten in each video had it before; finish the day on it, then answer ten more lines
    pg.execute("update ai.listening_reports set content=jsonb_set(content,'{views,words,plan,0,cause}','\"sound\"')")
    clips = c.post(url + '/clips', headers=h, json={'day': 1}).json['items']
    for clip in clips:
        record(client_info, int(clip['videoId'][1:]), [clip['index']], review=True)
    assert c.post(url + '/complete', headers=h, json={'day': 1}).status_code == 200
    record(client_info, 6, range(1, 11))
    data = stats_service.listening_analytics()
    week = data['weeks'][0]
    assert (week['learners'], week['answers'], week['seconds'], week['solved'], week['improved']) == (1, 60, 1, 1, 0)
    assert week['secondLearners'] == 1 and week['plays'] == 1.0 and week['unfinished'] == 0
    assert data['drills'] == [dict(cause='sound', learners=1, before=50, beforeWith=5, after=10, afterWith=0)]
    assert data['reports'] == [{'stage': 'early', 'reports': 1, 'withAi': 1}]
    assert EMAIL not in json.dumps(data)


def test_level_and_counter_follow_every_qualifying_video(client_info, pg):
    """Neither needs a new report, and the counter needs no open video."""
    c, h, _, _ = client_info
    fresh = c.get(BASE + '/progress', headers=h).json
    assert (fresh['videos'], fresh['next'], fresh['first'], fresh['locked']) == (0, 5, True, False)
    seed(client_info, 2)
    assert c.get(BASE, headers=h).json['languages'][0]['level'] is None
    seed(client_info, 6)
    set_plan(PAID, EMAIL)
    row = c.get(BASE, headers=h).json['languages'][0]
    assert row['level']['videos'] == 6 and row['level']['level'] == 2
    assert row['level']['low'] <= row['level']['score'] <= row['level']['high']
    record(client_info, 7)
    assert c.get(BASE, headers=h).json['languages'][0]['level']['videos'] == 7
    record(client_info, 1, lang='ja')
    assert c.get(BASE + '/progress', headers=h).json['language'] == 'ja'
    record(client_info, 8)
    counter = c.get(BASE + '/progress', headers=h).json
    assert (counter['language'], counter['videos'], counter['first'], counter['here']) == ('en', 8, False, 0)
    assert c.get(BASE + '/progress').status_code == 401


def test_a_later_report_compares_its_weak_spots_with_the_last_one(client_info, pg):
    c, h, _, _ = client_info
    set_plan(PAID, EMAIL)
    seed(client_info, 5)
    seed(client_info, 10)
    history = c.get(BASE, headers=h).json['history']
    first, second = (c.get(f"{BASE}/{row['id']}", headers=h).json['content'] for row in reversed(history))
    assert first['improved'] == [] and 'since' not in first['focus'][0]
    assert second['focus'][0]['since'] == 'still' and second['change'] is not None
    pair = second['diagnosis']['causes'][0]['pairs'][0]
    assert (pair['word'], pair['typed']) == ('fifteen', 'fifty')
    url = f"{BASE}/{history[0]['id']}/clips"
    assert c.post(url, headers=h, json={'evidence': pair}).json['items'][0]['videoId'] == pair['videoId']
