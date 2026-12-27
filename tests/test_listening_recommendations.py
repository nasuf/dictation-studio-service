import json

import pytest

from insights import coach_repository, generator, listening_recommendations as picks

EMAIL = 'learner@example.test'


def add(
    redis,
    vid,
    level,
    text='They paid fifteen dollars.',
    *,
    ch='course',
    language='en',
    public=True,
    public_channel=True,
):
    channel = f'channel:{ch}'
    videos = json.loads(redis.hget(channel, 'videos') or '[]')
    redis.hset(
        channel,
        mapping={
            'visibility': 'public' if public_channel else 'private',
            'language': language,
            'name': f'Channel {ch}',
            'image_url': f'https://img.test/{ch}=s800-c',
            'videos': json.dumps(videos + [vid]),
        },
    )
    redis.hset(
        f'video:{ch}:{vid}',
        mapping={
            'visibility': 'public' if public else 'private',
            'title': f'Clip {vid}',
            'difficulty': json.dumps({'grade': {'level': level}}),
            'transcript': json.dumps([{'transcript': text, 'start': 0, 'end': 3}]),
        },
    )


@pytest.fixture
def report(resource_redis, monkeypatch):
    monkeypatch.setattr(generator, '_chat', lambda *_a, **_kw: pytest.fail('No generation for recommendations'))
    add(resource_redis, 'old', 3)
    return {
        'language': 'en',
        'sources': [{'video_id': 'old', 'channel_id': 'course'}],
        'content': {'focus': [{'key': 'numbers'}], 'comparison': None},
    }


@pytest.mark.parametrize(('current', 'previous', 'target'), [(90, 80, 4), (60, 72, 2), (79, 72, 3), (84, 85, 3)])
def test_adjust_only_one_level_on_comparable_first_attempts(report, resource_redis, current, previous, target):
    report['content']['comparison'] = dict(level=3, previous=previous, current=current)
    for n in range(1, 6):
        add(resource_redis, f'level{n}', n)
    result = picks.recommend(EMAIL, report, 'words')['items']
    assert len(result) == 3 and result[0]['level'] == target
    assert all(item['mode'] == 'words' and item['skill'] == 'numbers' for item in result)
    assert all(abs(item['level'] - target) <= 1 for item in result)


def test_combined_uses_each_modes_difficulty_and_only_evidenced_skills(report, resource_redis):
    report['content'].update(
        views={
            'combined': {'focus': [{'mode': 'semantic', 'key': 'condition'}, {'mode': 'words', 'key': 'numbers'}]},
            'words': {'focus': [{'mode': 'words', 'key': 'nearMisses'}]},
        },
        comparison=dict(level=3, current=90, previous=74),
        semantic={'comparison': dict(level=3, current=60, previous=80)},
    )
    add(resource_redis, 'condition', 2, 'Only if you have permission.')
    add(resource_redis, 'cost', 4)
    add(resource_redis, 'neutral', 3, 'This is a book.')
    result = picks.recommend(EMAIL, report, 'combined')['items']
    assert [(item['mode'], item.get('skill'), item['videoId']) for item in result] == [
        ('semantic', 'condition', 'condition'),
        ('words', 'numbers', 'cost'),
        ('semantic', None, 'neutral'),
    ]
    assert picks.recommend(EMAIL, report, 'semantic') == {'items': []}
    assert all('skill' not in item for item in picks.recommend(EMAIL, report, 'words')['items'])


def test_excludes_saved_retold_reviewed_invisible_duplicate_and_wrong_language(report, resource_redis, redis, pg):
    add(resource_redis, 'hidden', 3, public=False)
    add(resource_redis, 'private', 3, ch='private', public_channel=False)
    add(resource_redis, 'other-language', 3, ch='japanese', language='ja')
    for vid in ('saved', 'retold', 'drill', 'finished', 'retried', 'fresh', 'empty'):
        add(resource_redis, vid, 3, text='' if vid == 'empty' else 'I spent fifteen dollars.')
    add(resource_redis, 'fresh', 3, ch='mirror')
    add(resource_redis, 'old', 3, ch='mirror')
    redis.hset(f'user:{EMAIL}', 'dictation_progress', json.dumps({'course:finished': {'overallCompletion': 100}}))
    coach_repository.record(
        EMAIL,
        'unrelated',
        'drill',
        'version',
        'en',
        3,
        [
            {
                'id': 'review',
                'idx': 1,
                'mode': 'words',
                'units': 3,
                'score': 100,
                'skills': [],
                'errors': [],
                'impact': False,
                'review': True,
            }
        ],
    )
    pg.execute("insert into ai.semantic_sessions(email,channel_id,video_id) values(%s,'ch','retold')", (EMAIL,))
    pg.execute(
        """insert into ai.listening_saved(email,channel_id,video_id,transcript_hash,language,sentence_index,
               mode,score,units,skills,errors,impact) values(%s,'ch','saved','v','en',0,'words',50,5,'{}','{}',false)
               """,
        (EMAIL,),
    )
    pg.execute(
        """insert into ai.listening_retries(email,channel_id,video_id,transcript_hash,sentence_index,
               signature,state) values(%s,'ch','retried','v',0,'sample','ready')""",
        (EMAIL,),
    )
    pg.execute("insert into ai.semantic_sessions(email,channel_id,video_id) values('stranger','course','fresh')")
    keys = set(resource_redis.keys('*'))
    before = redis.hgetall(f'user:{EMAIL}')
    result = picks.recommend(EMAIL, report, 'words')['items']
    assert [v['videoId'] for v in result] == ['fresh']
    assert set(resource_redis.keys('*')) == keys and redis.hgetall(f'user:{EMAIL}') == before
    assert pg.execute("select count(*) as n from billing.ai_usage").fetchone()['n'] == 0
    assert pg.execute("select count(*) as n from ai.video_insights").fetchone()['n'] == 0


def test_japanese_source_without_a_level_and_damaged_progress(report, resource_redis, redis):
    report.update(
        language='ja',
        sources=[],
        content={'views': {'semantic': {'focus': [{'key': 'contrast', 'mode': 'semantic'}]}}},
    )
    add(resource_redis, 'japan', None, text='しかし、明日は雨です。', ch='jp', language='ja')
    assert picks.recommend(EMAIL, report, 'semantic')['items'] == [
        {'channelId': 'jp', 'channelName': 'Channel jp', 'channelImage': 'https://img.test/jp=s800-c', 'videoId': 'japan', 'title': 'Clip japan', 'mode': 'semantic', 'skill': 'contrast'}
    ]
    redis.hset(f'user:{EMAIL}', 'dictation_progress', 'malformed')
    assert picks.recommend(EMAIL, report, 'semantic') == {'items': []}


def test_candidate_and_subtitle_scan_are_bounded(report, resource_redis, monkeypatch):
    monkeypatch.setattr(picks, '_MAX_LINES', 1)
    monkeypatch.setattr(picks, '_MAX_VIDEOS', 2)
    for n in range(5):
        add(resource_redis, f'new{n}', 3)
        resource_redis.hset(
            f'video:course:new{n}',
            'transcript',
            json.dumps([{'transcript': 'Text.'}, {'transcript': 'I spent fifteen dollars.'}]),
        )
    results = picks.recommend(EMAIL, report, 'words')['items']
    assert len(results) == 2 and all('skill' not in r for r in results)
