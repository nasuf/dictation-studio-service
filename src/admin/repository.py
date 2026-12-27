"""Read-only data access for the admin package: channels and videos in Redis, practice totals in Postgres."""
from config import CHANNEL_PREFIX, VIDEO_PREFIX
from core import db
from core.redis_manager import RedisManager

redis_manager = RedisManager()
redis_resource_client = redis_manager.get_resource_client()


def count_channels():
    return sum(1 for _ in redis_resource_client.scan_iter(f"{CHANNEL_PREFIX}*"))


def count_videos():
    return sum(1 for _ in redis_resource_client.scan_iter(f"{VIDEO_PREFIX}*"))


def iter_videos():
    """Yield (key, video hash) for every video. Keys are video:<channel_id>:<video_id>."""
    for key in redis_resource_client.scan_iter(f"{VIDEO_PREFIX}*"):
        yield key, redis_resource_client.hgetall(key)


def get_channel(channel_id):
    return redis_resource_client.hgetall(f"{CHANNEL_PREFIX}{channel_id}")


def listening_weeks(weeks):
    """Word-by-word practice per week (UTC, from Monday). Totals only: no row names a learner."""
    with db.connection() as conn:
        return conn.execute("""
            with answers as (
                select *,date_trunc('week',recorded_at at time zone 'utc')::date as week,
                       coalesce((details->>'second')::boolean,false) as second
                from ai.coach_attempts
                where mode='words' and recorded_at>=date_trunc('week',now() at time zone 'utc')-%s*interval '1 week'
            )
            select a.week::text,count(distinct a.email) as learners,count(*) filter(where a.first_try) as answers,
                   count(*) filter(where a.first_try and not coalesce((a.details->>'done')::boolean,true)) as unfinished,
                   round(avg((a.details->>'plays')::int) filter(where a.first_try),1)::float as plays,
                   count(distinct a.email) filter(where a.second) as "secondLearners",
                   count(*) filter(where a.second) as seconds,count(*) filter(where a.second and a.score=100) as solved,
                   count(*) filter(where a.second and a.score<100 and a.score>f.score) as improved
            from answers a left join ai.coach_attempts f on a.second and f.first_try and f.mode='words'
                and (f.email,f.channel_id,f.video_id,f.transcript_hash,f.sentence_index)
                   =(a.email,a.channel_id,a.video_id,a.transcript_hash,a.sentence_index)
            group by a.week order by a.week desc
            """, (weeks - 1,)).fetchall()


def listening_drills(days):
    """New sentences with a type of difference, before a learner's first finished day on it and after.
    The sentences differ, so this shows a tendency, not proof that the practice caused it."""
    with db.connection() as conn:
        return conn.execute("""
            with practised as (
                select r.email,r.language,step->>'cause' as cause,min(d.completed_at) as at
                from ai.listening_days d join ai.listening_reports r on r.id=d.report_id
                cross join lateral jsonb_array_elements(
                    coalesce(r.content->'views'->d.report_view->'plan',r.content->'plan')) step
                where d.completed_at is not null and (step->>'day')::int=d.day and step->>'cause' is not null
                group by 1,2,3
            )
            select p.cause,count(distinct p.email) as learners,
                   count(*) filter(where a.recorded_at<p.at) as before,
                   count(*) filter(where a.recorded_at<p.at and a.details->'causes' ? p.cause) as "beforeWith",
                   count(*) filter(where a.recorded_at>=p.at) as after,
                   count(*) filter(where a.recorded_at>=p.at and a.details->'causes' ? p.cause) as "afterWith"
            from practised p join ai.coach_attempts a on a.email=p.email and a.language=p.language
                and a.mode='words' and a.first_try and a.details is not null
                and a.recorded_at between p.at-%(days)s*interval '1 day' and p.at+%(days)s*interval '1 day'
            group by p.cause order by p.cause
            """, {'days': days}).fetchall()


def listening_report_counts():
    with db.connection() as conn:
        return conn.execute("""
            select coalesce(content->>'stage','earlier') as stage,count(*) as reports,
                   count(*) filter(where (content->>'ai')::boolean) as "withAi"
            from ai.listening_reports where content is not null group by 1 order by 1
            """).fetchall()
