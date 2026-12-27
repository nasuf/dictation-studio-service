"""Visit counts and the steps new accounts reach."""
import json
from datetime import datetime, timezone

import pytest

from visits import repository, service, sources

NOW = datetime(2027, 1, 6, 12, tzinfo=timezone.utc)  # A Wednesday
MONDAY = '2027-01-04'


@pytest.mark.parametrize('given, kept', [
    ('www-forum.example', 'www-forum.example'), (' Reddit ', 'reddit'), ('direct', 'direct'),
    ('', 'other'), (None, 'other'), (5, 'other'), ('<b>', 'other'), ('someone@example.test', 'other'), ('a' * 61, 'other')])
def test_a_source_is_a_short_label(given, kept):
    assert sources.clean(given) == kept


def test_visits_add_up_without_saying_who(pg):
    for data in ({'source': 'reddit', 'known': False}, {'source': 'reddit', 'known': False}, {'source': 'reddit', 'known': True},
                 {'source': 'direct', 'known': 'yes'}, {}):
        service.record(data)
    rows = pg.execute("select source,known,visits from stats.visits order by source,known").fetchall()
    assert [tuple(row.values()) for row in rows] == [
        ('direct', False, 1), ('other', False, 1), ('reddit', False, 2), ('reddit', True, 1)]
    columns = pg.execute("""select column_name from information_schema.columns
                            where table_schema='stats' and table_name='visits' order by 1""").fetchall()
    assert [row['column_name'] for row in columns] == ['day', 'known', 'source', 'visits']


def test_made_up_sources_cannot_fill_the_table(pg, monkeypatch):
    monkeypatch.setattr(repository, 'MAX_SOURCES_PER_DAY', 2)
    for source in ('a', 'b', 'c', 'd', 'a'):
        service.record({'source': source})
    rows = pg.execute("select source,visits from stats.visits order by source").fetchall()
    assert {row['source']: row['visits'] for row in rows} == {'a': 2, 'b': 1, 'other': 2}


def _account(redis, name, created=NOW, **fields):
    redis.hset(f'user:{name}@example.test', mapping={
        'created_at': int(created.timestamp() * 1000), 'role': 'User',
        **{key: value if isinstance(value, str) else json.dumps(value) for key, value in fields.items()}})


def _progress(sentences):
    return {'ch:v': {'userInput': {str(i): 'x' for i in range(sentences)}, 'overallCompletion': 1}}


def test_the_funnel_counts_each_step_by_week_and_source(pg, redis):
    pg.execute("insert into stats.visits(day,source,known,visits) values ('2027-01-05','reddit',false,40),"
               "('2027-01-05','reddit',true,2),('2026-12-30','direct',false,5),('2025-01-01','old',false,9)")
    _account(redis, 'only', signup_source='reddit')
    _account(redis, 'opened', signup_source='reddit', quota={'history': ['ch:v']})
    _account(redis, 'one', signup_source='reddit', dictation_progress=_progress(1), duration_data={'date': {'1': 30}})
    _account(redis, 'ten', dictation_progress=_progress(10), duration_data={'date': {'1': 30, '2': 9}})
    _account(redis, 'admin', role='Admin', dictation_progress=_progress(10))
    _account(redis, 'before', created=datetime(2025, 1, 1, tzinfo=timezone.utc))
    _account(redis, 'broken', dictation_progress='{oops', duration_data='[]')
    redis.hset('user:undated@example.test', 'role', 'User')
    # Answers without saved progress count too, a sentence once
    _account(redis, 'semantic', signup_source='direct')
    for event in range(3):
        pg.execute("""insert into ai.coach_attempts(email,event_id,channel_id,video_id,transcript_hash,sentence_index,mode,
                      language,first_try,score,units,skills,errors,impact) values
                      ('semantic@example.test',%s,'ch','v','h',1,'semantic','en',false,50,3,'{}','{}',false)""", (str(event),))

    data = service.funnel(NOW)
    assert data['since'] == '2025-01-01'
    assert len(data['weeks']) == service.WEEKS
    assert data['weeks'][0] == {'week': MONDAY, 'visits': 42, 'newVisits': 40, 'signups': 6, 'opened': 4, 'first': 3,
                                'ten': 1, 'returned': 1}
    assert data['weeks'][1]['visits'] == 5
    assert [row['source'] for row in data['sources']] == ['reddit', 'direct', '']
    assert data['sources'][0] == {'source': 'reddit', 'visits': 42, 'newVisits': 40, 'signups': 3, 'opened': 2, 'first': 1,
                                  'ten': 0, 'returned': 0}
    assert '@' not in json.dumps(data)


def test_nothing_recorded_yet(pg, redis):
    data = service.funnel(NOW)
    assert data['since'] is None and data['sources'] == [] and data['weeks'][0]['visits'] == 0


def test_anyone_can_be_counted_but_only_admins_see_the_numbers(pg, redis):
    import app as service_app
    from flask_jwt_extended import create_access_token
    client = service_app.app.test_client()
    url = '/dictation-studio/service/'
    assert client.post(url + 'visit', json={'source': 'forum'}).status_code == 204
    assert client.post(url + 'visit', data='nonsense').status_code == 204
    assert pg.execute("select sum(visits)::int as n from stats.visits").fetchone()['n'] == 2
    redis.hset('user:boss@example.test', 'role', 'Admin')
    redis.hset('user:learner@example.test', 'role', 'User')
    with service_app.app.app_context():
        headers = {name: {'Authorization': 'Bearer ' + create_access_token(identity=f'{name}@example.test')} for name in ('boss', 'learner')}
    assert client.get(url + 'admin/analytics/funnel').status_code == 401
    assert client.get(url + 'admin/analytics/funnel', headers=headers['learner']).status_code == 403
    assert client.get(url + 'admin/analytics/funnel', headers=headers['boss']).json['weeks'][0]['visits'] == 2
