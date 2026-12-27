"""Characterization tests for /service channel, video and transcript endpoints
(uploads and deletes are covered in test_video_list.py)."""
import json
import time
from unittest import mock

import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from flask_restx import Api

import content.channel  # noqa: F401  registers routes on ns
import content.transcript as transcript_routes
from content.namespace import ns

ADMIN = 'admin@example.test'
USER = 'user@example.test'
CH, VID, VID2 = 'ch1', 'vid00000001', 'vid00000002'
T1 = [{'start': 0.0, 'end': 1.0, 'transcript': 'Hello um world'},
      {'start': 1.0, 'end': 2.0, 'transcript': 'um'},
      {'start': 2.0, 'end': 3.0, 'transcript': 'Bye'}]


@pytest.fixture
def env(redis, resource_redis, tmp_path, monkeypatch):
    monkeypatch.setenv('UPLOADS_DIR', str(tmp_path))
    flask_app = Flask(__name__)
    flask_app.config['JWT_SECRET_KEY'] = 'test-secret-key-with-enough-length!!'
    JWTManager(flask_app)
    Api(flask_app).add_namespace(ns, path='/service')
    redis.hset(f'user:{ADMIN}', mapping={'role': 'Admin'})
    redis.hset(f'user:{USER}', mapping={'role': 'User'})
    resource_redis.hset(f'channel:{CH}', mapping={'id': CH, 'name': 'One', 'image_url': 'i', 'visibility': 'public',
                                                   'language': 'en', 'videos': json.dumps([VID, VID2])})
    resource_redis.hset(f'video:{CH}:{VID}', mapping={'video_id': VID, 'title': 'V1', 'link': 'https://y/1',
                                                      'visibility': 'public', 'transcript': json.dumps(T1),
                                                      'created_at': 100})
    resource_redis.hset(f'video:{CH}:{VID2}', mapping={'video_id': VID2, 'title': 'V2', 'link': 'https://y/2',
                                                       'visibility': 'hidden', 'transcript': json.dumps(T1[:1]),
                                                       'created_at': 200})
    with flask_app.app_context():
        admin = {'Authorization': 'Bearer ' + create_access_token(identity=ADMIN)}
        user = {'Authorization': 'Bearer ' + create_access_token(identity=USER)}
    return flask_app.test_client(), admin, user, tmp_path


def _video(resource_redis, vid=VID):
    return resource_redis.hgetall(f'video:{CH}:{vid}')


# Channels

def test_channel_create_list_filter_get_and_update(env, resource_redis):
    client, admin, user, _ = env
    body = {'channels': [{'name': 'Two', 'id': 'ch2', 'image_url': 'j', 'link': 'l', 'language': 'zh', 'visibility': 'hidden'}]}
    assert client.post('/service/channel', headers=user, json=body).status_code == 403
    resp = client.post('/service/channel', headers=admin, json=body)
    assert resp.json == {'message': '1 channel(s) information saved or updated successfully'}
    assert client.post('/service/channel', headers=admin, json={'channels': [{'id': 'x'}]}).status_code == 400

    all_channels = client.get('/service/channel').json
    assert sorted(c['id'] for c in all_channels) == [CH, 'ch2']
    assert next(c for c in all_channels if c['id'] == CH)['videos'] == [VID, VID2]
    assert [c['id'] for c in client.get('/service/channel', query_string={'visibility': 'public'}).json] == [CH]
    assert [c['id'] for c in client.get('/service/channel', query_string={'language': 'zh'}).json] == ['ch2']

    assert client.put('/service/channel/ch2', headers=admin, json={'name': 'Two!', 'visibility': None}).status_code == 200
    got = client.get('/service/channel/ch2').json
    assert got['name'] == 'Two!' and got['visibility'] == 'hidden'
    assert client.get('/service/channel/nope').status_code == 404
    assert client.put('/service/channel/nope', headers=admin, json={'name': 'x'}).status_code == 404


# Videos

def test_video_lists(env):
    client, admin, user, _ = env
    by_channel = client.get(f'/service/video-list/{CH}', headers=admin).json
    videos = {v['video_id']: v for v in by_channel['videos']}
    assert videos[VID]['transcript'] == T1 and videos[VID]['created_at'] == 100 and videos[VID]['is_refined'] is False
    public = client.get(f'/service/video-list/{CH}', headers=user, query_string={'visibility': 'public'}).json
    assert [v['video_id'] for v in public['videos']] == [VID]
    # Users get transcripts only through the quota-checked transcript route
    assert 'transcript' not in public['videos'][0] and public['videos'][0]['title'] == 'V1'

    assert client.get('/service/video-list', headers=user).status_code == 403
    everything = client.get('/service/video-list', headers=admin).json
    assert [c['channel_id'] for c in everything] == [CH]
    assert sorted(v['video_id'] for v in everything[0]['videos']) == [VID, VID2]
    assert set(everything[0]['videos'][0]) == {
        'link', 'video_id', 'title', 'transcript', 'created_at',
        'is_refined', 'refined_at', 'refine_version', 'refine_method',
    }


def test_video_update_keeps_transcript(env, resource_redis):
    client, admin, user, _ = env
    resp = client.put(f'/service/video-list/{CH}/{VID}', headers=admin, json={'title': 'New', 'visibility': None})
    assert resp.status_code == 200
    saved = _video(resource_redis)
    assert saved['title'] == 'New' and saved['visibility'] == 'public' and json.loads(saved['transcript']) == T1
    assert int(saved['updated_at']) > 0
    assert client.put(f'/service/video-list/{CH}/nope', headers=admin, json={'title': 'x'}).status_code == 404


def test_random_video_only_picks_public(env):
    client, admin, user, _ = env
    for _ in range(5):
        resp = client.get('/service/random-video', headers=user).json
        assert resp['video']['video_id'] == VID and resp['total_available_videos'] == 1
        assert resp['video']['channel_name'] == 'One' and resp['video']['language'] == 'en'
    # The same grade the video lists show, cached on the video
    listed = client.get(f'/service/video-list/{CH}', headers=user).json['videos'][0]
    assert 'difficulty' in resp['video'] and resp['video']['difficulty'] == listed['difficulty']


def test_random_video_404_without_public_videos(env, resource_redis):
    client, admin, user, _ = env
    resource_redis.hset(f'video:{CH}:{VID}', 'visibility', 'hidden')
    assert client.get('/service/random-video', headers=user).status_code == 404


# Transcripts

def test_get_and_edit_transcript_items(env, resource_redis):
    from payments.plans import register_dictation_video
    client, admin, user, _ = env
    assert register_dictation_video(USER, CH, VID)
    got = client.get(f'/service/video-transcript/{CH}/{VID}', headers=user).json
    assert got == {'channel_id': CH, 'video_id': VID, 'title': 'V1', 'transcript': T1}
    assert client.get(f'/service/video-transcript/{CH}/nope', headers=user).status_code == 404

    item = {'index': 2, 'start': 2.0, 'end': 3.5, 'transcript': 'Goodbye'}
    assert client.put(f'/service/{CH}/{VID}/transcript', headers=admin, json=item).status_code == 200
    assert json.loads(_video(resource_redis)['transcript'])[2] == {'start': 2.0, 'end': 3.5, 'transcript': 'Goodbye'}
    assert client.put(f'/service/{CH}/{VID}/transcript', headers=admin, json={**item, 'index': 9}).status_code == 400


def test_full_update_keeps_original_and_restore_brings_it_back(env, resource_redis):
    client, admin, user, _ = env
    new = [{'start': 0.0, 'end': 3.0, 'transcript': 'All new'}]
    assert client.put(f'/service/{CH}/{VID}/full-transcript', headers=admin, json={'transcript': new}).status_code == 200
    assert client.put(f'/service/{CH}/{VID}/full-transcript', headers=admin, json={'transcript': T1[:1]}).status_code == 200
    saved = _video(resource_redis)
    assert json.loads(saved['original_transcript']) == T1 and json.loads(saved['transcript']) == T1[:1]

    restored = client.post(f'/service/{CH}/{VID}/restore-transcript', headers=admin).json
    assert restored == {'channel_id': CH, 'video_id': VID, 'title': 'V1', 'transcript': T1}
    assert 'original_transcript' not in _video(resource_redis)
    assert client.put(f'/service/{CH}/{VID}/full-transcript', headers=admin, json={'transcript': []}).status_code == 400


def test_restore_falls_back_to_srt_file(env, resource_redis):
    client, admin, user, uploads = env
    (uploads / f'{VID2}.srt').write_text("1\n00:00:01,000 --> 00:00:02,000\nFrom file\n")
    resp = client.post(f'/service/{CH}/{VID2}/restore-transcript', headers=admin)
    assert resp.status_code == 200 and resp.json['transcript'] == [{'start': 1.0, 'end': 2.0, 'transcript': 'From file'}]
    assert client.post(f'/service/{CH}/{VID}/restore-transcript', headers=admin).status_code == 404


def test_batch_transcript_update_and_restore(env, resource_redis):
    client, admin, user, _ = env
    new = [{'start': 0.0, 'end': 1.0, 'transcript': 'X'}]
    body = {'videos': [{'video_id': VID, 'transcript': new}, {'video_id': VID2, 'transcript': new}, {'video_id': 'nope', 'transcript': new}]}
    resp = client.put(f'/service/{CH}/batch-transcript-update', headers=admin, json=body).json
    assert (resp['success_count'], resp['error_count']) == (2, 1)
    assert [r['video_id'] for r in resp['results']] == ['nope', VID, VID2]
    assert json.loads(_video(resource_redis, VID2)['transcript']) == new

    resp = client.put(f'/service/{CH}/batch-restore-transcripts', headers=admin,
                      json={'videos': [{'video_id': VID}, {'video_id': VID2}]}).json
    assert (resp['success_count'], resp['error_count']) == (2, 0)
    assert json.loads(_video(resource_redis)['transcript']) == T1
    assert client.put(f'/service/{CH}/batch-restore-transcripts', headers=admin, json={'videos': []}).status_code == 400


def test_transcript_summary(env, resource_redis):
    client, admin, user, _ = env
    resource_redis.hset(f'video:{CH}:{VID}', mapping={'is_refined': 'true', 'refined_at': 5, 'updated_at': 7,
                                                      'original_transcript': '[]'})
    resp = client.get(f'/service/{CH}/transcript-summary', headers=admin).json
    assert resp['total_videos'] == 2
    assert resp['summaries'] == [
        {'video_id': VID, 'title': 'V1', 'transcript_count': 3, 'has_original': True, 'last_updated': 7,
         'is_refined': True, 'refined_at': 5, 'refine_method': None, 'refine_version': None},
        {'video_id': VID2, 'title': 'V2', 'transcript_count': 1, 'has_original': False, 'last_updated': None,
         'is_refined': False, 'refined_at': None, 'refine_method': None, 'refine_version': None},
    ]
    assert client.get(f'/service/{CH}/transcript-summary', headers=user).status_code == 403


def test_filters_save_get_and_apply(env, resource_redis):
    client, admin, user, _ = env
    assert client.get(f'/service/{CH}/transcript-filters', headers=user).json == {'channel_id': CH, 'filters': []}
    assert client.post(f'/service/{CH}/transcript-filters', headers=admin, json={'filters': ['um']}).status_code == 200
    assert client.get(f'/service/{CH}/transcript-filters', headers=user).json == {'channel_id': CH, 'filters': ['um']}

    resp = client.post(f'/service/{CH}/{VID}/apply-filters', headers=admin, json={'filters': ['UM']}).json
    # The emptied middle item is dropped and its time is given to the previous item
    assert resp['transcript'] == [{'start': 0.0, 'end': 2.0, 'transcript': 'Hello world'},
                                  {'start': 2.0, 'end': 3.0, 'transcript': 'Bye'}]
    assert resp['total_changes'] == 2 and resp['filter_stats'] == {'UM': 2}
    assert json.loads(_video(resource_redis)['original_transcript']) == T1
    assert client.post(f'/service/{CH}/nope/apply-filters', headers=admin, json={'filters': ['um']}).status_code == 404

    resp = client.post(f'/service/{CH}/batch-apply-filters', headers=admin,
                       json={'video_ids': [VID2, 'nope'], 'filters': ['hello']}).json
    assert (resp['success_count'], resp['error_count'], resp['filters_applied']) == (1, 1, 1)
    assert json.loads(_video(resource_redis, VID2)['transcript']) == [{'start': 0.0, 'end': 1.0, 'transcript': 'um world'}]


def test_first_item_emptied_moves_next_start(env):
    filtered, stats = transcript_routes.apply_filters_to_transcript(T1[1:], ['um'])
    assert filtered == [{'start': 1.0, 'end': 3.0, 'transcript': 'Bye'}] and stats == {'um': 1}


def test_mark_refined(env, resource_redis):
    client, admin, user, _ = env
    resp = client.post(f'/service/{CH}/{VID}/mark-refined', headers=admin, json={'is_refined': True}).json
    assert resp['is_refined'] is True
    status = client.get(f'/service/{CH}/{VID}/mark-refined', headers=user).json
    assert status['is_refined'] is True and status['refined_at'] > 0

    client.post(f'/service/{CH}/{VID}/mark-refined', headers=admin, json={'is_refined': False})
    assert client.get(f'/service/{CH}/{VID}/mark-refined', headers=user).json['refined_at'] is None
    assert 'refined_at' not in _video(resource_redis)
    assert client.get(f'/service/{CH}/nope/mark-refined', headers=user).status_code == 404


def test_review_marks_save_list_and_clear_on_refined(env, resource_redis):
    client, admin, user, _ = env
    url = f'/service/{CH}/{VID}/review-marks'
    assert client.get(url, headers=admin).json == {'marks': []}
    marks = [{'start': 2.0, 'end': 3.0, 'kinds': ['time', 'bogus'], 'detail': 'off'},
             {'start': 0.0, 'end': 1.0, 'kinds': ['missing'], 'detail': 'Whisper heard: x y'}]
    saved = client.put(url, headers=admin, json={'marks': marks}).json['marks']
    # Sorted by time, unknown kinds dropped
    assert [m['start'] for m in saved] == [0.0, 2.0] and saved[1]['kinds'] == ['time']
    assert client.get(url, headers=admin).json['marks'] == saved
    assert client.get(url, headers=user).status_code == 403
    assert client.put(url, headers=admin, json={'marks': [{'start': 'x', 'end': 1}]}).status_code == 400
    assert client.put(url, headers=admin, json={'marks': [{'start': 1, 'end': 2, 'kinds': []}]}).status_code == 400
    assert client.get(f'/service/{CH}/nope/review-marks', headers=admin).status_code == 404

    # The admin video list counts them; users never see them
    videos = {v['video_id']: v for v in client.get(f'/service/video-list/{CH}', headers=admin).json['videos']}
    assert videos[VID]['review_count'] == 2 and 'review_marks' not in videos[VID]
    assert 'review_count' not in videos[VID2]
    for v in client.get(f'/service/video-list/{CH}', headers=user).json['videos']:
        assert 'review_count' not in v and 'review_marks' not in v

    # Checked on a row: its mark goes to review_log, with who and when
    client.put(url, headers=admin, json={'marks': saved[1:]})
    log = json.loads(_video(resource_redis)['review_log'])
    assert [(m['start'], m['resolution'], m['by']) for m in log] == [(0.0, 'checked', ADMIN)] and log[0]['at'] > 0

    # Marking it refined means it was checked: the marks left are logged too
    client.post(f'/service/{CH}/{VID}/mark-refined', headers=admin, json={'is_refined': True})
    assert 'review_marks' not in _video(resource_redis)
    log = json.loads(_video(resource_redis)['review_log'])
    assert [(m['start'], m['resolution']) for m in log] == [(0.0, 'checked'), (2.0, 'refined')]
    client.put(url, headers=admin, json={'marks': saved})
    client.put(url, headers=admin, json={'marks': []})
    assert 'review_marks' not in _video(resource_redis)
    assert len(json.loads(_video(resource_redis)['review_log'])) == 4

    # Neither the log nor what auto-refine wrote reaches any page
    resource_redis.hset(f'video:{CH}:{VID}', 'auto_transcript', json.dumps(T1))
    for headers in (admin, user):
        for v in client.get(f'/service/video-list/{CH}', headers=headers).json['videos']:
            assert 'review_log' not in v and 'auto_transcript' not in v


def test_youtube_transcript_download(env):
    client, admin, user, _ = env
    with mock.patch.object(transcript_routes, 'download_transcript_from_youtube_transcript_api', return_value=T1):
        resp = client.post('/service/transcript', headers=admin, json={'url': f'https://www.youtube.com/watch?v={VID}'})
    assert resp.status_code == 200 and resp.json == T1
    assert client.post('/service/transcript', headers=admin, json={'url': 'https://example.test'}).status_code == 400


def test_library_videos_pages_sorts_and_joins_progress(env, redis, resource_redis):
    client, admin, user, _ = env
    resource_redis.hset(f'channel:ch2', mapping={'id': 'ch2', 'name': 'Alpha', 'image_url': 'a', 'visibility': 'public',
                                                 'language': 'en', 'videos': json.dumps(['vid00000003'])})
    resource_redis.hset('video:ch2:vid00000003', mapping={'video_id': 'vid00000003', 'title': 'V3', 'link': 'https://y/3',
                                                          'visibility': 'public', 'transcript': json.dumps(T1),
                                                          'created_at': 300})
    redis.hset(f'user:{USER}', 'dictation_progress', json.dumps({f'{CH}:{VID}': {'overallCompletion': 40}}))

    recent = client.get('/service/videos', headers=user).json
    # Hidden videos are left out; newest first; no transcripts; channel and progress attached
    assert [v['video_id'] for v in recent['videos']] == ['vid00000003', VID]
    assert recent['total'] == 2 and recent['next_offset'] is None
    assert 'transcript' not in recent['videos'][0]
    assert recent['videos'][1]['channel_name'] == 'One' and recent['videos'][1]['progress'] == 40
    assert recent['videos'][1]['started'] is True and recent['videos'][0]['started'] is False

    by_channel = client.get('/service/videos', headers=user, query_string={'sort': 'channel'}).json
    assert [v['channel_name'] for v in by_channel['videos']] == ['Alpha', 'One']
    by_progress = client.get('/service/videos', headers=user, query_string={'sort': 'progress'}).json
    assert by_progress['videos'][0]['video_id'] == VID
    # Opened on the quota at 0% is not started yet: it sorts with the untouched ones, newest first
    redis.hset(f'user:{USER}', 'dictation_progress', json.dumps({f'{CH}:{VID}': {'userInput': {}, 'overallCompletion': 0}}))
    opened = client.get('/service/videos', headers=user, query_string={'sort': 'progress'}).json['videos']
    assert [(v['video_id'], v['started']) for v in opened] == [('vid00000003', False), (VID, True)]
    redis.hset(f'user:{USER}', 'dictation_progress', json.dumps({f'{CH}:{VID}': {'overallCompletion': 40}}))

    page = client.get('/service/videos', headers=user, query_string={'limit': 1}).json
    assert len(page['videos']) == 1 and page['next_offset'] == 1
    rest = client.get('/service/videos', headers=user, query_string={'limit': 1, 'offset': 1}).json
    assert [v['video_id'] for v in rest['videos']] == [VID] and rest['next_offset'] is None

    # A Free user's videos not opened on the quota are locked; nothing is locked to an admin or signed out
    assert all(v['locked'] for v in recent['videos'])
    redis.hset(f'user:{USER}', 'quota', json.dumps({'cycle_init_time': 0, 'videos': [], 'history': [f'{CH}:{VID}']}))
    locked = {v['video_id']: v['locked'] for v in client.get('/service/videos', headers=user).json['videos']}
    assert locked == {VID: False, 'vid00000003': True}
    # Among the videos not started, the ones opened on the quota come first, though older
    redis.hset(f'user:{USER}', 'dictation_progress', json.dumps({f'{CH}:{VID}': {'userInput': {}, 'overallCompletion': 0}}))
    opened = client.get('/service/videos', headers=user, query_string={'sort': 'progress'}).json['videos']
    assert [v['video_id'] for v in opened] == [VID, 'vid00000003']
    assert not any(v['locked'] for v in client.get('/service/videos', headers=admin).json['videos'])
    assert not any(v['locked'] for v in client.get('/service/videos').json['videos'])

    assert client.get('/service/videos', headers=user, query_string={'language': 'zh'}).json['total'] == 0
    assert client.get('/service/videos', headers=user, query_string={'sort': 'nope'}).status_code == 400


def test_transcript_needs_the_video_opened_on_the_quota(env, redis):
    """With quota left, a free user still opens the video on it before getting the transcript."""
    from payments.plans import register_dictation_video
    client, _, user, _ = env
    resp = client.get(f'/service/video-transcript/{CH}/{VID}', headers=user)
    assert resp.status_code == 403 and resp.json['quota']['canProceed'] is True and resp.json['title'] == 'V1'
    assert 'transcript' not in resp.json
    assert register_dictation_video(USER, CH, VID)
    assert client.get(f'/service/video-transcript/{CH}/{VID}', headers=user).json['transcript'] == T1


def test_transcript_needs_dictation_quota(env, redis):
    """A free user who opened all their free videos gets videos they already dictated, not new ones."""
    from payments.plans import FREE_DICTATION_LIMIT
    client, admin, user, _ = env
    used = [f'{CH}:old{i}' for i in range(FREE_DICTATION_LIMIT)]
    redis.hset(f'user:{USER}', 'quota', json.dumps({
        'init_time': int(time.time() * 1000), 'cycle_init_time': int(time.time() * 1000),
        'videos': used, 'history': used}))
    resp = client.get(f'/service/video-transcript/{CH}/{VID}', headers=user)
    assert resp.status_code == 403 and resp.json['quota']['canProceed'] is False

    redis.hset(f'user:{USER}', 'quota', json.dumps({
        'init_time': int(time.time() * 1000), 'cycle_init_time': int(time.time() * 1000),
        'videos': used, 'history': used + [f'{CH}:{VID}']}))
    assert client.get(f'/service/video-transcript/{CH}/{VID}', headers=user).status_code == 200
    # Admins edit transcripts without a quota
    assert client.get(f'/service/video-transcript/{CH}/{VID2}', headers=admin).status_code == 200


def test_signed_out_visitors_browse_public_videos_only(env):
    client, _, _, _ = env
    # Even asking for every video, a visitor gets the public ones, without transcripts
    listed = client.get(f'/service/video-list/{CH}', query_string={'visibility': 'all'}).json['videos']
    assert [v['video_id'] for v in listed] == [VID] and 'transcript' not in listed[0]
    library = client.get('/service/videos').json
    assert [v['video_id'] for v in library['videos']] == [VID] and library['videos'][0]['progress'] == 0
    # Dictating still needs an account. Let flask-jwt-extended answer, as the app's error handlers do.
    client.application.config['PROPAGATE_EXCEPTIONS'] = True
    assert client.get(f'/service/video-transcript/{CH}/{VID}').status_code == 401
    assert client.get('/service/random-video').status_code == 401


def test_publishing_one_video_reveals_channel_without_touching_siblings(env, resource_redis):
    client, admin, user, _ = env
    resource_redis.hset(f'channel:{CH}', 'visibility', 'private')
    resource_redis.hset(f'video:{CH}:{VID}', 'visibility', 'private')
    other = _video(resource_redis, VID2)
    path = f'/service/video-list/{CH}/{VID}'
    assert client.put(path, headers=user, json={'visibility': 'public'}).status_code == 403
    assert client.put(path, headers=admin, json={'title': 'Rename'}).status_code == 200
    assert resource_redis.hget(f'channel:{CH}', 'visibility') == 'private'
    response = client.put(path, headers=admin, json={'visibility': 'public'})
    assert response.status_code == 200
    assert response.json['channel_visibility'] == response.json['visibility'] == 'public'
    assert [v['video_id'] for v in client.get('/service/videos').json['videos']] == [VID]
    assert _video(resource_redis, VID2) == other
    assert client.put(path, headers=admin, json={'visibility': 'private'}).status_code == 200
    assert resource_redis.hget(f'channel:{CH}', 'visibility') == 'public'
    assert _video(resource_redis, VID2) == other


def test_orphan_cannot_partially_publish(env, resource_redis):
    client, admin, _, _ = env
    resource_redis.delete(f'channel:{CH}')
    before = _video(resource_redis, VID2)
    r = client.put(f'/service/video-list/{CH}/{VID2}', headers=admin, json={'visibility': 'public'})
    assert r.status_code == 404 and before == _video(resource_redis, VID2)
    assert not resource_redis.exists(f'channel:{CH}')


def test_editions_survive_admin_edits_and_rollbacks(env, resource_redis, redis):
    from content.difficulty import transcript_hash
    from payments.plans import register_dictation_video
    from users import progress_service
    from users.errors import UserError

    client, admin, user, _ = env
    first = transcript_hash(_video(resource_redis)['transcript'])
    assert register_dictation_video(USER, CH, VID)
    records = {f'{CH}:{VID}': {'userInput': {'2': 'Bye'}, 'overallCompletion': 33, 'currentTime': 12345},
               'other:other': {'userInput': {'0': 'hello'}, 'overallCompletion': 100, 'currentTime': 123}}
    redis.hset(f'user:{USER}', 'dictation_progress', json.dumps(records))
    old_user = redis.hgetall(f'user:{USER}')
    uri = f'/service/{CH}/{VID}'
    learn = f'/service/video-transcript/{CH}/{VID}'
    versions = uri + '/transcript-versions'
    put = uri + '/full-transcript'
    merged = [{'start': 0.0, 'end': 3.0, 'transcript': 'A different sentence.'}]
    result = client.put(put, headers=admin, json={'transcript': merged, 'expected': first})
    second = result.json['transcriptVersion']
    assert second != first
    assert client.get(versions, headers=user).status_code == 403
    assert client.get(learn + '?editing=1', headers=user).status_code == 403
    assert client.get(learn + '?versioned=1', headers=user).json['transcriptVersion'] == first
    assert client.get(learn, headers=user).json['transcript'] == T1
    assert client.get(learn + '?editing=1', headers=admin).json['transcript'] == merged
    progress_service.init_video_progress(ADMIN, CH, VID)
    assert client.get(learn, headers=admin).json['transcript'] == merged
    assert client.put(put, headers=admin, json={'transcript': T1, 'expected': first}).status_code == 409
    assert len(client.get(versions, headers=admin).json['editions']) == 2
    assert client.put(versions, headers=admin, json={'version': first, 'expected': second}).status_code == 200
    assert client.put(versions, headers=admin, json={'version': first, 'expected': second}).status_code == 409
    assert client.get(learn, headers=admin).json['transcript'] == merged
    assert client.get(learn + '?editing=1', headers=admin).json['transcript'] == T1
    assert client.get(learn, headers=user).json['transcript'] == T1
    attempt = dict(channelId=CH, videoId=VID, userInput={'2': 'Bye'}, overallCompletion=40,
                   duration=32, currentTime=12346, transcriptVersion=second)
    with pytest.raises(UserError) as exc:
        progress_service.save_progress(USER, attempt)
    assert exc.value.status == 409
    assert redis.hgetall(f'user:{USER}') == old_user
    progress_service.save_progress(USER, {**attempt, 'transcriptVersion': first})
    progress = json.loads(redis.hget(f'user:{USER}', 'dictation_progress'))
    assert progress['other:other'] == records['other:other']
    assert progress[f'{CH}:{VID}']['transcriptVersion'] == first


def test_reading_a_version_and_saving_after_concurrent_publication(env, resource_redis):
    from content import transcript_versions as vt
    from content.errors import ContentError
    client, admin, _, _ = env
    initial = _video(resource_redis)
    updated = json.dumps(T1[:2])
    vt.publish(CH, VID, updated, previous=initial['transcript'], source='refine', expected_record=initial)
    with pytest.raises(ContentError):
        vt.publish(CH, VID, json.dumps(T1[:1]), previous=initial['transcript'], source='refine')
    assert _video(resource_redis)['transcript'] == updated
    # An authorized in-flight read of the previous video may safely finish after publication.
    assert vt.for_learner(ADMIN, CH, VID, initial)['transcript'] == initial['transcript']
    assert client.get(f'/service/video-transcript/{CH}/{VID}', headers=admin).json['transcript'] == T1
    assert _video(resource_redis)['transcript'] == updated


def test_refinement_provenance_across_endpoints_and_revisions(env, resource_redis):
    from content.difficulty import transcript_hash

    client, admin, user, _ = env
    url = f'/service/{CH}/{VID}/mark-refined'
    first = transcript_hash(_video(resource_redis)['transcript'])
    fields = {'is_refined': True, 'refine_version': 'v6.2', 'refine_method': 'auto'}
    assert client.post(url, headers=user, json=fields).status_code == 403
    response = client.post(url, headers=admin, json={**fields, 'expected': first}).json
    fields['refined_at'] = response['refined_at']
    assert fields['refined_at'] > 0
    for record in (
        response, client.get(url, headers=user).json,
        client.get(f'/service/{CH}/transcript-summary', headers=admin).json['summaries'][0],
        next(v for v in client.get(f'/service/video-list/{CH}', headers=admin).json['videos']
             if v['video_id'] == VID),
        next(v for v in client.get('/service/video-list', headers=admin).json[0]['videos']
             if v['video_id'] == VID),
    ):
        assert {k: record[k] for k in fields} == fields

    # A title change cannot relabel the transcript, even with an injected flag.
    assert client.put(f'/service/video-list/{CH}/{VID}', headers=admin, json={
        'title': 'Renamed', 'refine_version': 'v99', 'refine_method': 'manual', 'is_refined': False
    }).status_code == 200
    assert client.get(url, headers=user).json['refine_version'] == 'v6.2'
    put = f'/service/{CH}/{VID}/full-transcript'
    assert client.put(put, headers=admin, json={'transcript': T1}).status_code == 200
    assert client.get(url, headers=user).json['refined_at'] == fields['refined_at']
    second = client.put(put, headers=admin, json={'transcript': T1[:2]}).json['transcriptVersion']
    status = client.get(url, headers=user).json
    assert not status['is_refined'] and status['refined_at'] is None
    assert status['refine_method'] == 'hybrid' and status['refine_version'] == 'v6.2'
    before = _video(resource_redis)
    assert client.post(url, headers=admin, json={'is_refined': True, 'expected': first}).status_code == 409
    assert _video(resource_redis) == before
    accepted = client.post(url, headers=admin, json={'is_refined': True, 'expected': second}).json
    assert accepted['refine_method'] == 'hybrid' and accepted['refine_version'] == 'v6.2'
    cleared = client.post(url, headers=admin, json={'is_refined': False}).json
    assert cleared['refined_at'] is None and cleared['refine_method'] == 'hybrid'
    assert client.put(f'/service/{CH}/{VID}/transcript-versions', headers=admin,
                      json={'version': first, 'expected': second}).status_code == 200
    restored = client.get(url, headers=user).json
    assert restored['refine_method'] is None and restored['refine_version'] is None
    assert not restored['is_refined'] and restored['refined_at'] is None


@pytest.mark.parametrize('body', [
    {}, [], {'is_refined': 'false'}, {'is_refined': 1}, {'is_refined': None},
    {'is_refined': True, 'refine_version': 'v6.2', 'refine_method': 'manual'},
    {'is_refined': True, 'refine_version': '6.x', 'refine_method': 'auto'},
    {'is_refined': True, 'refine_method': 'other'}, {'is_refined': True, 'refine_method': []},
    {'is_refined': False, 'refine_method': 'manual'}, {'is_refined': True, 'expected': 0},
])
def test_bad_refinement_request_is_read_only(env, resource_redis, body):
    client, admin, _, _ = env
    before = _video(resource_redis)
    assert client.post(f'/service/{CH}/{VID}/mark-refined', headers=admin, json=body).status_code == 400
    assert _video(resource_redis) == before


def test_manual_acceptance_and_auto_publication(env, resource_redis):
    from content import transcript_versions

    client, admin, _, _ = env
    url = f'/service/{CH}/{VID}/mark-refined'
    accepted = client.post(url, headers=admin, json={'is_refined': True}).json
    assert accepted['refine_method'] == 'manual' and accepted['refine_version'] is None
    first = _video(resource_redis)
    transcript_versions.publish(CH, VID, json.dumps(T1, indent=2), previous=first['transcript'], source='admin')
    assert _video(resource_redis)['refined_at'] == first['refined_at']
    transcript_versions.publish(CH, VID, json.dumps(T1[:2]), previous=_video(resource_redis)['transcript'],
                                source='Auto Refine v6.2')
    status = client.get(url, headers=admin).json
    assert status['refine_method'] == 'auto' and status['refine_version'] == 'v6.2'
    assert status['refined_at'] is None and not status['is_refined']
    status = client.post(url, headers=admin, json={'is_refined': True}).json
    assert status['refine_method'] == 'hybrid' and status['refine_version'] == 'v6.2'
