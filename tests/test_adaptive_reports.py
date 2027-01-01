"""Real Redis/Postgres contracts for the historical, meaning-only and mixed report paths."""

import json
from uuid import uuid4

from flask_jwt_extended import create_access_token
from psycopg.types.json import Jsonb
import pytest

from conftest import set_plan
from content import transcript_versions
from content.difficulty import transcript_hash
from insights import listening_history, semantic, semantic_review, coach_repository
from test_listening_reports import BASE, EMAIL, PAID, client_info as info_fixture, env as original_env, record
from test_semantic_dictation import FakeChat

env = original_env
client_info = info_fixture


@pytest.fixture
def demo(client_info, monkeypatch):
    monkeypatch.setattr(listening_history, '_spawn', lambda work: work())
    monkeypatch.setattr(semantic_review, '_spawn', lambda work: work())
    return client_info


def legacy(redis, resources, counts, lang='en'):
    progress = {}
    for i, n in enumerate(counts, 1):
        raw = resources.hget(f'video:ch-{lang}:v{i}', 'transcript')
        answers = {
            str(j): line['transcript'].replace('fifteen', 'fifty') for j, line in enumerate(json.loads(raw)[:n])
        }
        progress[f'ch-{lang}:v{i}'] = dict(
            userInput=answers, overallCompletion=99, currentTime=1715383348000 + i * 86400000
        )
    redis.hset('user:' + EMAIL, 'dictation_progress', json.dumps(progress))
    return progress


def scored(pg, resources, n=5, size=10, lang='en', changed=False):
    for i in range(1, n + 1):
        channel, video = 'ch-' + lang, 'v' + str(i)
        raw = resources.hget(f'video:{channel}:{video}', 'transcript')
        pg.execute(
            """insert into ai.semantic_sessions(email,channel_id,video_id,transcript_hash,charged)
                      values(%s,%s,%s,%s,true)""",
            (EMAIL, channel, video, transcript_hash(raw)),
        )
        for j, line in enumerate(json.loads(raw)[:size]):
            grade = {
                'score': 70,
                'main_idea': 3,
                'details': 0,
                'accuracy': 3,
                'feedback': '缺少金额',
                'points': [
                    {'text': '出行', 'status': 'covered'},
                    {'text': '金额 fifteen', 'status': 'missed', 'cue': 'fifteen', 'category': 'numbers'},
                ],
            }
            pg.execute(
                """insert into ai.semantic_answers
                       (email,channel_id,video_id,sentence_index,original,retelling,attempts,result,explanation_language)
                       values(%s,%s,%s,%s,%s,%s,2,%s,'zh')""",
                (
                    EMAIL,
                    channel,
                    video,
                    j,
                    'changed' if changed else line['transcript'],
                    '只提到出行',
                    Jsonb(grade),
                ),
            )


def current(demo):
    c, h, _, _ = demo
    data = c.get(BASE, headers=h)
    assert data.status_code == 200, data.json
    assert len(data.json['history']) == 1, data.json
    path = BASE + '/' + str(data.json['history'][0]['id'])
    detail = c.get(path, headers=h)
    assert detail.status_code == 200
    return data.json, path, detail.json['content']


def test_legacy_import_is_exact_idempotent_and_not_a_first_attempt(demo, redis, pg):
    c, h, r, calls = demo
    original = legacy(redis, r, [10] * 6)
    data, url, content = current(demo)
    assert len(calls) == 1 and data['trialUsed']
    assert content['sampleCount'] == content['sourceCounts']['savedWords'] == 60
    assert content['mode'] == 'words' and content['accuracy'] < 100
    assert content['sourceCounts']['firstWords'] == 0 and content['trends'] == []
    assert content['words'][0]['word'] == 'fifteen'
    assert content['words'][0]['evidence'][0]['typed'] == 'fifty'
    assert data['languages'][0]['next'] == 11
    assert json.loads(redis.hget('user:' + EMAIL, 'dictation_progress')) == original
    for _ in range(3):
        assert c.get(BASE + '/badge', headers=h).json['unread']
        assert current(demo)[1] == url
    assert len(calls) == 1
    assert pg.execute('select count(*) n from ai.coach_attempts').fetchone()['n'] == 0
    assert pg.execute('select count(*) n from ai.listening_saved').fetchone()['n'] == 60
    assert pg.execute('select count(*) n from billing.ai_usage').fetchone()['n'] == 0


def test_partial_legacy_and_new_answers_only_add_missing_coverage(demo, redis):
    c, h, r, calls = demo
    legacy(redis, r, [10] * 4)
    row = c.get(BASE, headers=h).json['languages'][0]
    assert (row['videos'], row['sentences'], row['saved']) == (4, 40, 40)
    record(demo, 1)
    assert not calls and c.get(BASE, headers=h).json['languages'][0]['sentences'] == 40
    record(demo, 5)
    _, _, content = current(demo)
    assert content['sampleCount'] == 50 and content['sourceCounts']['firstWords'] == 20
    assert content['sourceCounts']['savedWords'] == 30


def test_empty_malformed_private_and_unmatched_records_are_not_credited(demo, redis, pg):
    c, h, r, calls = demo
    progress = legacy(redis, r, [10] * 7)
    progress['ch-en:v1']['transcriptVersion'] = 'not-an-edition'
    progress['ch-en:v2']['userInput'] = {'1': '   ', '-1': 'bad', 'x': 'ignored'}
    progress['ch-en:v3']['userInput']['100000'] = 'out of range'
    progress['ch-en:v4']['userInput'] = ''
    progress['ch-en:v5']['userInput'] = json.dumps(progress['ch-en:v5']['userInput'])
    r.hset('video:ch-en:v6', 'visibility', 'private')
    redis.hset('user:' + EMAIL, 'dictation_progress', json.dumps(progress))
    scored(pg, r, n=5, lang='ja', changed=True)
    data = c.get(BASE, headers=h).json
    assert len(data['languages']) == 1 and data['languages'][0]['videos'] == 2
    assert data['languages'][0]['sentences'] == 20 and not data['trialUsed'] and not calls


def test_archived_edition_is_used_and_not_rebound(demo, redis):
    _, _, r, _ = demo
    legacy(redis, r, [10] * 5)
    old = r.hget('video:ch-en:v1', 'transcript')
    transcript_versions.publish('ch-en', 'v1', json.dumps(json.loads(old)[:2]), previous=old, source='fixture')
    _, _, content = current(demo)
    assert content['sampleCount'] == 50
    assert not r.exists(transcript_versions.keys('ch-en', 'v1')[1])


def test_semantic_only_historical_report_and_preliminary_gate(demo, pg):
    c, h, r, calls = demo
    scored(pg, r, n=2)
    data = c.get(BASE, headers=h).json
    assert not data['trialUsed'] and not calls and data['history'] == []
    row = data['languages'][0]
    assert row['semanticEligible'] == 20 and row['semanticVideos'] == 2
    preview = row['preliminary']
    assert preview['mode'] == 'semantic' and preview['preliminary'] and not preview['ai']
    assert not preview['plan'] and len(preview['focus']) <= 1
    assert row['accuracy'] is None
    assert not c.get(BASE + '/badge', headers=h).json['unread']


def test_saved_meaning_and_word_overlap_is_one_line_not_a_blind_pair(demo, redis, pg):
    _, _, r, calls = demo
    legacy(redis, r, [10] * 5)
    scored(pg, r)
    _, _, content = current(demo)
    assert content['sampleCount'] == 50 and content['sentences'] == content['semanticCount'] == 50
    assert content['sourceCounts']['savedSemantic'] == 50 and content['semantic']['points']['missed'] == 50
    assert content['joint']['count'] == 0 and content['mode'] == 'combined'
    assert set(content['views']) == {'semantic', 'words', 'combined'} and len(calls) == 1


def test_semantic_only_live_generates_after_successful_scoring(demo, monkeypatch):
    c, h, _, calls = demo
    set_plan(PAID, EMAIL)
    chat = FakeChat()
    monkeypatch.setattr(semantic, '_chat', chat)
    for i in range(1, 6):
        for j in range(10):
            response = c.post(
                f'/ai/semantic/ch-en/v{i}/answers', headers=h, json=dict(index=j, retelling='主要意思')
            )
            assert response.status_code == 200, response.json
    _, _, content = current(demo)
    assert content['mode'] == 'semantic' and content['semanticCount'] == 50 and content['accuracy'] is None
    assert len(calls) == 1 and len(chat.scoring_calls) == 10
    assert c.get('/ai/semantic-quota', headers=h).json['used'] == 5
    assert c.get('/ai/dictation-summary-quota', headers=h).json['used'] == 0


def test_mixed_two_plus_eight_unique_lines_and_no_cross_language_pooling(demo):
    c, h, r, calls = demo
    for i in range(1, 6):
        record(demo, i, range(2))
        version = transcript_hash(r.hget(f'video:ch-en:v{i}', 'transcript'))
        events = [
            dict(
                id=str(uuid4()),
                idx=j,
                mode='semantic',
                units=0,
                score=70,
                skills=[],
                errors=[],
                impact=False,
                review=False,
                dimensions=dict(main_idea=3, details=0, accuracy=3),
            )
            for j in range(2, 10)
        ]
        coach_repository.record(EMAIL, 'ch-en', f'v{i}', version, 'en', 2, events)
    data, url, content = current(demo)
    assert content['mode'] == 'semantic' and content['sampleCount'] == 50 and len(calls) == 1
    assert data['languages'][0]['saved'] == 0
    assert c.get(url + '/recommendations?view=words', headers=h).status_code == 200
    assert c.get(url + '/recommendations?view=invalid', headers=h).status_code == 400


def submit(demo, url, clip, text):
    c, h, _, _ = demo
    return c.post(
        url + '/retell',
        headers=h,
        json={k: clip[k] for k in ('channelId', 'videoId', 'index', 'transcriptVersion')} | {'retelling': text},
    )


def test_meaning_only_training_cache_privacy_and_limits(demo, pg, monkeypatch):
    c, h, r, calls = demo
    scored(pg, r)
    data, url, report = current(demo)
    assert len(calls) == 1 and report['mode'] == 'semantic'
    assert report['semantic']['points']['covered'] == 50 and report['sampleCount'] == 50
    assert report['accuracy'] is None and report['sourceCounts']['savedSemantic'] == 50
    assert len(report['plan']) == 7
    assert c.post(url + '/clips', headers=h, json={'view': 'words', 'day': 1}).status_code == 400
    clips = c.post(url + '/clips', headers=h, json={'day': 1, 'view': 'semantic'}).json['items']
    assert len(clips) == 2 and all(i['mode'] == 'semantic' and i['attemptsLeft'] == 2 for i in clips)
    previous = pg.execute(
        'select retelling,result from ai.semantic_answers order by video_id,sentence_index'
    ).fetchall()
    chat = FakeChat()
    monkeypatch.setattr(semantic, '_chat', lambda *args, **kw: chat(*args))
    first = submit(demo, url, clips[0], 'my different answer')
    assert first.status_code == 200 and first.json['status'] == 'ready', first.json
    assert first.json['attemptsLeft'] == 1
    repeated = submit(demo, url, clips[0], 'MY  different answer')
    assert repeated.json == first.json and len(chat.calls) == 1
    ticket = BASE + '/retell/' + str(first.json['id'])
    with c.application.app_context():
        other = {'Authorization': 'Bearer ' + create_access_token(identity='another@example.test')}
    assert c.get(ticket, headers=other).status_code == 404
    assert c.get(ticket, headers=h).json == first.json

    def complete():
        return c.post(url + '/complete', headers=h, json={'day': 1, 'view': 'semantic'})

    assert complete().status_code == 409
    assert submit(demo, url, clips[1], 'second sentence').json['status'] == 'ready'
    assert complete().json['completedDays'] == [1]
    assert submit(demo, url, clips[0], 'other text').json['attemptsLeft'] == 0
    assert submit(demo, url, clips[0], 'third').status_code == 429
    assert submit(demo, url, clips[0], 'third').json['error'] == 'sentence_limit'
    assert submit(demo, url, clips[0], 'my different answer').json == {**first.json, 'attemptsLeft': 0}
    assert len(chat.calls) == 3
    assert (
        pg.execute('select retelling,result from ai.semantic_answers order by video_id,sentence_index').fetchall()
        == previous
    )
    assert pg.execute('select count(*) n from billing.ai_usage').fetchone()['n'] == 0
    assert c.get(url, headers=h).json['completedDaysByView'] == {'semantic': [1]}
    assert c.get(BASE, headers=h).json['languages'][0]['sentences'] == 50
    assert c.get('/ai/access', headers=h).json['reportReview']['trial'] == 20


def test_new_measurements_do_not_replace_a_saved_report_snapshot(demo, redis, pg, monkeypatch):
    from insights import listening_repository

    c, h, r, _ = demo
    scored(pg, r)
    legacy(redis, r, [10] * 5)
    _, url, content = current(demo)
    frozen = pg.execute('select * from ai.listening_reports').fetchone()
    initial = listening_repository.measurements(frozen)
    assert len(initial) == 100
    for i in range(1, 6):
        record(demo, i)
        version = transcript_hash(r.hget(f'video:ch-en:v{i}', 'transcript'))
        events = [
            dict(
                id=str(uuid4()),
                idx=j,
                mode='semantic',
                units=0,
                score=100,
                skills=[],
                errors=[],
                impact=False,
                review=False,
                dimensions=dict(main_idea=3, details=3, accuracy=3),
            )
            for j in range(10)
        ]
        coach_repository.record(EMAIL, 'ch-en', f'v{i}', version, 'en', 2, events)
    again = listening_repository.measurements(frozen)
    assert len(again) == 100 and all(r['source'] == 'saved' for r in again)
    assert c.get(url, headers=h).json['content'] == content
    task = c.post(url + '/clips', headers=h, json={'view': 'semantic', 'day': 1}).json['items'][0]
    chat = FakeChat()
    monkeypatch.setattr(semantic, '_chat', lambda *args, **kw: chat(*args))
    assert submit(demo, url, task, 'fresh exercise').json['status'] == 'ready'
    assert c.get(BASE, headers=h).json['languages'][0]['saved'] == 0


def test_failed_review_releases_slot_and_new_answers_stay_out_of_original(demo, pg, monkeypatch):
    c, h, r, _ = demo
    scored(pg, r)
    _, url, _ = current(demo)
    task = c.post(url + '/clips', headers=h, json={'day': 1}).json['items'][0]
    waiting = []
    monkeypatch.setattr(semantic_review, '_spawn', waiting.append)
    monkeypatch.setattr(
        semantic, '_chat', lambda *a, **kw: (_ for _ in ()).throw(semantic.GenerationError('mock timeout'))
    )
    ticket = submit(demo, url, task, 'new retelling')
    assert ticket.json['status'] == 'pending'
    assert submit(demo, url, task, 'new retelling').json['id'] == ticket.json['id']
    assert len(waiting) == 1
    waiting[0]()
    state = c.get(BASE + '/retell/' + str(ticket.json['id']), headers=h).json
    assert state['status'] == 'failed' and state['attemptsLeft'] == 2
    assert submit(demo, url, {**task, 'index': 19}, 'ungraded').status_code == 403
    assert submit(demo, url, {**task, 'videoId': 'other'}, 'unknown').status_code == 404
    assert submit(demo, url, task, '   ').status_code == 400
    assert submit(demo, url, task, 'new retelling').status_code == 429
    assert c.post(url + '/complete', headers=h, json={'day': 1}).status_code == 409


def test_view_and_answer_mode_are_independent_for_daily_receipts(demo, redis, pg):
    c, h, r, _ = demo
    scored(pg, r)
    legacy(redis, r, [10] * 5)
    _, url, content = current(demo)
    assert len(content['views']) == 3
    for view in ['words', 'semantic']:
        clips = c.post(url + '/clips', headers=h, json={'view': view, 'day': 1}).json['items']
        assert all(item['mode'] == view for item in clips)
        for item in clips:
            record(demo, int(item['videoId'][1:]), [item['index']], review=True)
    assert c.post(url + '/complete', headers=h, json={'view': 'words', 'day': 1}).status_code == 200
    assert c.post(url + '/complete', headers=h, json={'view': 'semantic', 'day': 1}).status_code == 409
    assert c.get(url, headers=h).json['completedDaysByView'] == {'words': [1]}


def test_async_import_appears_once_and_never_publishes_partial_progress(demo, redis, monkeypatch):
    c, h, r, calls = demo
    legacy(redis, r, [10] * 6)
    queue = []
    monkeypatch.setattr(listening_history, '_spawn', queue.append)
    for _ in range(2):
        assert c.get(BASE + '/badge', headers=h).json['pending']
        info = c.get(BASE, headers=h).json
        assert info['historyPending'] and not info['history']
    assert len(queue) == 1 and not calls
    queue[0]()
    assert not current(demo)[0]['historyPending'] and len(calls) == 1


def test_new_graded_meaning_practice_spends_only_the_report_review_budget(demo, pg, monkeypatch):
    c, h, r, _ = demo
    scored(pg, r)
    _, url, _ = current(demo)
    clips = c.post(url + '/clips', headers=h, json={'day': 1}).json['items']
    monkeypatch.setitem(semantic_review.LIMITS, 'trial', 1)
    chat = FakeChat()
    monkeypatch.setattr(semantic, '_chat', lambda *args, **kw: chat(*args))
    assert submit(demo, url, clips[0], 'My first retelling').json['status'] == 'ready'
    limited = submit(demo, url, clips[1], 'My second retelling')
    assert limited.status_code == 429 and limited.json['error'] == 'account_limit'
    assert submit(demo, url, clips[0], 'my FIRST retelling').json['status'] == 'ready'
    assert submit(demo, url, clips[1], '只提到出行').json['status'] == 'ready'
    assert len(chat.calls) == 1 and pg.execute('select count(*) n from billing.ai_usage').fetchone()['n'] == 0
    set_plan(PAID, EMAIL)
    assert submit(demo, url, clips[1], 'My second retelling').json['status'] == 'ready'
    assert len(chat.calls) == 2


def test_history_with_no_verified_edition_and_failed_worker_recovers(demo, redis, pg, monkeypatch):
    c, h, r, calls = demo
    legacy(redis, r, [10]*5)
    real_grade = listening_history._grade
    monkeypatch.setattr(listening_history, '_grade', lambda entries: (_ for _ in ()).throw(RuntimeError('test')))
    assert c.get(BASE, headers=h).json['historyFailed']
    assert c.get(BASE, headers=h).json['history'] == [] and not calls
    pg.execute("update ai.listening_imports set touched_at=now()-interval '2 minutes'")
    monkeypatch.setattr(listening_history, '_grade', real_grade)
    data, _, report = current(demo)
    assert not data['historyFailed'] and report['sampleCount'] == 50 and len(calls) == 1


def test_legacy_trial_reserved_for_strongest_language_without_multi_stage_backfill(demo, redis):
    c, h, r, calls = demo
    english = legacy(redis, r, [10]*5)
    japanese = legacy(redis, r, [10]*12, 'ja')
    redis.hset('user:'+EMAIL, 'dictation_progress', json.dumps({**english, **japanese}))
    data, _, _ = current(demo)
    assert data['history'][0]['language'] == 'ja' and data['history'][0]['milestone'] == 12
    assert len(calls) == 1
    c.get(BASE+'/badge',headers=h)
    assert len(calls) == 1


def test_unique_sentence_threshold_not_sum_of_both_modes(demo, redis, pg):
    c, h, r, calls = demo
    legacy(redis, r, [8]*5)
    scored(pg, r, size=8)
    data = c.get(BASE, headers=h).json
    progress = data['languages'][0]
    assert progress['words'] == progress['semantic'] == progress['sentences'] == 40
    assert not data['history'] and not data['trialUsed'] and not calls
    record(demo, 1, range(8, 18))
    assert current(demo)[2]['sampleCount'] == 50 and len(calls) == 1


def test_a_blocked_retry_is_refused_and_uncleared_ones_are_not_graded(demo, pg, sift, monkeypatch):
    c, h, r, _ = demo
    scored(pg, r)
    _, url, _ = current(demo)
    task = c.post(url + '/clips', headers=h, json={'day': 1}).json['items'][0]
    chat = FakeChat()
    monkeypatch.setattr(semantic, '_chat', lambda *args, **kw: chat(*args))
    blocked = submit(demo, url, task, 'something bad')
    assert (blocked.status_code, blocked.json['error']) == (422, 'content_blocked')
    assert pg.execute('select count(*) n from ai.listening_retries').fetchone()['n'] == 0
    down = submit(demo, url, task, 'down now').json
    assert down['status'] == 'failed' and down['attemptsLeft'] == 2 and not chat.calls
    assert submit(demo, url, task, 'a good retelling').json['status'] == 'ready' and len(chat.calls) == 1


def test_a_retry_is_graded_without_refused_feedback(demo, pg, sift, monkeypatch):
    c, h, r, _ = demo
    scored(pg, r)
    _, url, _ = current(demo)
    task = c.post(url + '/clips', headers=h, json={'day': 1}).json['items'][0]
    chat = FakeChat()

    def wrote(*args, **kwargs):
        parsed, usage = chat(*args)
        for item in parsed['items']:
            item['feedback'] = 'bad'
        return parsed, usage
    monkeypatch.setattr(semantic, '_chat', wrote)
    reply = submit(demo, url, task, 'a good retelling').json
    assert reply['status'] == 'ready' and reply['result']['feedback'] == '' and reply['result']['score']


def test_saved_answers_are_measured_again_once_when_the_grader_learns_more(demo, redis, pg):
    c, h, r, calls = demo
    legacy(redis, r, [10] * 5)
    _, url, _ = current(demo)
    imported = pg.execute("select completed_at from ai.listening_imports").fetchone()
    # As imported by the previous version, with one first answer recorded before the details existed
    record(demo, 1, [0, 1])
    pg.execute("update ai.listening_imports set version=1")
    pg.execute("update ai.listening_saved set details=null, errors='{}'")
    pg.execute("update ai.coach_attempts set details=null")
    pg.execute("update ai.coach_attempts set first_try=false where sentence_index=1")
    c.get(BASE + '/badge', headers=h)
    rows = pg.execute("select video_id,sentence_index,errors,details from ai.listening_saved").fetchall()
    left = [x for x in rows if x['details'] is None]
    # Reviewed or answered again since: the saved text may be another answer
    assert {(x['video_id'], x['sentence_index']) for x in left} == {('v1', 0), ('v1', 1)}
    assert all(x['errors'] == ['numbers'] and x['details']['done'] for x in rows if x['details'])
    first = pg.execute("select details from ai.coach_attempts where first_try").fetchone()
    assert first['details']['words'] == 8
    assert pg.execute("select version,completed_at from ai.listening_imports").fetchone() == {'version': listening_history._VERSION, **imported}
    # An existing report still finds the answers it was made from
    assert c.post(url + '/clips', headers=h, json={'day': 1}).json['items']
    pg.execute("update ai.listening_saved set details=null")
    c.get(BASE + '/badge', headers=h)
    assert pg.execute("select count(details) n from ai.listening_saved").fetchone()['n'] == 0
    assert len(calls) == 1