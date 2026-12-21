"""POST /video-list (batch upload with SRT files) and DELETE /video-list/<channel>/<video>."""
import io
import json

import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from flask_restx import Api

from content import channel, repository  # noqa: F401  channel registers routes on ns
from content.namespace import ns

ADMIN_EMAIL = 'admin@example.test'
CHANNEL_ID = 'test_channel'
SRT = "1\n00:00:01,000 --> 00:00:02,500\nHello world\n\n2\n00:00:03,000 --> 00:00:04,000\nSecond line\n"


@pytest.fixture
def service_client(redis, resource_redis, tmp_path, monkeypatch):
    monkeypatch.setenv('UPLOADS_DIR', str(tmp_path))
    flask_app = Flask(__name__)
    flask_app.config['JWT_SECRET_KEY'] = 'test-secret-key-with-enough-length!!'
    JWTManager(flask_app)
    Api(flask_app).add_namespace(ns, path='/service')
    redis.hset(f'user:{ADMIN_EMAIL}', mapping={'role': 'Admin'})
    with flask_app.app_context():
        headers = {'Authorization': 'Bearer ' + create_access_token(identity=ADMIN_EMAIL)}
    resource_redis.hset(f'channel:{CHANNEL_ID}', mapping={'id': CHANNEL_ID, 'name': 'Test'})
    return flask_app.test_client(), headers


def _vid(i):
    return f'vid{i:08d}'  # 11 chars, a valid YouTube ID


def _upload(client, headers, videos, files):
    form = {'data': json.dumps(videos)}
    form['transcript_files'] = [  # type: ignore[assignment]
        (io.BytesIO(SRT.encode()), name) for name in files]
    return client.post('/service/video-list', headers=headers, data=form, content_type='multipart/form-data')


def _video(i, **kw):
    return {'channel_id': CHANNEL_ID, 'video_link': f'https://www.youtube.com/watch?v={_vid(i)}', 'title': f'T{i}', **kw}


def _channel_videos(resource_redis):
    return json.loads(resource_redis.hget(f'channel:{CHANNEL_ID}', 'videos') or '[]')


def test_batch_upload_saves_every_video_and_channel_list(service_client, resource_redis):
    client, headers = service_client
    n = 12
    resp = _upload(client, headers, [_video(i) for i in range(n)], [f'{_vid(i)}.srt' for i in range(n)])
    assert resp.status_code == 200, resp.json
    body = resp.json
    assert (body['message'], body['success_count'], body['error_count'], body['total_videos']) == ('success', n, 0, n)
    assert [r['video_id'] for r in body['results']] == sorted(_vid(i) for i in range(n))
    assert all(r['transcript_source'] == 'uploaded_srt' and r['transcript_count'] == 2 for r in body['results'])
    # Concurrent workers must not overwrite each other's additions to the channel list
    assert sorted(_channel_videos(resource_redis)) == sorted(_vid(i) for i in range(n))
    saved = resource_redis.hgetall(f'video:{CHANNEL_ID}:{_vid(0)}')
    assert saved['is_refined'] == 'false' and 'refined_at' not in saved
    assert saved['refine_method'] == saved['refine_version'] == ''
    assert saved['title'] == 'T0' and saved['visibility'] == 'hidden' and saved['link'].endswith(_vid(0))
    assert json.loads(saved['transcript']) == [
        {'start': 1.0, 'end': 2.5, 'transcript': 'Hello world'},
        {'start': 3.0, 'end': 4.0, 'transcript': 'Second line'},
    ]


def test_batch_upload_reports_per_video_errors(service_client, resource_redis):
    client, headers = service_client
    resource_redis.hset(f'video:{CHANNEL_ID}:{_vid(1)}', 'title', 'existing')
    videos = [
        _video(0),                                   # ok
        _video(1),                                   # duplicate
        _video(2),                                   # no SRT file
        _video(3, title=''),                         # no title
        _video(4, channel_id='missing_channel'),     # unknown channel
        {'channel_id': CHANNEL_ID, 'video_link': 'https://example.test/x'},  # bad URL
        _video(6, visibility='public'),              # ok, explicit visibility
    ]
    files = [f'{_vid(i)}.srt' for i in (0, 1, 3, 4, 6)] + ['notes.txt', 'bad id!.srt']
    resp = _upload(client, headers, videos, files)
    assert resp.status_code == 200, resp.json
    body = resp.json
    assert body['message'] == 'partially success'
    assert body['duplicate_video_ids'] == [_vid(1)]
    assert (body['success_count'], body['error_count'], body['total_videos']) == (2, 4, 7)
    messages = sorted(r['message'] for r in body['results'])
    assert messages == sorted([
        f'Video {_vid(0)} saved successfully for channel {CHANNEL_ID}',
        f'Video {_vid(1)} already exists in channel {CHANNEL_ID}',
        f'SRT file is required for video {_vid(2)}',
        f'Title is required for video {_vid(3)}',
        'Channel with id missing_channel does not exist.',
        'Invalid YouTube URL: https://example.test/x',
        f'Video {_vid(6)} saved successfully for channel {CHANNEL_ID}',
    ])
    assert sorted(_channel_videos(resource_redis)) == [_vid(0), _vid(6)]
    assert resource_redis.hget(f'video:{CHANNEL_ID}:{_vid(6)}', 'visibility') == 'public'


def test_batch_upload_rejects_empty_data(service_client):
    client, headers = service_client
    resp = _upload(client, headers, [], [])
    assert resp.status_code == 400


def test_batch_upload_requires_admin(service_client, redis):
    client, headers = service_client
    redis.hset(f'user:{ADMIN_EMAIL}', 'role', 'User')
    resp = _upload(client, headers, [_video(0)], [f'{_vid(0)}.srt'])
    assert resp.status_code == 403


def test_delete_video_removes_it_from_channel_list_and_progress(service_client, resource_redis, redis):
    client, headers = service_client
    _upload(client, headers, [_video(0), _video(1)], [f'{_vid(0)}.srt', f'{_vid(1)}.srt'])
    redis.hset('user:someone@example.test', 'dictation_progress',
               json.dumps({f'{CHANNEL_ID}:{_vid(0)}': {'x': 1}, f'{CHANNEL_ID}:{_vid(1)}': {'x': 2}}))
    resp = client.delete(f'/service/video-list/{CHANNEL_ID}/{_vid(0)}', headers=headers)
    assert resp.status_code == 200, resp.json
    assert _channel_videos(resource_redis) == [_vid(1)]
    assert not resource_redis.exists(f'video:{CHANNEL_ID}:{_vid(0)}')
    assert list(json.loads(redis.hget('user:someone@example.test', 'dictation_progress'))) == [f'{CHANNEL_ID}:{_vid(1)}']


def test_concurrent_upload_does_not_lose_channel_list_entries(service_client, resource_redis, monkeypatch):
    """Workers append to the same channel list; a slow read must not let one overwrite another."""
    import time
    import types
    client, headers = service_client

    def slow_loads(raw, *a, **kw):
        time.sleep(0.02)  # widen the gap between reading the list and writing it back
        return json.loads(raw, *a, **kw)

    monkeypatch.setattr(repository, 'json', types.SimpleNamespace(loads=slow_loads, dumps=json.dumps))
    n = 10
    resp = _upload(client, headers, [_video(i) for i in range(n)], [f'{_vid(i)}.srt' for i in range(n)])
    assert resp.json['success_count'] == n
    assert sorted(_channel_videos(resource_redis)) == sorted(_vid(i) for i in range(n))


def test_batch_visibility_update_changes_every_video(service_client, resource_redis):
    client, headers = service_client
    _upload(client, headers, [_video(0), _video(1), _video(2)], [f'{_vid(i)}.srt' for i in range(3)])
    resp = client.put(f'/service/{CHANNEL_ID}/batch-visibility-update', headers=headers, json={'visibility': 'public'})
    assert resp.status_code == 200, resp.json
    body = resp.json
    assert (body['success_count'], body['error_count'], body['total_videos']) == (3, 0, 3)
    assert [r['video_id'] for r in body['results']] == [_vid(0), _vid(1), _vid(2)]
    assert all(resource_redis.hget(f'video:{CHANNEL_ID}:{_vid(i)}', 'visibility') == 'public' for i in range(3))


def test_public_upload_and_bulk_publication_promote_private_channel(service_client, resource_redis):
    client, headers = service_client
    ck = f'channel:{CHANNEL_ID}'
    resource_redis.hset(ck, 'visibility', 'private')
    result = _upload(client, headers, [_video(0, visibility='public')], [f'{_vid(0)}.srt'])
    assert result.status_code == 200
    assert resource_redis.hget(ck, 'visibility') == 'public'
    resource_redis.hset(ck, 'visibility', 'private')
    r = client.put(f'/service/{CHANNEL_ID}/batch-visibility-update', headers=headers, json={'visibility': 'public'})
    assert r.status_code == 200 and r.json['success_count'] == 1
    assert r.json['channel_visibility'] == 'public'
