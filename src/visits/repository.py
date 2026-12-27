"""Data access for visit counts (stats.visits) and what new accounts went on to do."""
from core import db
from core.redis_manager import RedisManager
from config import USER_PREFIX

redis_user_client = RedisManager().get_user_client()

# The label is the visitor's to set, so a day takes this many and counts the rest together
MAX_SOURCES_PER_DAY = 200
_USER_FIELDS = ('created_at', 'role', 'signup_source', 'quota', 'dictation_progress', 'duration_data')


def add_visit(source, known):
    with db.connection() as conn:
        conn.execute("""
            with today as (select source from stats.visits where day=(now() at time zone 'utc')::date)
            insert into stats.visits(source,known)
            select case when %(source)s in (select source from today)
                          or (select count(distinct source) from today) < %(max)s then %(source)s else 'other' end,%(known)s
            on conflict (day,source,known) do update set visits=stats.visits.visits+1
            """, {'source': source, 'known': known, 'max': MAX_SOURCES_PER_DAY})


def visits_since(day):
    with db.connection() as conn:
        return conn.execute("""
            select date_trunc('week',day)::date::text as week,source,sum(visits)::int as visits,
                   coalesce(sum(visits) filter(where not known),0)::int as new
            from stats.visits where day>=%s group by 1,2""", (day,)).fetchall()


def first_visit_day():
    with db.connection() as conn:
        return conn.execute("select min(day)::text as day from stats.visits").fetchone()['day']


def iter_accounts():
    """Yield (email, the fields the counts need) for every account."""
    for key in redis_user_client.scan_iter(f"{USER_PREFIX}*", count=500):
        yield key.removeprefix(USER_PREFIX), dict(zip(_USER_FIELDS, redis_user_client.hmget(key, _USER_FIELDS)))


def sentences_by_account(emails):
    """How many different sentences each account answered, in either mode."""
    with db.connection() as conn:
        rows = conn.execute("""
            select email,count(distinct (channel_id,video_id,sentence_index))::int as sentences
            from ai.coach_attempts where email=any(%s) group by email""", (list(emails),)).fetchall()
    return {row['email']: row['sentences'] for row in rows}
