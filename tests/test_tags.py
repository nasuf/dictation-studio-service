"""Topic tags: the model's picks are kept only from the fixed list, the batch job tags what has no tags,
a new overview tags its video, and the all-videos list filters and counts by tag."""
import json

import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from flask_restx import Api

import content.channel  # noqa: F401  registers routes on ns
from content import tags
from content.difficulty import transcript_hash
from content.namespace import ns
from insights import generator, repository as insights_repository
from jobs import tag_videos

CH = 'ch1'
ADMIN = 'admin@example.test'
TRANSCRIPT = [{'start': 0.0, 'end': 1.0, 'transcript': 'Owls hunt at night.'}]


def _video(resource_redis, video_id, title, created_at, **fields):
    resource_redis.hset(f'video:{CH}:{video_id}', mapping={
        'video_id': video_id, 'title': title, 'link': f'https://y/{video_id}', 'visibility': 'public',
        'transcript': json.dumps(TRANSCRIPT), 'created_at': created_at, **fields})


@pytest.fixture
def env(redis, resource_redis):
    flask_app = Flask(__name__)
    flask_app.config['JWT_SECRET_KEY'] = 'test-secret-key-with-enough-length!!'
    JWTManager(flask_app)
    Api(flask_app).add_namespace(ns, path='/service')
    redis.hset(f'user:{ADMIN}', mapping={'role': 'Admin'})
    resource_redis.hset(f'channel:{CH}', mapping={'id': CH, 'name': 'One', 'image_url': 'i', 'visibility': 'public',
                                                   'language': 'en', 'videos': json.dumps(['v1', 'v2', 'v3'])})
    _video(resource_redis, 'v1', 'Owls', 100, tags=json.dumps(['nature_animals', 'science_tech']))
    _video(resource_redis, 'v2', 'Bread', 200, tags=json.dumps(['food', 'daily_life']))
    _video(resource_redis, 'v3', 'Untagged', 300)
    with flask_app.app_context():
        admin = {'Authorization': 'Bearer ' + create_access_token(identity=ADMIN)}
    return flask_app.test_client(), admin


@pytest.fixture
def model(monkeypatch):
    """The tagging model: replies with what `replies` holds next; records each user message."""
    calls = []
    replies = []

    def fake_chat(api_key, system, user):
        assert system is tags.TAG_SYSTEM
        calls.append(user)
        return {'tags': replies.pop(0) if replies else ['food', 'daily_life']}, {'prompt_tokens': 10}

    monkeypatch.setattr(tags, '_chat', fake_chat)
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'k')
    return calls, replies


def test_only_known_tags_are_kept_in_order_and_at_most_three():
    assert tags.clean(['food', 'cooking', 'food', 'daily_life', 'travel_geography', 'mind_brain']) == \
        ['food', 'daily_life', 'travel_geography']
    assert tags.clean('food') == [] and tags.clean(None) == []
    assert tags.stored({'tags': 'not json'}) == [] and tags.stored({}) == []


def test_a_reply_without_any_known_tag_is_an_error(model):
    calls, replies = model
    replies.append(['cooking', 'Food'])
    with pytest.raises(generator.GenerationError):
        tags.pick('Bread', {'summary': 'How bread is made.'})


def test_the_job_tags_untagged_videos_from_the_overview_or_else_the_transcript(env, resource_redis, model):
    calls, replies = model
    insights_repository.save_insight(CH, 'v3', transcript_hash(json.dumps(TRANSCRIPT)), 'en', 'm',
                                     {'summary': 'Why owls are silent.', 'topics': ['owls']}, [], {})
    insights_repository.save_insight(CH, 'v3', 'old', 'en', 'm', {'summary': 'Superseded overview.'}, [], {})
    replies.append(['nature_animals', 'bogus', 'science_tech'])

    assert tag_videos.main([]) == 0
    # Only v3 had no tags; it went from its overview, and the unknown tag was dropped
    assert len(calls) == 1 and 'Summary: Why owls are silent.' in calls[0] and 'Keywords: owls' in calls[0]
    assert tags.stored(resource_redis.hgetall(f'video:{CH}:v3')) == ['nature_animals', 'science_tech']
    assert tags.stored(resource_redis.hgetall(f'video:{CH}:v1')) == ['nature_animals', 'science_tech']

    # Nothing left to tag; --retag tags everything again, from the transcript where there is no overview
    assert tag_videos.main([]) == 0 and len(calls) == 1
    assert tag_videos.main(['--retag']) == 0 and len(calls) == 4
    assert any('Start of the subtitles: Owls hunt at night.' in c for c in calls)


def test_a_new_overview_tags_a_video_that_has_no_tags(env, resource_redis, model):
    calls, _ = model
    tags.tag_if_untagged(CH, 'v3', 'Untagged', {'summary': 'Baking.'})
    assert tags.stored(resource_redis.hgetall(f'video:{CH}:v3')) == ['food', 'daily_life']
    # Tagged already (by hand or before): left alone
    tags.tag_if_untagged(CH, 'v1', 'Owls', {'summary': 'Owls.'})
    assert len(calls) == 1 and tags.stored(resource_redis.hgetall(f'video:{CH}:v1'))[0] == 'nature_animals'


def test_a_failed_tagging_does_not_fail_the_overview(env, resource_redis, monkeypatch):
    monkeypatch.setattr(tags, '_chat', lambda *a: (_ for _ in ()).throw(generator.GenerationError('down')))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'k')
    tags.tag_if_untagged(CH, 'v3', 'Untagged', {'summary': 'Baking.'})
    assert tags.stored(resource_redis.hgetall(f'video:{CH}:v3')) == []


def test_the_library_filters_by_any_of_the_tags_and_counts_them(env):
    client, _ = env
    everything = client.get('/service/videos').json
    assert everything['total'] == 3
    assert everything['tags'] == {'nature_animals': 1, 'science_tech': 1, 'food': 1, 'daily_life': 1}
    assert {v['video_id']: v['tags'] for v in everything['videos']}['v3'] == []

    food = client.get('/service/videos', query_string={'tags': 'food'}).json
    assert [v['video_id'] for v in food['videos']] == ['v2'] and food['total'] == 1
    # The counts don't depend on the tags chosen, so every tag can still be added
    assert food['tags'] == everything['tags']
    either = client.get('/service/videos', query_string={'tags': 'food,science_tech'}).json
    assert [v['video_id'] for v in either['videos']] == ['v2', 'v1']
    assert client.get('/service/videos', query_string={'tags': 'nope'}).json['total'] == 0


def test_an_admin_sets_a_videos_tags(env, resource_redis):
    client, admin = env
    url = f'/service/video-list/{CH}/v3'
    assert client.put(url, headers=admin, json={'tags': ['food', 'travel_geography']}).status_code == 200
    assert tags.stored(resource_redis.hgetall(f'video:{CH}:v3')) == ['food', 'travel_geography']
    assert client.put(url, headers=admin, json={'tags': ['food', 'cooking']}).status_code == 400
    assert client.put(url, headers=admin, json={'tags': 'food'}).status_code == 400
    # Clearing them is allowed; the other fields stay
    assert client.put(url, headers=admin, json={'tags': []}).status_code == 200
    video = resource_redis.hgetall(f'video:{CH}:v3')
    assert tags.stored(video) == [] and video['title'] == 'Untagged'


def test_the_library_grades_without_reading_transcripts_again(env, resource_redis, monkeypatch):
    from content import repository, transcript_versions
    client, _ = env
    first = client.get('/service/videos?language=en').json['videos']
    graded = resource_redis.hget(f'video:{CH}:v1', 'difficulty')
    assert graded and not any('transcript' in v or 'original_transcript' in v for v in first)

    with monkeypatch.context() as patch:
        patch.setattr(repository, 'get_video', lambda *_: pytest.fail('a graded video needs no transcript'))
        assert client.get('/service/videos?language=en').json['videos'] == first

    # A changed transcript drops the grade, so the next list grades the new text
    video = repository.get_video(CH, 'v1')
    transcript_versions.publish(CH, 'v1', json.dumps([{'start': 0.0, 'end': 1.0, 'transcript': 'Bats too.'}]),
                                previous=video['transcript'], source='admin')
    assert resource_redis.hget(f'video:{CH}:v1', 'difficulty') is None
    client.get('/service/videos?language=en')
    assert resource_redis.hget(f'video:{CH}:v1', 'difficulty') not in (None, graded)


def test_the_library_keeps_to_public_videos_of_public_channels(env, resource_redis):
    client, _ = env
    resource_redis.hset(f'video:{CH}:v2', 'visibility', 'private')
    resource_redis.hset('channel:ch2', mapping={'id': 'ch2', 'name': 'Two', 'image_url': 'i', 'visibility': 'private',
                                                 'language': 'en', 'videos': json.dumps(['v9'])})
    resource_redis.hset('video:ch2:v9', mapping={'video_id': 'v9', 'title': 'Hidden', 'visibility': 'public',
                                                  'transcript': json.dumps(TRANSCRIPT), 'created_at': 1})
    assert {v['video_id'] for v in client.get('/service/videos').json['videos']} == {'v1', 'v3'}


def test_other_languages_show_the_estimated_level_and_keep_it_when_the_text_changes(env, resource_redis):
    from content import difficulty, repository, transcript_versions
    client, _ = env
    resource_redis.hset(f'channel:{CH}', 'language', 'ko')
    level = lambda: {v['video_id']: v['difficulty'] for v in client.get('/service/videos?language=ko').json['videos']}
    assert level() == {'v1': None, 'v2': None, 'v3': None}

    resource_redis.hset(f'video:{CH}:v1', difficulty.ESTIMATE, '3')
    resource_redis.hdel(f'video:{CH}:v1', 'difficulty')
    assert level()['v1'] == {'level': 3, 'estimated': True}
    assert [v['video_id'] for v in client.get('/service/videos?language=ko&sort=difficulty').json['videos']][0] == 'v1'
    transcript_versions.publish(CH, 'v1', json.dumps([{'start': 0.0, 'end': 1.0, 'transcript': '안녕하세요.'}]),
                                previous=repository.get_video(CH, 'v1')['transcript'], source='admin')
    assert level()['v1'] == {'level': 3, 'estimated': True}

    # English is measured, whatever a model thinks; nonsense is no level
    assert 'estimated' not in (difficulty.grade(TRANSCRIPT * 30, 'en', estimate='1') or {})
    assert difficulty.grade(TRANSCRIPT, 'ko', estimate='9') is None
