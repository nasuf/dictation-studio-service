"""Account-scoped milestones. No transaction is held while the provider is working."""
from datetime import timedelta
from uuid import uuid4

from psycopg.types.json import Jsonb

from core import db

STALE = timedelta(minutes=4)
RETRY_DELAY = timedelta(minutes=1)
HOURLY_LIMIT = 60
MAX_ATTEMPTS = 3


def overview(email: str) -> tuple[list[dict], list[dict]]:
    """One account snapshot. A syndicated YouTube video counts at most once per language."""
    with db.connection() as conn:
        with conn.pipeline():
            # A crashed final retry must never block the next milestone or keep a blank trial reserved.
            conn.execute("""update ai.listening_reports set state='failed'
                            where email=%s and state='pending' and claimed_at<now()-%s and attempts>=%s""",
                         (email, STALE, MAX_ATTEMPTS))
            sources = conn.execute("""
                select distinct on (language,video_id) language,channel_id,video_id,transcript_hash,
                    sentences,credit,units,qualified_at,words,semantic,saved,complete
                from ai.listening_coverage where email=%s
                order by language,video_id,qualified_at nulls last,sentences desc,channel_id,transcript_hash
                """, (email,))
            history = conn.execute("""
                select id, language, milestone, explanation_language as "explanationLanguage", trial, state,
                       created_at, content->>'mode' as mode, content->'accuracy' as "wordScore",
                       content->'semantic'->'score' as "semanticScore",
                       coalesce(content->'sampleCount',content->'sentences') as "sampleCount",
                       content is not null as visible, read_at is null as unread, claimed_at < now() - %s as stale,
                       attempts, greatest(0,ceil(extract(epoch from claimed_at+%s-now())))::int as cooldown
                from ai.listening_reports where email=%s order by id desc
                """, (STALE, RETRY_DELAY, email))
        return sources.fetchall(), history.fetchall()


def badge(email: str, idle_minutes: int = 0, fewest: int = 5) -> dict:
    """due: a report may be. fewest: the videos a first one can do with; whether it is enough is for the caller."""
    with db.connection() as conn:
        result = conn.execute("""
            select exists(select from ai.listening_reports where email=%(email)s and content is not null
                          and read_at is null) as unread,
                   exists(select from ai.listening_reports where email=%(email)s and state='pending'
                          and claimed_at>=now()-%(stale)s) as pending,
                   exists(select from ai.listening_reports where email=%(email)s and state='pending'
                          and claimed_at<now()-%(stale)s) as stale,
                   not exists(select from ai.coach_attempts where email=%(email)s
                              and recorded_at>now()-%(idle)s*interval '1 minute') as idle,
                   exists(select from (
                              select distinct on (language,video_id) language,video_id,complete
                              from ai.listening_coverage where email=%(email)s and qualified_at is not null
                              order by language,video_id,qualified_at,sentences desc,channel_id,transcript_hash
                          ) s group by s.language having sum(complete)>=50 and count(*) >= coalesce(
                              (select max(milestone) + 5 from ai.listening_reports r
                               where r.email=%(email)s and r.language=s.language),%(fewest)s)) as due
            """, {'email': email, 'stale': STALE, 'idle': idle_minutes, 'fewest': fewest}).fetchone()
        assert result is not None
        return result


def reserve(email: str, language: str, milestone: int, trial: bool, explanation: str, sources: list,
            retry: bool = False) -> dict | None:
    """Protect the account-wide trial and the model budget in a short transaction.

    An expired worker cannot commit over a newer claim. Explicit retries reuse the same
    immutable set of source editions and cutoff, even if the learner kept practising.
    """
    with db.connection() as conn, conn.transaction():
        conn.execute('select pg_advisory_xact_lock(1432,1)')
        budget = conn.execute("""select count(*) as uses from ai.listening_reports
                                 cross join lateral unnest(model_calls) call_at
                                 where claimed_at > now()-interval '1 hour'
                                   and call_at > now()-interval '1 hour'""").fetchone()
        assert budget is not None
        capacity = budget['uses'] < HOURLY_LIMIT
        if retry and not capacity:
            return None
        # Two videos may qualify concurrently. Recheck the interval after acquiring the lock.
        previous = conn.execute("""
            select milestone,state from ai.listening_reports where email=%s and language=%s
            order by milestone desc limit 1""", (email, language)).fetchone()
        if previous and previous['milestone'] != milestone and milestone < previous['milestone'] + 5:
            return None
        if retry and (not previous or previous['milestone'] != milestone):
            return None
        use_ai = capacity and (not previous or previous['milestone'] != milestone or retry)
        params = dict(email=email, lang=language, mark=milestone, trial=trial, explanation=explanation, use_ai=use_ai,
                      sources=Jsonb(sources), token=uuid4(), stale=STALE, retry=retry, delay=RETRY_DELAY,
                      maximum=MAX_ATTEMPTS)
        if trial and conn.execute("""
            select id from ai.listening_reports where email=%(email)s and trial and (state<>'failed' or content is not null)
              and (language<>%(lang)s or milestone<>%(mark)s)
            """, params).fetchone():
            return None
        result = conn.execute("""
            insert into ai.listening_reports as r
                (email,language,milestone,explanation_language,trial,sources,state,claim,model_calls)
            values (%(email)s,%(lang)s,%(mark)s,%(explanation)s,%(trial)s,%(sources)s,'pending',%(token)s,
                    case when %(use_ai)s then array[now()] else '{}'::timestamptz[] end)
            on conflict (email,language,milestone) do update set
                state='pending', claim=excluded.claim, claimed_at=now(),attempts=r.attempts+1,
                model_calls=r.model_calls || excluded.model_calls,
                trial=case when r.content is not null then r.trial else excluded.trial end
            where (r.state='pending' and r.claimed_at < now()-%(stale)s
                   or r.state='failed' and %(retry)s and r.claimed_at < now()-%(delay)s)
              and r.attempts < %(maximum)s
            returning id,email,language,cutoff,sources,claim,explanation_language,milestone,attempts
            """, params).fetchone()
        if result:
            # A stale request may already have reached the model. Recovery can rebuild statistics
            # without spending again. Only an explicit, rate-limited retry may buy another call.
            result['use_ai'] = use_ai
        return result


def finish(job: dict, content: dict | None) -> None:
    with db.connection() as conn:
        conn.execute("""
            update ai.listening_reports set state=%s, content=coalesce(%s,content),
                created_at=case when %s then now() else created_at end, read_at=case when %s then null else read_at end
            where id=%s and claim=%s and state='pending'
            """, ('ready' if content and content['ai'] else 'failed', Jsonb(content) if content else None,
                  bool(content), bool(content and content['ai']), job['id'], job['claim']))


def owns(job: dict) -> bool:
    with db.connection() as conn:
        row = conn.execute("""select 1 from ai.listening_reports
                              where id=%s and claim=%s and state='pending' and claimed_at>=now()-%s""",
                           (job['id'],job['claim'],STALE)).fetchone()
    return row is not None


def content_before(job: dict) -> dict | None:
    """What the learner's previous report in this language said."""
    with db.connection() as conn:
        row = conn.execute("""
            select content from ai.listening_reports
            where email=%s and language=%s and milestone<%s and content is not null
            order by milestone desc limit 1""", (job['email'], job['language'], job['milestone'])).fetchone()
    return row and row['content']


def last_language(email: str) -> str | None:
    with db.connection() as conn:
        row = conn.execute("""select language from ai.coach_attempts where email=%s
                              order by recorded_at desc limit 1""", (email,)).fetchone()
    return row and row['language']


def waiting_for_pairs(job: dict) -> bool:
    """A qualifying joint submission can start analysis while its own retellings are still being scored."""
    with db.connection() as conn:
        return bool(conn.execute("""
            select 1 from ai.semantic_answers a join ai.semantic_sessions s using(email,channel_id,video_id)
            join jsonb_to_recordset(%s) as c(channel_id text,video_id text,transcript_hash text)
                on c.channel_id=s.channel_id and c.video_id=s.video_id and c.transcript_hash=s.transcript_hash
            where a.email=%s and a.answered_at<=%s and a.paired_score is not null
              and a.result is null and a.scoring_since is not null limit 1
            """, (Jsonb(job['sources']), job['email'], job['cutoff'])).fetchone())


def measurements(job: dict) -> list[dict]:
    """Only take the rows from this learner's frozen list of eligible subtitle versions."""
    with db.connection() as conn:
        return conn.execute("""
            with cohort as (
                select * from jsonb_to_recordset(%(sources)s)
                    as s(channel_id text,video_id text,transcript_hash text,video_rank int)
            ), observed as (
                select a.channel_id,a.video_id,a.transcript_hash,a.sentence_index,a.mode,a.level,
                       a.first_try,a.score,a.units,a.skills,a.errors,a.impact,a.dimensions,
                       a.recorded_at,a.wrong_words,s.video_rank,case when a.first_try then 'first'
                            when (a.details->>'second')::boolean then 'second' else 'review' end as source,
                       a.meaning_points as points,a.paired_score,a.details
                from ai.coach_attempts a join cohort s using(channel_id,video_id,transcript_hash)
                where a.email=%(email)s and a.language=%(language)s and a.recorded_at<=%(cutoff)s
                union all
                -- A later measured first attempt suppresses a saved answer only on later reports.
                select h.channel_id,h.video_id,h.transcript_hash,h.sentence_index,h.mode,h.level,
                       false,h.score,h.units,h.skills,h.errors,h.impact,h.dimensions,
                       coalesce(h.practiced_at,i.completed_at),h.wrong_words,s.video_rank,'saved',
                       h.meaning_points,null::smallint,h.details
                from ai.listening_saved h join ai.listening_imports i using(email)
                join cohort s using(channel_id,video_id,transcript_hash)
                where h.email=%(email)s and h.language=%(language)s and i.state='done'
                  and i.completed_at<=%(cutoff)s
                  and not exists (
                      select 1 from ai.coach_attempts a where a.email=h.email and a.first_try
                        and a.recorded_at<=%(cutoff)s and a.channel_id=h.channel_id and a.video_id=h.video_id
                        and a.transcript_hash=h.transcript_hash and a.sentence_index=h.sentence_index and a.mode=h.mode)
            ), pairs as (
                select s.video_rank,a.sentence_index,a.result,a.answered_at,a.paired_score,
                       a.attempts,a.paired_snapshot,s.channel_id,s.video_id,s.transcript_hash
                from ai.semantic_answers a join ai.semantic_sessions v using(email,channel_id,video_id)
                join cohort s on s.channel_id=v.channel_id and s.video_id=v.video_id
                             and s.transcript_hash=v.transcript_hash
                where a.email=%(email)s and (a.result is not null or a.paired_snapshot is not null)
            )
            select o.channel_id,o.video_id,o.transcript_hash,o.sentence_index,o.mode,o.level,o.first_try,
                   o.score,o.units,o.skills,o.errors,o.impact,o.dimensions,o.recorded_at,o.wrong_words,o.video_rank,
                   o.source,coalesce(o.points,case when p.attempts=1 and p.answered_at<=%(cutoff)s
                           then p.result->'points' else p.paired_snapshot->'result'->'points' end) as points,
                   coalesce(o.paired_score,case when p.attempts=1 and p.answered_at<=%(cutoff)s
                           then p.paired_score else (p.paired_snapshot->>'pairedScore')::int end) as paired_score,
                   o.details,%(language)s::text as language
            from observed o left join pairs p on o.video_rank=p.video_rank and o.sentence_index=p.sentence_index
                and o.mode='semantic' and o.first_try
            union all
            select p.channel_id,p.video_id,p.transcript_hash,p.sentence_index,'semantic',null,
                   true,(p.result->>'score')::integer,0,'{}','{}',false,
                   jsonb_build_object('main_idea',p.result->'main_idea','details',p.result->'details',
                                      'accuracy',p.result->'accuracy'),p.answered_at,null,p.video_rank,'first',
                   p.result->'points',p.paired_score,null::jsonb,%(language)s::text
            from pairs p
            where p.answered_at<=%(cutoff)s and p.paired_score is not null and p.attempts=1 and p.result is not null
              and not exists(select from observed o where o.mode='semantic' and o.first_try
                   and o.video_rank=p.video_rank and o.sentence_index=p.sentence_index)
            order by recorded_at,video_rank,sentence_index
            """, {'email': job['email'], 'sources': Jsonb(job['sources']),
                  'cutoff': job['cutoff'], 'language': job['language']}).fetchall()


def recent(email: str, language: str, days: int, level: int | None) -> list[dict]:
    with db.connection() as conn:
        return conn.execute("""
            select recorded_at,mode,first_try,units,score,dimensions,details,
                   case when (details->>'second')::boolean then 'second' end as source
            from ai.coach_attempts
            where email=%s and language=%s and recorded_at>=now()-%s
              and (%s::int is null or level=%s)
            order by recorded_at,event_id
            """, (email, language, timedelta(days=days), level, level)).fetchall()


def ready(email: str, report_id: int) -> dict | None:
    with db.connection() as conn:
        return conn.execute("""
            select id,language,milestone,trial,created_at,read_at is null as unread,content,sources,cutoff,
                   explanation_language as "explanationLanguage",
                   array(select d.day from ai.listening_days d where d.report_id=r.id
                         and completed_at is not null and report_view=coalesce(r.content->>'mode','words')
                         order by day) as "completedDays",
                   (select coalesce(jsonb_object_agg(v.report_view,v.days),'{}') from (
                       select report_view,array_agg(day order by day) as days from ai.listening_days
                       where report_id=r.id and completed_at is not null group by report_view) v) as "completedDaysByView"
            from ai.listening_reports r where email=%s and id=%s and content is not null
            """, (email, report_id)).fetchone()


def translation(email: str, report_id: int, language: str) -> dict | None:
    """Return a cached prose translation without loading the whole report twice."""
    with db.connection() as conn:
        row = conn.execute("""
            select content->'translations'->%s as translation
            from ai.listening_reports where email=%s and id=%s and content is not null
            """, (language, email, report_id)).fetchone()
    return row['translation'] if row and isinstance(row['translation'], dict) else None


def save_translation(email: str, report_id: int, language: str, value: dict) -> None:
    """Cache one language while preserving the measured report and other translations."""
    with db.connection() as conn:
        conn.execute("""
            update ai.listening_reports
            set content=jsonb_set(coalesce(content, '{}'::jsonb), ARRAY['translations', %s], %s, true)
            where email=%s and id=%s and content is not null
            """, (language, Jsonb(value), email, report_id))


def mark_read(email: str, report_id: int) -> bool:
    with db.connection() as conn:
        return conn.execute("""
            update ai.listening_reports set read_at=coalesce(read_at,now())
            where email=%s and id=%s and content is not null
            """, (email, report_id)).rowcount == 1


def start_day(email: str, report_id: int, day: int, targets: list[dict], view: str = "words") -> None:
    with db.connection() as conn:
        conn.execute("""
            insert into ai.listening_days as d(report_id,day,targets,report_view)
            select id,%s,%s,%s from ai.listening_reports where email=%s and id=%s and content is not null
            on conflict(report_id,report_view,day) do update set targets=excluded.targets, started_at=now()
            where d.completed_at is null and d.targets is distinct from excluded.targets
            """, (day, Jsonb(targets), view, email, report_id))


def complete_day(email: str, report_id: int, day: int, view: str = "words") -> bool:
    """A click or a skipped exercise cannot mark a day complete. Every assigned clip needs a new answer."""
    with db.connection() as conn:
        return conn.execute("""
            update ai.listening_days d set completed_at=coalesce(d.completed_at,now())
            from ai.listening_reports r where r.email=%s and r.id=%s and r.id=d.report_id and d.day=%s and d.report_view=%s
              and r.content is not null and jsonb_array_length(d.targets)>0 and (
                d.completed_at is not null or not exists (
                    select from jsonb_to_recordset(d.targets)
                        as t(channel_id text,video_id text,transcript_hash text,idx int,mode text)
                    where not exists (select from ai.coach_attempts a
                        where a.email=r.email and a.mode=coalesce(t.mode,'words') and a.recorded_at>=d.started_at
                          and (a.channel_id,a.video_id,a.transcript_hash,a.sentence_index)
                              =(t.channel_id,t.video_id,t.transcript_hash,t.idx))))
            """, (email, report_id, day, view)).rowcount == 1


def visited(email: str, sources: list[dict]) -> set[tuple]:
    with db.connection() as conn:
        rows = conn.execute("""
            select distinct channel_id,video_id,transcript_hash,sentence_index
            from (select email,channel_id,video_id,transcript_hash,sentence_index from ai.coach_attempts
                  union all select email,channel_id,video_id,transcript_hash,sentence_index from ai.listening_saved) a join jsonb_to_recordset(%s)
                as s(channel_id text,video_id text,transcript_hash text)
                using(channel_id,video_id,transcript_hash)
            where a.email=%s
            """, (Jsonb(sources), email)).fetchall()
    return {(r['channel_id'], r['video_id'], r['transcript_hash'], r['sentence_index']) for r in rows}
