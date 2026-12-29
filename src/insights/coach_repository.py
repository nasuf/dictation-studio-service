"""Learner-only history and durable, idempotent AI reports."""
from contextlib import nullcontext
from uuid import uuid4

from psycopg.types.json import Jsonb

from core import db


def report(email: str, fingerprint: str) -> dict | None:
    with db.connection() as conn:
        row = conn.execute("select content from ai.coach_reports where email=%s and fingerprint=%s",
                           (email, fingerprint)).fetchone()
    return row['content'] if row else None


def acquire(email: str, fingerprint: str = "") -> str | None:
    token = str(uuid4())
    with db.connection() as conn:
        claimed = conn.execute("""
            insert into ai.report_leases(email,token,fingerprint) values (%s,%s,%s)
            on conflict(email) do update set token=excluded.token, fingerprint=excluded.fingerprint, started_at=now()
            where ai.report_leases.started_at < now() - interval '5 minutes' returning token
            """, (email, token, fingerprint)).fetchone()
    return token if claimed else None


def status(email: str, fingerprint: str) -> dict:
    # One consistent snapshot so a completed request cannot fall between a cache and lease lookup.
    with db.connection() as conn:
        row = conn.execute("""
            select (select content from ai.coach_reports where email=%(email)s and fingerprint=%(key)s) as content,
                   exists(select 1 from ai.report_leases where email=%(email)s and fingerprint=%(key)s
                          and started_at>now()-interval '5 minutes') as pending
            """, {'email': email, 'key': fingerprint}).fetchone()
    assert row is not None
    return row['content'] or ({'pending': fingerprint} if row['pending'] else {})


def release(email: str, token: str) -> None:
    with db.connection() as conn:
        conn.execute("delete from ai.report_leases where email=%s and token=%s", (email, token))


def finish(email: str, fingerprint: str, channel: str, video: str, title: str, language: str,
           content: dict, token: str, *, trial: bool) -> bool:
    """Only the owner of a live claim can save. Usage and content land in the same statement."""
    with db.connection() as conn:
        row = conn.execute("""
            with owner as (delete from ai.report_leases where email=%s and token=%s returning email),
            saved as (insert into ai.coach_reports(email,fingerprint,channel_id,video_id,title,language,content)
                      select email,%s,%s,%s,%s,%s,%s from owner on conflict do nothing returning email)
            insert into billing.ai_usage(email,kind,trial) select email,'dictation_summary',%s from saved returning id
            """, (email, token, fingerprint, channel, video, title, language, Jsonb(content), trial)).fetchone()
    return row is not None


def history(email: str, offset: int = 0) -> list:
    with db.connection() as conn:
        rows = conn.execute("""
            select title,channel_id as "channelId",video_id as "videoId",language,content,created_at
            from ai.coach_reports where email=%s order by created_at desc,fingerprint limit 21 offset %s
            """, (email, offset)).fetchall()
    for row in rows:
        row['createdAt'] = row.pop('created_at').isoformat()
        row.update(row.pop('content'))
        row.setdefault('mode', 'words')
    return rows


def record(email: str, channel: str, video: str, version: str, language: str, level: int | None,
           events: list[dict], *, connection=None, lines: int | None = None) -> str:
    """First is determined by the server; replaying a network submission never creates another row.

    Returns 'finished' when these answers complete the video's `lines`, 'qualified' when they make it count
    towards a report, and '' otherwise."""
    if not events:
        return ''
    with (nullcontext(connection) if connection is not None else db.connection()) as conn:
        assert conn is not None
        marked = conn.execute("""
            with incoming as (
                select %s::text as email,%s::text as channel_id,%s::text as video_id,%s::text as transcript_hash,
                       %s::text as language,%s::smallint as level, e.*
                from jsonb_to_recordset(%s) as e(id text, idx int, mode text, score int, units int, skills text[],
                                                errors text[], impact boolean, review boolean, dimensions jsonb,
                                                wrong_words jsonb, meaning_points jsonb, paired_score int, details jsonb)
            ), firsts as (
                insert into ai.coach_attempts(email,channel_id,video_id,transcript_hash,language,level,
                    event_id,sentence_index,mode,score,units,skills,errors,impact,first_try,dimensions,wrong_words,meaning_points,paired_score,details)
                select email,channel_id,video_id,transcript_hash,language,level,id,idx,mode,score,units,
                       skills,errors,impact,true,dimensions,wrong_words,meaning_points,paired_score,details from incoming where not review
                on conflict do nothing returning *
            ), reviews as (
                insert into ai.coach_attempts(email,channel_id,video_id,transcript_hash,language,level,
                    event_id,sentence_index,mode,score,units,skills,errors,impact,first_try,dimensions,wrong_words,meaning_points,paired_score,details)
                select email,channel_id,video_id,transcript_hash,language,level,id,idx,mode,score,units,
                       skills,errors,impact,false,dimensions,wrong_words,meaning_points,paired_score,details from incoming
                where id not in (select event_id from firsts) on conflict do nothing
            ), counts as (
                select email,language,channel_id,video_id,transcript_hash,count(*) as n,
                       sum(units) as units,sum(units*score) as credit
                from firsts where mode='words'
                group by email,language,channel_id,video_id,transcript_hash
            ), legacy_counts as (
                insert into ai.listening_sources as s
                    (email,language,channel_id,video_id,transcript_hash,sentences,units,credit,qualified_at)
                select email,language,channel_id,video_id,transcript_hash,n,units,credit,
                       case when n>=5 then now() end from counts
                on conflict (email,language,channel_id,video_id,transcript_hash) do update set
                    sentences=s.sentences+excluded.sentences,units=s.units+excluded.units,
                    credit=s.credit+excluded.credit,
                    qualified_at=coalesce(s.qualified_at,case when s.sentences+excluded.sentences>=5 then now() end)
            )
            -- The old word-only counter is maintained for rollback. The adaptive stage
            -- uses the union of scored meaning and word answers at the same offsets.
            select (select count(*) from firsts) as added,
                   (select count(distinct a.sentence_index) from ai.listening_baseline a
                    where (a.email,a.channel_id,a.video_id,a.transcript_hash)=(%s,%s,%s,%s)) as previous,
                   exists(select from ai.listening_reports r where r.email=%s and r.language=%s) as has_stage
            """, (email, channel, video, version, language, level, Jsonb(events),
                  email, channel, video, version, email, language)).fetchone()
        if not marked or not marked['added']:
            return ''
        before = marked['previous']
        if lines and before + marked['added'] >= lines >= 5:
            return 'finished'
        # Above 30 distinct lines this video cannot be the one bringing five videos to 50.
        qualified = before + marked['added'] >= 5 and (before < 5 or (before < 30 and not marked['has_stage']))
        return 'qualified' if qualified else ''


def stats(email: str, days: int, language: str | None, level: int | None) -> list:
    with db.connection() as conn:
        return conn.execute("""
            with attempts as (
                select case when recorded_at < now() - %(period)s * interval '1 day' then 'previous'
                            when first_try then 'first' else 'review' end as bucket, *
                from ai.coach_attempts where email=%(email)s
                -- Another try before the subtitle was shown is neither a first answer nor a review
                and not coalesce((details->>'second')::boolean,false)
                and (first_try or recorded_at >= now() - %(period)s * interval '1 day')
                and recorded_at >= now() - %(period)s * interval '2 days'
                and (%(lang)s::text is null or language=%(lang)s)
                and (%(level)s::int is null or level=%(level)s)
            ), skills as (
                select bucket,skill,count(*) as total,count(*) filter(where skill=any(errors)) as errors
                from attempts cross join lateral unnest(skills) skill group by bucket,skill
            )
            select bucket,count(*) filter(where mode='words') as sentences, count(distinct (channel_id,video_id)) as videos,
                   count(distinct (channel_id,video_id)) filter(where mode='words') as "wordVideos",
                   round(sum(score*units)::numeric/nullif(sum(units),0))::int as accuracy,
                   jsonb_build_object('count',count(dimensions),
                        'main_idea',round(avg((dimensions->>'main_idea')::int)*100/3),
                        'details',round(avg((dimensions->>'details')::int)*100/3),
                        'accuracy',round(avg((dimensions->>'accuracy')::int)*100/3)) as semantic,
                   coalesce((select jsonb_object_agg(skill,jsonb_build_object('total',s.total,'errors',s.errors))
                             from skills s where s.bucket=a.bucket),'{}') as skills
            from attempts a group by bucket
            """, {'email': email, 'period': days, 'lang': language, 'level': level}).fetchall()


def queue(email: str, skill: str | None, language: str | None, level: int | None) -> list:
    """Prioritize persistent mistakes, meaning changes and older items. Retire recovered items."""
    with db.connection() as conn:
        return conn.execute("""
            with recent as (
                select *, row_number() over w as n, count(*) filter(where score<100) over
                  (partition by channel_id,video_id,transcript_hash,sentence_index) as misses
                from ai.coach_attempts
                where email=%(email)s and mode='words' and recorded_at >= now()-interval '180 days'
                  and (%(lang)s::text is null or language=%(lang)s)
                  and (%(level)s::int is null or level=%(level)s)
                window w as (partition by channel_id,video_id,transcript_hash,sentence_index order by recorded_at desc)
            )
            select * from recent where n=1 and score<100 and (%(skill)s::text is null or %(skill)s=any(errors))
            order by recorded_at < now()-interval '1 day' desc, impact desc, misses desc, score,recorded_at limit 45
            """, {'email': email, 'skill': skill, 'lang': language, 'level': level}).fetchall()


def seen_videos(email: str) -> set[tuple[str, str]]:
    with db.connection() as conn:
        rows = conn.execute("""select distinct channel_id,video_id from ai.coach_attempts where email=%s
                                union select channel_id,video_id from ai.semantic_sessions where email=%s""",
                            (email, email)).fetchall()
    return {(r['channel_id'], r['video_id']) for r in rows}
