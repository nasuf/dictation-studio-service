"""Characterization tests for /user endpoints: progress, duration, missed words, quota,
recommendations, feedback and video error reports."""
import io
import json
import time

import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from flask_restx import Api

import users.error_reports  # noqa: F401  registers routes on user_ns
import users.feedback  # noqa: F401
import users.recommendations  # noqa: F401
import users.routes  # noqa: F401
from conftest import get_plan, set_plan
from payments.plans import FREE_DICTATION_LIMIT as LIMIT
from users.namespace import user_ns

EMAIL = 'user@example.test'
ADMIN = 'admin@example.test'
CH, VID = 'ch1', 'vid00000001'
DAY_MS = 86400 * 1000


@pytest.fixture
def env(redis, resource_redis):
    flask_app = Flask(__name__)
    flask_app.config['JWT_SECRET_KEY'] = 'test-secret-key-with-enough-length!!'
    JWTManager(flask_app)
    Api(flask_app).add_namespace(user_ns, path='/user')
    redis.hset(f'user:{EMAIL}', mapping={'role': 'User', 'username': 'Alice', 'email': EMAIL})
    redis.hset(f'user:{ADMIN}', mapping={'role': 'Admin', 'username': 'Boss', 'email': ADMIN})
    resource_redis.hset(f'channel:{CH}', mapping={'id': CH, 'name': 'Channel One'})
    resource_redis.hset(f'video:{CH}:{VID}', mapping={'title': 'Video One', 'link': 'https://y/1'})
    with flask_app.app_context():
        user = {'Authorization': 'Bearer ' + create_access_token(identity=EMAIL)}
        admin = {'Authorization': 'Bearer ' + create_access_token(identity=ADMIN)}
    return flask_app.test_client(), user, admin


def _field(redis, field, email=EMAIL):
    return json.loads(redis.hget(f'user:{email}', field))


def _today_ms():
    now = int(time.time() * 1000)
    return str(now - now % DAY_MS)


def _progress(**kw):
    body = {'channelId': CH, 'videoId': VID, 'userInput': {'0': 'hi'}, 'currentTime': 5,
            'overallCompletion': 40, 'duration': 30}
    body.update(kw)
    return body


# Progress and duration

def test_progress_post_accumulates_duration_and_get_reads_it(env, redis):
    client, user, _ = env
    first = client.post('/user/progress', headers=user, json=_progress())
    assert first.status_code == 200, first.json
    second = client.post('/user/progress', headers=user, json=_progress(overallCompletion=60, duration=20))
    assert second.json == {
        'message': 'Dictation progress and video duration updated successfully',
        'videoDuration': 50, 'channelTotalDuration': 50, 'totalDuration': 50, 'dailyDuration': 50,
    }
    assert _field(redis, 'duration_data') == {
        'duration': 50, 'channels': {CH: {'duration': 50, 'videos': {VID: 50}}}, 'date': {_today_ms(): 50}}

    got = client.get('/user/progress', headers=user, query_string={'channelId': CH, 'videoId': VID}).json
    assert got == {'channelId': CH, 'videoId': VID, 'userInput': {'0': 'hi'}, 'currentTime': 5, 'overallCompletion': 60}

    duration = client.get('/user/duration', headers=user).json
    assert duration == {'totalDuration': 50, 'dailyDurations': {_today_ms(): 50}}


def test_progress_validation(env):
    client, user, _ = env
    assert client.post('/user/progress', headers=user, json={'channelId': CH}).status_code == 400
    assert client.post('/user/progress', headers=user, json=_progress(videoId='missing')).status_code == 404
    assert client.get('/user/progress', headers=user, query_string={'channelId': CH}).status_code == 400
    empty = client.get('/user/progress', headers=user, query_string={'channelId': CH, 'videoId': VID}).json
    assert empty == {'channelId': CH, 'videoId': VID, 'userInput': '', 'currentTime': 0, 'overallCompletion': 0}


def test_channel_progress_endpoints(env, redis, resource_redis):
    client, user, _ = env
    resource_redis.hset(f'video:{CH}:vid00000002', 'title', 'Two')
    client.post('/user/progress', headers=user, json=_progress(overallCompletion=70))

    by_query = client.get('/user/progress/channel', headers=user, query_string={'channelId': CH}).json
    # A Free user who hasn't opened either video on the quota (saving progress doesn't open it)
    assert by_query == {'channelId': CH, 'progress': {VID: 70, 'vid00000002': 0}, 'started': [VID],
                        'locked': [VID, 'vid00000002']}
    client.post('/user/register_dictation', headers=user, json={'channelId': CH, 'videoId': VID})
    by_query = client.get('/user/progress/channel', headers=user, query_string={'channelId': CH}).json
    assert by_query['locked'] == ['vid00000002']
    assert client.get('/user/progress/channel', headers=user, query_string={'channelId': 'nope'}).status_code == 404

    by_path = client.get(f'/user/progress/{CH}', headers=user).json
    assert by_path == {'channelId': CH, 'progress': [{'videoId': VID, 'overallCompletion': 70}]}


def test_all_progress_lists_started_videos_and_skips_unknown_ones(env, redis, resource_redis):
    client, user, admin = env
    resource_redis.hset(f'video:{CH}:vid00000008', mapping={'title': 'Opened', 'link': 'https://y/8'})
    redis.hset(f'user:{EMAIL}', 'dictation_progress', json.dumps({
        f'{CH}:{VID}': {'userInput': {'0': 'x'}, 'overallCompletion': 30},
        f'{CH}:vid00000009': {'userInput': {'0': 'x'}, 'overallCompletion': 10},
        # Opened on the quota, nothing typed yet
        f'{CH}:vid00000008': {'userInput': {}, 'overallCompletion': 0},
    }))
    expected = {'progress': [
        {'channelId': CH, 'channelName': 'Channel One', 'videoId': VID,
         'videoTitle': 'Video One', 'videoLink': 'https://y/1', 'overallCompletion': 30},
        {'channelId': CH, 'channelName': 'Channel One', 'videoId': 'vid00000008',
         'videoTitle': 'Opened', 'videoLink': 'https://y/8', 'overallCompletion': 0},
    ]}
    assert client.get('/user/all-progress', headers=user).json == expected
    assert client.get('/user/all-progress', headers=admin, query_string={'userEmail': EMAIL}).json == expected
    assert client.get('/user/all-progress', headers=user, query_string={'userEmail': ADMIN}).status_code == 403


def test_register_dictation_initializes_progress_and_enforces_quota(env, redis, resource_redis):
    client, user, _ = env
    for i in range(LIMIT + 1):
        resource_redis.hset(f'video:{CH}:v{i}', 'title', str(i))

    quota = client.get('/user/dictation_quota', headers=user, query_string={'channelId': CH, 'videoId': 'v0'}).json
    assert (quota['used'], quota['limit'], quota['canProceed']) == (0, LIMIT, True)

    for i in range(LIMIT):
        resp = client.post('/user/register_dictation', headers=user, json={'channelId': CH, 'videoId': f'v{i}'})
        assert resp.status_code == 200, resp.json
    progress = _field(redis, 'dictation_progress')
    assert progress[f'{CH}:v0']['overallCompletion'] == 0 and progress[f'{CH}:v0']['userInput'] == {}

    assert client.post('/user/register_dictation', headers=user, json={'channelId': CH, 'videoId': f'v{LIMIT}'}).status_code == 403
    # Already registered videos can always be reopened
    assert client.post('/user/register_dictation', headers=user, json={'channelId': CH, 'videoId': 'v1'}).status_code == 200
    quota = client.get('/user/dictation_quota', headers=user, query_string={'channelId': CH, 'videoId': f'v{LIMIT}'}).json
    assert (quota['used'], quota['canProceed']) == (LIMIT, False)
    assert client.post('/user/register_dictation', headers=user, json={'channelId': CH, 'videoId': 'nope'}).status_code == 404


@pytest.mark.parametrize('plan, unlimited', [
    ({'name': 'Free', 'expireTime': None, 'isRecurring': False, 'status': 'active'}, False),  # new user default
    ({'name': 'Premium', 'expireTime': 1}, False),  # expired, not yet reset by the cron job
    ({'name': 'Premium', 'expireTime': 9999999999999}, True),
    ({'name': 'Pro', 'expireTime': None, 'isRecurring': True, 'nextPaymentTime': 9999999999999}, True),
])
def test_only_unexpired_paid_plans_skip_the_quota(env, redis, resource_redis, plan, unlimited):
    client, user, _ = env
    redis.hset(f'user:{EMAIL}', 'email', EMAIL)
    set_plan(plan, EMAIL)
    for i in range(LIMIT + 1):
        resource_redis.hset(f'video:{CH}:v{i}', 'title', str(i))
    for i in range(LIMIT):
        assert client.post('/user/register_dictation', headers=user, json={'channelId': CH, 'videoId': f'v{i}'}).status_code == 200
    quota = client.get('/user/dictation_quota', headers=user, query_string={'channelId': CH, 'videoId': f'v{LIMIT}'}).json
    assert (quota['limit'] == -1) == unlimited and quota['canProceed'] == unlimited
    status = client.post('/user/register_dictation', headers=user, json={'channelId': CH, 'videoId': f'v{LIMIT}'}).status_code
    assert status == (200 if unlimited else 403)


def test_paid_plan_has_no_quota(env, redis):
    client, user, _ = env
    redis.hset(f'user:{EMAIL}', 'email', EMAIL)
    set_plan({'name': 'Pro'}, EMAIL)
    quota = client.get('/user/dictation_quota', headers=user, query_string={'channelId': CH, 'videoId': VID}).json
    assert quota == {'used': 0, 'limit': -1, 'canProceed': True, 'notifyQuota': False}


def test_init_quota(env, redis):
    client, user, _ = env
    resp = client.post('/user/init-quota', headers=user)
    assert resp.status_code == 200
    assert resp.json['history'] == []
    assert _field(redis, 'quota')['init_time'] == resp.json['init_time']


def test_free_videos_are_for_life(env, redis, resource_redis):
    """Neither time, nor asking for a new allowance, nor a membership that ended gives them again."""
    from payments.plans import update_user_plan
    client, user, _ = env
    for i in range(LIMIT + 1):
        resource_redis.hset(f'video:{CH}:v{i}', 'title', str(i))
    for i in range(LIMIT):
        client.post('/user/register_dictation', headers=user, json={'channelId': CH, 'videoId': f'v{i}'})
    quota = _field(redis, 'quota')
    redis.hset(f'user:{EMAIL}', 'quota', json.dumps({**quota, 'init_time': 0, 'cycle_init_time': 0, 'videos': []}))

    def is_refused():
        body = client.get('/user/dictation_quota', headers=user, query_string={'channelId': CH, 'videoId': f'v{LIMIT}'}).json
        return body == {'used': LIMIT, 'limit': LIMIT, 'canProceed': False, 'notifyQuota': True}
    assert LIMIT == 5 and is_refused()
    assert len(client.post('/user/init-quota', headers=user).json['history']) == LIMIT
    assert is_refused()
    update_user_plan(EMAIL, 'Premium', 30)
    assert not is_refused()
    set_plan({'name': 'Free', 'expireTime': None}, EMAIL)
    assert is_refused()
    # The ones opened stay open
    assert client.get('/user/dictation_quota', headers=user, query_string={'channelId': CH, 'videoId': 'v0'}).json['canProceed']


def test_update_duration_grants_plans(env, redis):
    client, user, admin = env
    body = {'emails': [EMAIL], 'duration': 60}
    assert client.post('/user/update-duration', headers=user, json=body).status_code == 403
    resp = client.post('/user/update-duration', headers=admin, json=body)
    assert resp.status_code == 200 and resp.json['message'] == 'Updated 1 of 1 users'
    assert get_plan(EMAIL)['name'] == 'Pro' and resp.json['results'][0]['plan']['name'] == 'Pro'
    assert client.post('/user/update-duration', headers=admin, json={'emails': []}).status_code == 400


def test_usage_stats(env, redis):
    client, user, admin = env
    redis.hset(f'user:{EMAIL}', mapping={
        'created_at': int(time.time() * 1000),
        'duration_data': json.dumps({'duration': 90, 'channels': {}, 'date': {_today_ms(): 90}}),
    })
    assert client.get('/user/usage-stats', headers=user).status_code == 403
    resp = client.get('/user/usage-stats', headers=admin, query_string={'days': 7}).json
    assert resp['summary'] == {'totalActiveUsers': 1, 'totalDuration': 90, 'avgDailyDuration': 90 / 7,
                               'totalNewUsers': 1, 'period': 'Last 7 days'}
    assert len(resp['dailyActiveUsers']) == 7 and resp['dailyActiveUsers'][-1]['activeUsers'] == 1
    assert resp['dailyNewUsers'][-1]['newUsers'] == 1


def test_config_get_hides_password(env, redis):
    client, user, _ = env
    redis.hset(f'user:{EMAIL}', mapping={'password': 'x', 'dictation_config': json.dumps({'a': 1})})
    config = client.get('/user/config', headers=user).json['config']
    assert 'password' not in config and config['dictation_config'] == {'a': 1}


# Missed words

def test_missed_words_grouped_by_language(env, redis):
    client, user, _ = env
    resp = client.post('/user/missed-words', headers=user, json={'words': ['apple', '苹果', 'りんご', '사과', 'яблоко', 'apple']})
    assert resp.status_code == 200
    expected = {'en': ['apple'], 'zh': ['苹果'], 'ja': ['りんご'], 'ko': ['사과'], 'other': ['яблоко']}
    assert resp.json['structured_missed_words'] == expected
    assert client.get('/user/missed-words', headers=user).json['structured_missed_words'] == expected

    resp = client.delete('/user/missed-words', headers=user, json={'words': ['苹果', 'apple']})
    assert resp.json['structured_missed_words'] == {'ja': ['りんご'], 'ko': ['사과'], 'other': ['яблоко']}
    assert resp.json['missed_words'] == ['りんご', '사과', 'яблоко']


def test_missed_words_old_list_format_is_migrated(env, redis):
    client, user, _ = env
    redis.hset(f'user:{EMAIL}', 'missed_words', json.dumps(['cat', '猫']))
    resp = client.get('/user/missed-words', headers=user).json
    assert resp == {'missed_words': ['cat', '猫'], 'structured_missed_words': {'en': ['cat'], 'zh': ['猫']}}
    assert _field(redis, 'missed_words') == {'en': ['cat'], 'zh': ['猫']}
    assert client.post('/user/missed-words', headers=user, json={'words': 'cat'}).status_code == 400


# Channel recommendations

def _recommend(client, user):
    resp = client.post('/user/channel-recommendations', headers=user,
                       json={'name': 'New Ch', 'link': 'https://y/c', 'language': 'en'})
    assert resp.status_code == 200, resp.json
    return resp.json['recommendation']


def test_recommendation_approve_creates_channel(env, redis, resource_redis):
    client, user, admin = env
    rec = _recommend(client, user)
    assert rec['status'] == 'pending'
    assert client.get('/user/channel-recommendations', headers=user).json == [rec]
    listed = client.get('/user/channel-recommendations/admin', headers=admin).json
    assert listed == [{**rec, 'userEmail': EMAIL}]

    update = {'status': 'approved', 'channelId': 'newch', 'name': 'New Ch', 'imageUrl': 'i',
              'visibility': 'public', 'link': 'https://y/c', 'language': 'en'}
    resp = client.put(f"/user/channel-recommendations/{rec['id']}", headers=admin, json=update)
    assert resp.json['message'] == 'Recommendation approved successfully'
    assert _field(redis, 'channel_recommendations')[0]['status'] == 'approved'
    assert resource_redis.hgetall('channel:newch') == {
        'id': 'newch', 'name': 'New Ch', 'image_url': 'i', 'visibility': 'public', 'link': 'https://y/c', 'language': 'en'}


def test_recommendation_reject_and_duplicate_channel(env, redis):
    client, user, admin = env
    rec = _recommend(client, user)
    resp = client.put(f"/user/channel-recommendations/{rec['id']}", headers=admin,
                      json={'status': 'approved', 'channelId': CH})
    assert resp.json['recommendation']['reason'] == 'Channel already exists'
    assert resp.json['recommendation']['status'] == 'rejected'

    resp = client.put(f"/user/channel-recommendations/{rec['id']}", headers=admin, json={'status': 'rejected'})
    assert resp.json['recommendation']['reason'] == 'No reason provided'
    assert client.put('/user/channel-recommendations/REC_0', headers=admin, json={'status': 'rejected'}).status_code == 404
    assert client.put(f"/user/channel-recommendations/{rec['id']}", headers=user, json={'status': 'rejected'}).status_code == 403


# Feedback

def test_feedback_with_images_and_admin_reply(env, redis, resource_redis):
    client, user, admin = env
    resp = client.post('/user/feedback', headers=user, content_type='multipart/form-data',
                       data={'message': 'hello', 'images': [(io.BytesIO(b'PNG'), 'a.png', 'image/png')]})
    assert resp.status_code == 200, resp.json
    fb = resp.json['feedback']
    assert (fb['sender'], fb['senderType'], fb['email'], len(fb['images'])) == ('Alice', 'user', EMAIL, 1)
    assert resource_redis.get(f"attachment:{fb['images'][0]}") == 'data:image/png;base64,UE5H'

    reply = client.post('/user/feedback/admin', headers=admin, json={'response': 'thanks', 'email': EMAIL})
    assert reply.status_code == 200 and reply.json['feedback']['sender'] == 'Boss'

    messages = client.get('/user/feedback', headers=user).json
    assert [m['message'] for m in messages] == ['hello', 'thanks']
    assert messages[0]['images'] == ['data:image/png;base64,UE5H']

    listed = client.get('/user/feedback/admin/list', headers=admin).json
    assert listed == [{'email': EMAIL, 'timestamp': reply.json['feedback']['timestamp']}]
    assert client.post('/user/feedback', headers=user, data={}).status_code == 400
    assert client.post('/user/feedback/admin', headers=admin, json={'response': 'x', 'email': 'nobody@x'}).status_code == 404


# Video error reports

def _report(**kw):
    body = {'channelId': CH, 'channelName': 'Channel One', 'videoId': VID, 'videoTitle': 'Video One',
            'errorType': 'timing_error', 'description': '  off by one  '}
    body.update(kw)
    return body


def test_video_error_report_lifecycle(env, redis):
    client, user, admin = env
    resp = client.post('/user/video-error-reports', headers=user, json=_report())
    assert resp.status_code == 200, resp.json
    report_id = resp.json['reportId']

    mine = client.get('/user/video-error-reports', headers=user, query_string={'videoId': VID}).json
    assert len(mine) == 1 and mine[0]['description'] == 'off by one' and mine[0]['userName'] == 'Alice'
    assert client.get('/user/video-error-reports', headers=user, query_string={'videoId': 'other'}).json == []
    assert [r['id'] for r in client.get('/user/video-error-reports/admin', headers=admin).json] == [report_id]

    resp = client.put(f'/user/video-error-reports/{report_id}', headers=admin,
                      json={'status': 'resolved', 'adminResponse': 'fixed'})
    assert resp.status_code == 200
    saved = _field(redis, 'video_error_reports')[0]
    assert saved['status'] == 'resolved' and saved['adminResponse'] == 'fixed' and saved['resolvedAt'] > 0

    assert client.put(f'/user/video-error-reports/{report_id}', headers=admin, json={'status': 'bogus'}).status_code == 400
    assert client.put('/user/video-error-reports/VER_0', headers=admin, json={'status': 'resolved'}).status_code == 404
    assert client.post('/user/video-error-reports', headers=user, json=_report(errorType='x')).status_code == 400
    assert client.post('/user/video-error-reports', headers=user, json=_report(videoId='nope')).status_code == 404
