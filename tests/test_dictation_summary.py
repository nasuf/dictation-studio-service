"""The end-of-dictation summary: the AI-written review (/ai/dictation-summary) and the videos to try next
(/service/recommendations)."""
import json
import time

import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from flask_restx import Api

from conftest import set_plan
from content import channel, difficulty  # noqa: F401  channel registers routes on ns
from content.namespace import ns
from insights import summary
from insights.routes import ai_ns
from payments import entitlements

CH, VID = 'ch1', 'vid1'
EMAIL = 'a@x'
PAID = {'name': 'Premium', 'expireTime': int(time.time() * 1000) + 365 * 86400000}
WRONG = [{'correct': 'They went to the store.', 'typed': 'They want to store.'}]


@pytest.fixture
def env(redis, resource_redis, monkeypatch):
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'test-key')
    flask_app = Flask(__name__)
    flask_app.config['JWT_SECRET_KEY'] = 'test-secret-key-with-enough-length!!'
    JWTManager(flask_app)
    api = Api(flask_app)
    api.add_namespace(ai_ns, path='/ai')
    api.add_namespace(ns, path='/service')
    redis.hset(f'user:{EMAIL}', mapping={'email': EMAIL, 'role': 'User'})
    with flask_app.app_context():
        headers = {'Authorization': 'Bearer ' + create_access_token(identity=EMAIL)}
    return flask_app.test_client(), headers


def _add_video(resource_redis, channel_id, video_id, level=None, visibility='public', updated_at=1, language='en'):
    """A video whose fake transcript carries its difficulty level (see _fake_grade)."""
    if not resource_redis.exists(f'channel:{channel_id}'):
        resource_redis.hset(f'channel:{channel_id}', mapping={'id': channel_id, 'name': channel_id.upper(),
                                                              'language': language, 'visibility': 'public'})
    videos = json.loads(resource_redis.hget(f'channel:{channel_id}', 'videos') or '[]') + [video_id]
    resource_redis.hset(f'channel:{channel_id}', 'videos', json.dumps(videos))
    transcript = [{'start': 0, 'end': 1, 'transcript': f'level {level}'}]
    resource_redis.hset(f'video:{channel_id}:{video_id}', mapping={
        'video_id': video_id, 'title': video_id, 'link': '', 'visibility': visibility,
        'transcript': json.dumps(transcript), 'created_at': updated_at, 'updated_at': updated_at})


def _fake_grade(transcript, language, audio=None, estimate=None):
    level = transcript[0]['transcript'].split()[-1]
    return None if level == 'None' else {'level': int(level), 'wpm': 150, 'words_per_sentence': 12, 'rare_ratio': 0.02}


def _fake_chat(calls):
    def chat(api_key, system, user):
        calls.append({'system': system, 'user': user})
        return {'summary': '你听得很仔细。', 'tips': ['注意过去式 -ed', ' '], 'encouragement': '继续加油！'}, {}
    return chat


# AI summary

def test_summary_is_written_in_the_explanation_language_and_counts_one_use(env, redis, resource_redis, monkeypatch):
    client, headers = env
    _add_video(resource_redis, CH, VID, level=3)
    calls = []
    monkeypatch.setattr(summary, '_chat', _fake_chat(calls))
    redis.hset(f'user:{EMAIL}', 'explanation_language', 'zh')
    # The body's language (the interface language) no longer picks it
    resp = client.post(f'/ai/dictation-summary/{CH}/{VID}', headers=headers,
                       json={'wrong': WRONG, 'weakPoints': {'wordEndings': 2, 'bogus': 'x'}, 'language': 'ko'})
    assert resp.status_code == 200, resp.json
    body = resp.json
    assert body['summary'] == '你听得很仔细。' and body['tips'] == ['注意过去式 -ed']
    assert body['quota'] == {'used': 1, 'limit': 5, 'canProceed': True, 'period': 'total', 'resetsAt': None}
    assert 'Simplified Chinese' in calls[0]['system']
    assert 'They went to the store.' in calls[0]['user'] and 'word endings' in calls[0]['user']

    redis.hset(f'user:{EMAIL}', 'explanation_language', 'zhTraditional')
    client.post(f'/ai/dictation-summary/{CH}/{VID}', headers=headers, json={'wrong': WRONG})
    assert 'Traditional Chinese' in calls[1]['system']
    redis.hdel(f'user:{EMAIL}', 'explanation_language')
    client.post(f'/ai/dictation-summary/{CH}/{VID}', headers=headers, json={'wrong': WRONG})
    assert 'English' in calls[2]['system']


def test_summary_is_told_what_was_left_out_and_what_was_written_wrong(env, resource_redis, monkeypatch):
    client, headers = env
    _add_video(resource_redis, CH, VID, level=3)
    calls = []
    monkeypatch.setattr(summary, '_chat', _fake_chat(calls))
    resp = client.post(f'/ai/dictation-summary/{CH}/{VID}', headers=headers, json={
        'wrong': WRONG, 'weakPoints': {'functionWords': 3, 'wordEndings': 1},
        'weakPointsLeftOut': {'functionWords': 3, 'wordEndings': 0, 'numbers': 2}, 'leftOut': 3, 'writtenWrong': 1})
    assert resp.status_code == 200, resp.json
    user = calls[0]['user']
    assert 'Words left out: 3; other differences: 1' in user
    assert '3 (3 left out, 0 written wrong)' in user and '1 (0 left out, 1 written wrong)' in user
    # A weak point not in the tally is ignored
    assert 'numbers' not in user
    assert 'do not walk through sentences' in calls[0]['system']


def test_summary_works_without_the_left_out_counts(env, resource_redis, monkeypatch):
    client, headers = env
    _add_video(resource_redis, CH, VID, level=3)
    calls = []
    monkeypatch.setattr(summary, '_chat', _fake_chat(calls))
    resp = client.post(f'/ai/dictation-summary/{CH}/{VID}', headers=headers,
                       json={'wrong': WRONG, 'weakPoints': {'wordEndings': 2}, 'leftOut': 'x'})
    assert resp.status_code == 200, resp.json
    assert 'Words left out' not in calls[0]['user'] and '- word endings (such as plural, tense, gender or case endings): 2' in calls[0]['user']


def test_free_users_get_five_summaries_and_members_a_hundred(env, resource_redis, monkeypatch):
    client, headers = env
    _add_video(resource_redis, CH, VID, level=3)
    calls = []
    monkeypatch.setattr(summary, '_chat', _fake_chat(calls))
    trial_limit, full_limit = entitlements.AI_LIMITS['dictation_summary']
    assert (trial_limit, full_limit) == (5, 100)
    for i in range(trial_limit):
        different = [{**WRONG[0], 'typed': f'answer {i}'}]
        assert client.post(f'/ai/dictation-summary/{CH}/{VID}', headers=headers,
                           json={'wrong': different}).status_code == 200
    resp = client.post(f'/ai/dictation-summary/{CH}/{VID}', headers=headers, json={'wrong': WRONG})
    assert resp.status_code == 403
    assert resp.json['quota'] == {'used': trial_limit, 'limit': trial_limit, 'canProceed': False, 'period': 'total',
                                  'resetsAt': None}
    assert len(calls) == trial_limit

    set_plan(PAID, EMAIL)
    quota = client.get('/ai/dictation-summary-quota', headers=headers).json
    assert (quota['used'], quota['limit'], quota['period']) == (0, full_limit, 'month')
    assert client.post(f'/ai/dictation-summary/{CH}/{VID}', headers=headers, json={'wrong': WRONG}).status_code == 200


def test_failed_generation_uses_no_quota(env, resource_redis, monkeypatch):
    client, headers = env
    _add_video(resource_redis, CH, VID, level=3)
    monkeypatch.setattr(summary, '_chat', lambda *a: ({'summary': ''}, {}))
    assert client.post(f'/ai/dictation-summary/{CH}/{VID}', headers=headers, json={'wrong': WRONG}).status_code == 503
    assert client.get('/ai/dictation-summary-quota', headers=headers).json['used'] == 0


def test_summary_rejects_bad_input_and_unknown_videos(env, resource_redis):
    client, headers = env
    _add_video(resource_redis, CH, VID, level=3)
    assert client.post(f'/ai/dictation-summary/{CH}/{VID}', headers=headers, json={'wrong': 'x'}).status_code == 400
    assert client.post(f'/ai/dictation-summary/{CH}/nope', headers=headers, json={'wrong': []}).status_code == 404


# Recommendations

def test_recommends_easier_same_and_harder_unfinished_videos(env, resource_redis, redis, monkeypatch):
    client, headers = env
    monkeypatch.setattr(difficulty, 'grade', _fake_grade)
    _add_video(resource_redis, CH, VID, level=3)
    _add_video(resource_redis, CH, 'same_old', level=3, updated_at=1)
    _add_video(resource_redis, 'ch2', 'same_new', level=3, updated_at=5)
    _add_video(resource_redis, CH, 'same_done', level=3)
    _add_video(resource_redis, CH, 'same_private', level=3, visibility='private')
    _add_video(resource_redis, 'ch2', 'easier', level=2)
    _add_video(resource_redis, 'ch2', 'harder', level=4)
    _add_video(resource_redis, 'ch2', 'too_hard', level=5)
    _add_video(resource_redis, 'ja1', 'japanese', level=3, language='ja')
    redis.hset(f'user:{EMAIL}', 'dictation_progress', json.dumps({
        f'{CH}:same_done': {'overallCompletion': 100}, f'ch2:same_new': {'overallCompletion': 40}}))

    body = client.get(f'/service/recommendations/{CH}/{VID}', headers=headers).json
    assert body['level'] == 3
    groups = {name: [v['video_id'] for v in videos] for name, videos in body['groups'].items()}
    # Untouched first, then the same channel, then the newest
    assert groups == {'easier': ['easier'], 'same': ['same_old', 'same_new'], 'harder': ['harder']}
    assert 'transcript' not in body['groups']['same'][0]
    assert body['groups']['same'][1]['channel_name'] == 'CH2' and body['groups']['same'][1]['progress'] == 40


def test_ungraded_videos_get_similar_ones_in_the_same_language(env, resource_redis, monkeypatch):
    client, headers = env
    monkeypatch.setattr(difficulty, 'grade', _fake_grade)
    _add_video(resource_redis, 'ja1', VID, level=None, language='ja')
    _add_video(resource_redis, 'ja1', 'ja_other', level=None, language='ja')
    _add_video(resource_redis, 'ja2', 'ja_far', level=None, language='ja', updated_at=9)
    _add_video(resource_redis, CH, 'english', level=3)

    body = client.get(f'/service/recommendations/ja1/{VID}', headers=headers).json
    assert body['level'] is None
    assert [v['video_id'] for v in body['groups']['similar']] == ['ja_other', 'ja_far']
    assert client.get(f'/service/recommendations/ja1/nope', headers=headers).status_code == 404


def test_recommendation_focus_uses_content_with_full_access_only(env, resource_redis, monkeypatch):
    client, headers = env
    monkeypatch.setattr(difficulty, 'grade', _fake_grade)
    _add_video(resource_redis, CH, VID, level=3)
    _add_video(resource_redis, CH, 'more_recent', level=3, updated_at=8)
    _add_video(resource_redis, CH, 'contrast', level=3)
    resource_redis.hset(f'video:{CH}:contrast', 'transcript',
                        json.dumps([dict(start=1, end=5, transcript="It never rose to level 3")]))
    url = f'/service/recommendations/{CH}/{VID}?skill=negation'
    trial = client.get(url, headers=headers).json['groups']['same']
    assert trial[0]['video_id'] == 'more_recent' and 'focus' not in trial[1]
    set_plan(PAID, EMAIL)
    paid = client.get(url, headers=headers).json['groups']['same']
    assert paid[0]['video_id'] == 'contrast' and paid[0]['focus'] == 'negation'
    assert 'transcript' not in paid[0] and 'focus' not in paid[1]


# The safety check of the typed answers (insights/moderation.py)

def test_typed_answers_are_checked_before_the_summary(env, resource_redis, sift, pg, monkeypatch):
    client, headers = env
    _add_video(resource_redis, CH, VID, level=3)
    calls = []
    monkeypatch.setattr(summary, '_chat', _fake_chat(calls))
    url = f'/ai/dictation-summary/{CH}/{VID}'
    for typed, status, error in (('bad words', 422, 'content_blocked'), ('down', 503, 'content_check_unavailable')):
        reply = client.post(url, headers=headers, json={'wrong': [{**WRONG[0], 'typed': typed}]})
        assert (reply.status_code, reply.json['error']) == (status, error)
    # What an old client calls the correct sentence is its text as well
    assert client.post(url, headers=headers, json={'wrong': [{**WRONG[0], 'correct': 'bad'}]}).status_code == 422
    assert not calls and client.get('/ai/dictation-summary-quota', headers=headers).json['used'] == 0
    assert client.post(url, headers=headers, json={'wrong': WRONG}).status_code == 200 and len(calls) == 1
    kinds = [r['kind'] for r in pg.execute('select kind from ai.checked_generations order by id')]
    assert kinds == ['dictation_summary', 'dictation_summary_output']


def test_a_refused_tip_is_left_out(env, resource_redis, sift, monkeypatch):
    client, headers = env
    _add_video(resource_redis, CH, VID, level=3)
    monkeypatch.setattr(summary, '_chat', lambda *a: ({'summary': 'fine', 'tips': ['bad tip', 'good tip']}, {}))
    reply = client.post(f'/ai/dictation-summary/{CH}/{VID}', headers=headers, json={'wrong': WRONG})
    assert reply.json['tips'] == ['good tip'] and reply.json['summary'] == 'fine'


def test_a_refused_summary_is_neither_shown_nor_counted(env, resource_redis, sift, monkeypatch):
    client, headers = env
    _add_video(resource_redis, CH, VID, level=3)
    monkeypatch.setattr(summary, '_chat', lambda *a: ({'summary': 'bad', 'tips': []}, {}))
    reply = client.post(f'/ai/dictation-summary/{CH}/{VID}', headers=headers, json={'wrong': WRONG})
    assert (reply.status_code, reply.json['error']) == (422, 'content_blocked')
    assert client.get('/ai/dictation-summary-quota', headers=headers).json['used'] == 0
