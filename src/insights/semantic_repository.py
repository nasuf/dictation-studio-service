"""Postgres access for semantic dictation (ai.semantic_sessions and ai.semantic_answers, migrations 008, 012
and 019).

Scoring claims the unscored answers first (scoring_since), so two runs never score the same answer; its
results only land while the answer still holds the retelling it scored. The overall summary is claimed
the same way (summary_started_at), and only the claiming run may write it.
"""
from datetime import timedelta
from uuid import uuid4

from psycopg.types.json import Jsonb

from content.errors import ContentError
from core import db

# A claim older than this was interrupted (deploy, crash, timeout) and the answer may be claimed again
STALE_CLAIM = timedelta(minutes=5)
STALE_SUMMARY = timedelta(minutes=12)
# A safety check started longer ago won't report anymore (it gives up after five seconds)
STALE_CHECK = timedelta(seconds=15)

_KEY = "email = %(email)s and channel_id = %(channel)s and video_id = %(video)s"


def _key(email, channel_id, video_id, **extra):
    return {'email': email, 'channel': channel_id, 'video': video_id, **extra}


def get_session(email, channel_id, video_id):
    with db.connection() as conn:
        return conn.execute(f"""select transcript_hash, charged, summary_status, summary_started_at, summary, summary_scored, summary_language,
                                       summary_at, summary_started_at < now() - %(stale)s as summary_stale
                                from ai.semantic_sessions where {_KEY}""",
                            _key(email, channel_id, video_id, stale=STALE_SUMMARY)).fetchone()


def session_editions(email: str) -> dict[tuple[str, str], str | None]:
    """Read all of one learner's session versions in one indexed query for the glossary."""
    with db.connection() as conn:
        rows = conn.execute("select channel_id, video_id, transcript_hash from ai.semantic_sessions where email = %s",
                            (email,)).fetchall()
    return {(r['channel_id'], r['video_id']): r['transcript_hash'] for r in rows}


def get_answers(email, channel_id, video_id):
    """Every answer of the session, in sentence order."""
    with db.connection() as conn:
        return conn.execute(f"""select sentence_index, original, retelling, attempts, result, paired_score, paired_snapshot,
                                       scoring_since is not null and scoring_since >= now() - %(stale)s as scoring,
                                       check_state is not distinct from 'blocked' as blocked,
                                       check_state is not distinct from 'checking' and result is null
                                           and answered_at >= now() - %(stale_check)s as checking
                                from ai.semantic_answers where {_KEY} order by sentence_index""",
                            _key(email, channel_id, video_id, stale=STALE_CLAIM, stale_check=STALE_CHECK)).fetchall()


def save_answer(email, channel_id, video_id, index, original, retelling, max_attempts, language=None, *,
                transcript_hash: str, check: bool = False):
    """Store (or replace) the retelling of one sentence; a replaced one is scored again.
    Returns the attempt number, or None when a scored sentence was answered max_attempts times already.
    Replacing an answer not yet scored (or claimed for scoring) costs no attempt, and an unchanged
    retelling keeps its score and attempt count. check: its safety check is about to run (see finish_check)."""
    params = _key(email, channel_id, video_id, index=index, original=original, retelling=retelling,
                  max=max_attempts, language=language, version=transcript_hash,
                  check='checking' if check else None)
    with db.connection() as conn, conn.transaction():
        conn.execute("""insert into ai.semantic_sessions (email, channel_id, video_id, transcript_hash)
                        values (%(email)s, %(channel)s, %(video)s, %(version)s) on conflict do nothing""", params)
        # Recheck the winner in the transaction in case a simultaneous first
        # answer created the session for a different transcript version.
        row = conn.execute(f"""
            insert into ai.semantic_answers (email, channel_id, video_id, sentence_index, original, retelling,
                                             explanation_language, check_state)
            select email, channel_id, video_id, %(index)s, %(original)s, %(retelling)s, %(language)s, %(check)s
              from ai.semantic_sessions where {_KEY} and (transcript_hash is null or transcript_hash = %(version)s)
            on conflict (email, channel_id, video_id, sentence_index) do update set
                retelling = excluded.retelling,
                explanation_language = excluded.explanation_language,
                check_state = excluded.check_state,
                attempts = ai.semantic_answers.attempts
                           + (ai.semantic_answers.result is not null or ai.semantic_answers.scoring_since is not null)::int,
                paired_snapshot = case when ai.semantic_answers.paired_score is not null
                    and ai.semantic_answers.result is not null then jsonb_build_object(
                        'retelling',ai.semantic_answers.retelling,'pairedScore',ai.semantic_answers.paired_score,
                        'result',ai.semantic_answers.result,'scoring',false,'attempts',1)
                    else ai.semantic_answers.paired_snapshot end,
                paired_score = null, result = null, scoring_since = null, answered_at = now(), scored_at = null
            where ai.semantic_answers.retelling is distinct from excluded.retelling
              and ai.semantic_answers.original = excluded.original
              and (ai.semantic_answers.paired_score is null or ai.semantic_answers.result is not null
                   or ai.semantic_answers.check_state = 'blocked')
              and (ai.semantic_answers.attempts < %(max)s
                   or (ai.semantic_answers.result is null and ai.semantic_answers.scoring_since is null))
            returning attempts""", params).fetchone()
        if row:
            # The summary is out of date, but stays readable: a new one uses one of the AI summaries
            conn.execute(f"""update ai.semantic_sessions set summary_started_at=null, summary_scored=0,
                                 summary_status=case when summary is null then null else 'ready' end
                             where {_KEY} and summary_status is not null""", params)
            return row['attempts']
        current = conn.execute(f"""select attempts, retelling from ai.semantic_answers
                                   join ai.semantic_sessions using (email, channel_id, video_id)
                                   where {_KEY} and sentence_index = %(index)s and original = %(original)s
                                     and (transcript_hash is null or transcript_hash = %(version)s)""", params).fetchone()
        if not current:
            raise ContentError("Saved retelling belongs to a different transcript edition", 409)
        return current['attempts'] if current['retelling'] == retelling else None


def finish_check(email, channel_id, video_id, index, retelling, blocked):
    """Keep what the safety check said of this retelling, unless it was replaced since."""
    with db.connection() as conn:
        conn.execute(f"""update ai.semantic_answers set check_state = case when %(blocked)s then 'blocked' end
                         where {_KEY} and sentence_index = %(index)s and retelling = %(retelling)s
                           and result is null and (%(blocked)s or check_state = 'checking')""",
                     _key(email, channel_id, video_id, index=index, retelling=retelling, blocked=blocked))


def count_pending(email, channel_id, video_id):
    """Unscored answers no live run has claimed, without those the safety check blocked."""
    with db.connection() as conn:
        row = conn.execute(f"""select count(*) as n from ai.semantic_answers
                                where {_KEY} and result is null and check_state is distinct from 'blocked'
                                  and (scoring_since is null or scoring_since < now() - %(stale)s)""",
                            _key(email, channel_id, video_id, stale=STALE_CLAIM)).fetchone()
        assert row is not None
        return row['n']


def claim_pending(email, channel_id, video_id, limit):
    """Claim up to `limit` unscored answers (the earliest sentences first) that no live request holds.
    The scoring checks them itself, so a check still running needn't be waited for."""
    with db.connection() as conn:
        # Materialized, so the limit holds: a subquery in the where clause may be run more than once
        return conn.execute(f"""
            with picked as materialized (
                select sentence_index from ai.semantic_answers
                where {_KEY} and result is null and check_state is distinct from 'blocked'
                  and (scoring_since is null or scoring_since < now() - %(stale)s)
                order by paired_score is null, sentence_index limit %(limit)s
                for update skip locked)
            update ai.semantic_answers a set scoring_since = now(), check_state = null from picked
            where a.email = %(email)s and a.channel_id = %(channel)s and a.video_id = %(video)s
              and a.sentence_index = picked.sentence_index
            returning a.sentence_index, a.original, a.retelling, a.attempts, a.scoring_since, a.paired_score""",
            _key(email, channel_id, video_id, limit=limit, stale=STALE_CLAIM)).fetchall()


def reserve(email: str, channel: str, video: str, limit: int | None = None, since=None) -> str | None:
    """Serialize only first-use reservations. Never hold the DB connection during inference. limit: a member's videos
    since the given time; None for a free video, which was unlocked before."""
    token = str(uuid4())
    with db.connection() as conn, conn.transaction():
        conn.execute("select pg_advisory_xact_lock(hashtext(%s), 1421)", (email,))
        row = conn.execute(f"""
            update ai.semantic_sessions set reservation=%(token)s,reserved_until=now()+interval '5 minutes'
            where {_KEY} and not charged and (reserved_until is null or reserved_until<now())
              and (%(limit)s::int is null or (select coalesce(sum(units),0) from billing.ai_usage
                   where email=%(email)s and kind='semantic_dictation' and not trial and created_at>=%(since)s)
                + (select count(*) from ai.semantic_sessions where email=%(email)s and not charged
                   and reserved_until>=now()) < %(limit)s)
            returning reservation""", _key(email,channel,video,token=token,limit=limit,since=since)).fetchone()
        return token if row else None


def complete_batch(email: str, channel: str, video: str, claimed: list, results: dict,
                   token: str | None, language: str | None = None, *, trial: bool = False) -> set[int]:
    """Apply only still-current claims and debit a newly scored video in the very same transaction."""
    rows = [dict(idx=c['sentence_index'], stamp=c['scoring_since'].isoformat(),
                 result=results.get(c['sentence_index'])) for c in claimed]
    params = _key(email, channel, video, rows=Jsonb(rows), token=token, language=language, trial=trial)
    with db.connection() as conn, conn.transaction():
        if token:
            owner = conn.execute(f"""select 1 from ai.semantic_sessions where {_KEY}
                                     and reservation=%(token)s for update""", params).fetchone()
            if not owner:
                params['rows'] = Jsonb([{**row,'result':None} for row in rows])
        saved = conn.execute(f"""
            update ai.semantic_answers a set result=r.grade, scoring_since=null,
                explanation_language=case when r.grade is not null then %(language)s else explanation_language end,
                scored_at=case when r.grade is not null then now() end
            from (select idx,stamp,result as grade from jsonb_to_recordset(%(rows)s)
                  as x(idx int,stamp timestamptz,result jsonb)) r
            where {_KEY} and sentence_index=idx and scoring_since=stamp and a.result is null
            returning sentence_index, a.result is not null as scored""",params).fetchall()
        indexes = {r['sentence_index'] for r in saved if r['scored']}
        if token:
            conn.execute(f"""
                with released as (
                    update ai.semantic_sessions set charged=%(success)s,reservation=null,reserved_until=null
                    where {_KEY} and reservation=%(token)s and not charged returning email,charged)
                insert into billing.ai_usage(email,kind,trial)
                select email,'semantic_dictation',%(trial)s from released where charged
                """, {**params,'success':bool(indexes)})
        return indexes


def claim_summary(email, channel_id, video_id):
    """started_at if this run may write the summary: none is being written, or that one stalled."""
    with db.connection() as conn:
        row = conn.execute(f"""
            update ai.semantic_sessions set summary_status = 'generating', summary_started_at = now()
            where {_KEY} and (summary_status is distinct from 'generating' or summary_started_at < now() - %(stale)s)
            returning summary_started_at""", _key(email, channel_id, video_id, stale=STALE_SUMMARY)).fetchone()
    return row['summary_started_at'] if row else None


def save_summary(email, channel_id, video_id, started_at, summary, scored, language, title, fingerprint, *, trial):
    """Archive only a report that still corresponds to the learner's answers. A new one uses one of the AI summaries."""
    with db.connection() as conn:
        conn.execute(f"""
            with accepted as (
                update ai.semantic_sessions set summary_status='ready', summary=%(summary)s, summary_scored=%(scored)s,
                    summary_at=now(), summary_language=%(language)s
                where {_KEY} and summary_started_at=%(started)s returning email,channel_id,video_id),
            saved as (insert into ai.coach_reports(email,fingerprint,channel_id,video_id,title,language,content)
            select email,%(fingerprint)s,channel_id,video_id,%(title)s,%(language)s,%(content)s from accepted
            on conflict do nothing returning email)
            insert into billing.ai_usage(email,kind,trial) select email,'dictation_summary',%(trial)s from saved
            """, _key(email, channel_id, video_id, summary=Jsonb(summary), scored=scored, trial=trial,
                                           started=started_at, language=language, title=title, fingerprint=fingerprint,
                                           content=Jsonb({**summary, 'mode': 'semantic'})))


def fail_summary(email, channel_id, video_id, started_at):
    """Mark the summary failed; an earlier one stays readable."""
    with db.connection() as conn:
        conn.execute(f"""update ai.semantic_sessions set summary_status = 'failed'
                         where {_KEY} and summary_started_at = %(started)s""",
                     _key(email, channel_id, video_id, started=started_at))


# Shared meaning points (ai.semantic_points, migration 009)

def get_points(channel_id, video_id, language, originals):
    """{sentence_index: [point texts]} for the sentences in `originals` ({index: original}) whose points
    are stored for that original."""
    if not originals:
        return {}
    with db.connection() as conn:
        rows = conn.execute("""select sentence_index, original, points from ai.semantic_points
                               where channel_id = %s and video_id = %s and explanation_language = %s
                                 and sentence_index = any(%s)""",
                            (channel_id, video_id, language, list(originals))).fetchall()
    return {r['sentence_index']: r['points'] for r in rows if r['original'] == originals[r['sentence_index']]}


def save_points(channel_id, video_id, language, entries):
    """Store points: entries [(sentence_index, original, [texts])]. Kept unless the subtitle changed."""
    if not entries:
        return
    with db.connection() as conn:
        for index, original, points in entries:
            conn.execute("""
                insert into ai.semantic_points (channel_id, video_id, sentence_index, explanation_language, original,
                                                points)
                values (%s, %s, %s, %s, %s, %s)
                on conflict (channel_id, video_id, sentence_index, explanation_language) do update set
                    original = excluded.original, points = excluded.points, created_at = now()
                where ai.semantic_points.original is distinct from excluded.original""",
                (channel_id, video_id, index, language, original, Jsonb(points)))


_SAME_TEXT = "lower(regexp_replace(btrim({}), '\\s+', ' ', 'g'))"


def find_scored(channel_id, video_id, language, answers):
    """{sentence_index: result} for the answers ([{sentence_index, original, retelling}]) whose retelling,
    ignoring case and spacing, was already scored for the same sentence in the same explanation language,
    by anyone. The latest such score is taken."""
    found = {}
    with db.connection() as conn:
        for a in answers:
            row = conn.execute(f"""
                select result from ai.semantic_answers
                where channel_id = %s and video_id = %s and sentence_index = %s and result is not null
                  and explanation_language = %s and original = %s
                  and {_SAME_TEXT.format('retelling')} = {_SAME_TEXT.format('%s')}
                order by scored_at desc nulls last limit 1""",
                (channel_id, video_id, a['sentence_index'], language, a['original'], a['retelling'])).fetchone()
            if row:
                found[a['sentence_index']] = row['result']
    return found


def word_indexes(email: str, channel: str, video: str, version: str) -> set[int]:
    with db.connection() as conn:
        rows = conn.execute("""select distinct sentence_index from ai.coach_attempts where email=%s
            and channel_id=%s and video_id=%s and transcript_hash=%s and mode='words'""",
                            (email, channel, video, version)).fetchall()
    return {r['sentence_index'] for r in rows}


def save_joint(email: str, channel: str, video: str, version: str, language: str, level: int | None,
               explanation: str, rows: list[dict], events: list[dict]) -> bool:
    """Store both halves atomically. Never overwrite an existing retelling with a revealed answer."""
    from insights import coach_repository
    with db.connection() as conn, conn.transaction():
        params = _key(email, channel, video, version=version, language=explanation, rows=Jsonb(rows))
        conn.execute("""insert into ai.semantic_sessions(email,channel_id,video_id,transcript_hash)
                        values (%(email)s,%(channel)s,%(video)s,%(version)s) on conflict do nothing""", params)
        saved = conn.execute(f"""
            insert into ai.semantic_answers(email,channel_id,video_id,sentence_index,original,
                                            retelling,explanation_language,paired_score)
            select email, channel_id, video_id, idx, original, retelling, %(language)s, score
            from ai.semantic_sessions cross join jsonb_to_recordset(%(rows)s)
                as r(idx int,original text,retelling text,score int)
            where {_KEY} and (transcript_hash is null or transcript_hash=%(version)s)
            on conflict do nothing""", params)
        if saved.rowcount != len(rows):
            raise ContentError("Joint answers already recorded", 409)
        conn.execute(f"""update ai.semantic_sessions set summary_status=null,summary=null,summary_started_at=null
                         where {_KEY} and summary_status is not null""", params)
        return coach_repository.record(email, channel, video, version, language, level, events, connection=conn)


def allow_retry(email: str, channel: str, video: str) -> bool:
    """One explicit retry per minute for a failed joint batch, never for an already scored answer."""
    with db.connection() as conn:
        row = conn.execute(f"""
            update ai.semantic_sessions set joint_retry_at=now() where {_KEY}
            and (joint_retry_at is null or joint_retry_at < now()-interval '1 minute')
            and exists(select 1 from ai.semantic_answers where {_KEY} and paired_score is not null
                       and result is null and check_state is distinct from 'blocked'
                       and (scoring_since is null or scoring_since < now() - %(stale)s))
            returning 1""", _key(email, channel, video, stale=STALE_CLAIM)).fetchone()
    return row is not None
