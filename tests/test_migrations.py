"""The migration runner (jobs/migrate.py) and the Redis -> Postgres billing backfill."""
import json

import pytest

from conftest import get_plan, order_field, plan_history
from jobs import migrate
from payments import codes, repository

BACKFILL = migrate.MIGRATIONS_DIR / '002_backfill_billing_from_redis.py'


@pytest.fixture
def scratch(pg, tmp_path, monkeypatch):
    """A migrations dir of our own; its versions and schema are removed afterwards."""
    monkeypatch.setattr(migrate, 'MIGRATIONS_DIR', tmp_path)
    yield tmp_path
    pg.execute("delete from ds_meta.schema_migrations where version like '9%%'")
    pg.execute("drop schema if exists scratch cascade")


def test_runs_pending_migrations_once_in_order(scratch, pg):
    (scratch / '901_a.sql').write_text("create schema scratch; create table scratch.t (v text);")
    (scratch / '902_b.py').write_text("def run(conn):\n    conn.execute(\"insert into scratch.t values ('py')\")\n")
    (scratch / 'notes.txt').write_text("not a migration")
    assert migrate.apply_migrations(pg) == ['901_a', '902_b']
    assert migrate.apply_migrations(pg) == []
    assert [r['v'] for r in pg.execute("select v from scratch.t")] == ['py']


def test_failed_migration_rolls_back_and_is_not_recorded(scratch, pg):
    (scratch / '901_a.sql').write_text("create schema scratch; create table scratch.t (v text); select 1/0;")
    with pytest.raises(Exception):
        migrate.apply_migrations(pg)
    assert pg.execute("select 1 from pg_namespace where nspname = 'scratch'").fetchone() is None
    (scratch / '901_a.sql').write_text("create schema scratch;")
    assert migrate.apply_migrations(pg) == ['901_a']


def test_editing_an_applied_migration_is_an_error(scratch, pg):
    (scratch / '901_a.sql').write_text("create schema scratch;")
    migrate.apply_migrations(pg)
    (scratch / '901_a.sql').write_text("create schema scratch; -- changed")
    with pytest.raises(RuntimeError, match='edited after it was applied'):
        migrate.apply_migrations(pg)


def test_billing_tables_reject_bad_rows(pg):
    with pytest.raises(Exception):
        pg.execute("insert into billing.user_plans (email, plan) values ('a@x', '{\"expireTime\": 1}')")
    pg.execute("insert into billing.user_plans (email, plan) values ('a@x', '{\"name\": \"Free\"}')")
    with pytest.raises(Exception):
        pg.execute("""insert into billing.zpay_orders (order_id, user_email, plan_name, duration, amount, pay_type,
                      status, created_at) values ('O', 'a@x', 'Basic', 30, '19', 'alipay', 'refunded', 1)""")


def test_backfill_copies_redis_billing_data_and_is_idempotent(redis, pg):
    redis.hset('user:a@x', mapping={
        'email': 'a@x', 'role': 'User',
        'plan': json.dumps({'name': 'Premium', 'expireTime': 1800000000000, 'isRecurring': 'false'}),
        'plan_update_history': json.dumps([{'time': 1700000000000, 'days_added': 30},
                                           {'time': 1700000000001, 'days_added': 90, 'order_id': 'O1'}]),
    })
    redis.hset('user:b@x', mapping={'email': 'b@x', 'plan': json.dumps({'name': 'Free', 'expireTime': None})})
    redis.hset('user:c@x', mapping={'email': 'c@x', 'plan': 'not json'})
    redis.hset('user:d@x', mapping={'email': 'd@x'})
    redis.set('user:not-a-hash', 'x')
    redis.hset('zpay_order:O1', mapping={
        'order_id': 'O1', 'user_email': 'a@x', 'plan_name': 'Pro', 'duration': '90', 'amount': '49.00',
        'pay_type': 'alipay', 'status': 'paid', 'created_at': '1700000000000', 'paid_at': '1700000000500',
        'trade_no': 'T1', 'paid_source': 'notify', 'metadata': json.dumps({'signature': 's'}),
    })
    code = codes.generate_code('30days', 30)
    random_part = code.split('-')[0]
    stored_code = repository.get_verification_code(random_part)
    pg.execute("truncate billing.redeem_codes")
    redis.setex(f'verification_code:{random_part}', 600, json.dumps(stored_code))

    for _ in range(2):
        with pg.transaction():
            migrate._run_python(BACKFILL, pg)

    assert get_plan('a@x') == {'name': 'Premium', 'expireTime': 1800000000000, 'isRecurring': 'false'}
    assert get_plan('b@x') == {'name': 'Free', 'expireTime': None}
    assert get_plan('c@x') is None and get_plan('d@x') is None
    assert [(h['time'], h['days_added'], h.get('order_id'), h['source']) for h in plan_history('a@x')] == [
        (1700000000000, 30, None, 'legacy'), (1700000000001, 90, 'O1', 'legacy')]
    assert pg.execute("select count(*) from billing.plan_history").fetchone()['count'] == 2
    assert order_field('O1', 'amount') == '49.00' and order_field('O1', 'duration') == 90
    assert order_field('O1', 'metadata') == {'signature': 's'}
    assert repository.order_already_granted('O1')
    # A copied code still redeems: its timestamp (part of the hash) survived the round trip
    redis.hset('user:a@x', 'email', 'a@x')
    assert codes.assign_code('a@x', code)['name'] == 'Premium'


def test_iso_time_history_is_backfilled_once(redis, pg):
    redis.hset('user:a@x', mapping={
        'plan': json.dumps({'name': 'Premium', 'expireTime': 1800000000000}),
        'plan_update_history': json.dumps([{'time': '2025-06-17T13:05:51.375954', 'days_added': 36500},
                                           {'time': 1765929165921, 'days_added': 36500}]),
    })
    redis.hset('user:noplan@x', 'plan_update_history', json.dumps([{'time': '2025-06-17T13:05:51', 'days_added': 1}]))
    for _ in range(2):
        with pg.transaction():
            migrate._run_python(BACKFILL, pg)
            migrate._run_python(migrate.MIGRATIONS_DIR / '003_backfill_iso_time_plan_history.py', pg)
    assert sorted(h['time'] for h in plan_history('a@x')) == [1750165551375, 1765929165921]
    assert plan_history('noplan@x') == []


def test_semantic_answers_scored_before_009_are_made_reusable_once(redis, pg):
    redis.hset('user:a@x', mapping={'email': 'a@x', 'explanation_language': 'zh'})
    pg.execute("insert into ai.semantic_sessions (email, channel_id, video_id) values ('a@x', 'ch', 'v')")
    result = {'score': 40, 'main_idea': 2, 'details': 0, 'accuracy': 1, 'feedback': '意思反了',
              'points': [{'text': '主旨', 'status': 'partial'}, {'text': '否定', 'status': 'wrong'}]}
    for index, scored in ((0, True), (1, False)):
        pg.execute("""insert into ai.semantic_answers (email, channel_id, video_id, sentence_index, original, retelling,
                                                       result, scored_at)
                      values ('a@x', 'ch', 'v', %s, 'Work isn''t fun.', 'Work is fun.', %s, now())""",
                   (index, json.dumps(result) if scored else None))
    # A sentence with points stored already keeps them
    pg.execute("""insert into ai.semantic_points (channel_id, video_id, sentence_index, explanation_language, original, points)
                  values ('ch', 'v', 5, 'zh', 'Other.', '["旧的"]')""")
    path = migrate.MIGRATIONS_DIR / '010_backfill_semantic_reuse.py'
    for _ in range(2):
        with pg.transaction():
            migrate._run_python(path, pg)
    languages = pg.execute("select explanation_language from ai.semantic_answers order by sentence_index").fetchall()
    assert [r['explanation_language'] for r in languages] == ['zh', 'zh']
    points = pg.execute("select sentence_index, original, points from ai.semantic_points order by sentence_index").fetchall()
    assert [(p['sentence_index'], p['points']) for p in points] == [(0, ['主旨', '否定']), (5, ['旧的'])]
    assert points[0]['original'] == "Work isn't fun."
