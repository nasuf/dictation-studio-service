"""Postgres access for semantic dictation (ai.semantic_sessions and ai.semantic_answers, migrations 008 and 012).

Scoring claims the unscored answers first (scoring_since), so two runs never score the same answer; its
results only land while the answer still holds the retelling it scored. The overall summary is claimed
the same way (summary_started_at), and only the claiming run may write it.
"""
from datetime import timedelta

from psycopg.types.json import Jsonb

from content.errors import ContentError
from core import db

# A claim older than this was interrupted (deploy, crash, timeout) and the answer may be claimed again
STALE_CLAIM = timedelta(minutes=2)

_KEY = "email = %(email)s and channel_id = %(channel)s and video_id = %(video)s"


def _key(email, channel_id, video_id, **extra):
    return {'email': email, 'channel': channel_id, 'video': video_id, **extra}


def get_session(email, channel_id, video_id):
    with db.connection() as conn:
        return conn.execute(f"""select transcript_hash, charged, summary_status, summary_started_at, summary, summary_scored,
                                       summary_at, summary_started_at < now() - %(stale)s as summary_stale
                                from ai.semantic_sessions where {_KEY}""",
                            _key(email, channel_id, video_id, stale=STALE_CLAIM)).fetchone()


def session_editions(email: str) -> dict[tuple[str, str], str | None]:
    """Read all of one learner's session versions in one indexed query for the glossary."""
    with db.connection() as conn:
        rows = conn.execute("select channel_id, video_id, transcript_hash from ai.semantic_sessions where email = %s",
                            (email,)).fetchall()
    return {(r['channel_id'], r['video_id']): r['transcript_hash'] for r in rows}


def get_answers(email, channel_id, video_id):
    """Every answer of the session, in sentence order."""
    with db.connection() as conn:
        return conn.execute(f"""select sentence_index, original, retelling, attempts, result,
                                       scoring_since is not null and scoring_since >= now() - %(stale)s as scoring
                                from ai.semantic_answers where {_KEY} order by sentence_index""",
                            _key(email, channel_id, video_id, stale=STALE_CLAIM)).fetchall()


def save_answer(email, channel_id, video_id, index, original, retelling, max_attempts, language=None, *,
                transcript_hash: str):
    """Store (or replace) the retelling of one sentence; a replaced one is scored again.
    Returns the attempt number, or None when a scored sentence was answered max_attempts times already.
    Replacing an answer not yet scored (or claimed for scoring) costs no attempt, and an unchanged
    retelling keeps its score and attempt count."""
    params = _key(email, channel_id, video_id, index=index, original=original, retelling=retelling,
                  max=max_attempts, language=language, version=transcript_hash)
    with db.connection() as conn, conn.transaction():
        conn.execute("""insert into ai.semantic_sessions (email, channel_id, video_id, transcript_hash)
                        values (%(email)s, %(channel)s, %(video)s, %(version)s) on conflict do nothing""", params)
        # Recheck the winner in the transaction in case a simultaneous first
        # answer created the session for a different transcript version.
        row = conn.execute(f"""
            insert into ai.semantic_answers (email, channel_id, video_id, sentence_index, original, retelling,
                                             explanation_language)
            select email, channel_id, video_id, %(index)s, %(original)s, %(retelling)s, %(language)s
              from ai.semantic_sessions where {_KEY} and (transcript_hash is null or transcript_hash = %(version)s)
            on conflict (email, channel_id, video_id, sentence_index) do update set
                retelling = excluded.retelling,
                explanation_language = excluded.explanation_language,
                attempts = ai.semantic_answers.attempts
                           + (ai.semantic_answers.result is not null or ai.semantic_answers.scoring_since is not null)::int,
                result = null, scoring_since = null, answered_at = now(), scored_at = null
            where ai.semantic_answers.retelling is distinct from excluded.retelling
              and ai.semantic_answers.original = excluded.original
              and (ai.semantic_answers.attempts < %(max)s
                   or (ai.semantic_answers.result is null and ai.semantic_answers.scoring_since is null))
            returning attempts""", params).fetchone()
        if row:
            return row['attempts']
        current = conn.execute(f"""select attempts, retelling from ai.semantic_answers
                                   join ai.semantic_sessions using (email, channel_id, video_id)
                                   where {_KEY} and sentence_index = %(index)s and original = %(original)s
                                     and (transcript_hash is null or transcript_hash = %(version)s)""", params).fetchone()
        if not current:
            raise ContentError("Saved retelling belongs to a different transcript edition", 409)
        return current['attempts'] if current['retelling'] == retelling else None


def count_pending(email, channel_id, video_id):
    """Unscored answers no live run has claimed."""
    with db.connection() as conn:
        return conn.execute(f"""select count(*) as n from ai.semantic_answers
                                where {_KEY} and result is null
                                  and (scoring_since is null or scoring_since < now() - %(stale)s)""",
                            _key(email, channel_id, video_id, stale=STALE_CLAIM)).fetchone()['n']


def claim_pending(email, channel_id, video_id, limit):
    """Claim up to `limit` unscored answers (the earliest sentences first) that no live request holds."""
    with db.connection() as conn:
        # Materialized, so the limit holds: a subquery in the where clause may be run more than once
        return conn.execute(f"""
            with picked as materialized (
                select sentence_index from ai.semantic_answers
                where {_KEY} and result is null
                  and (scoring_since is null or scoring_since < now() - %(stale)s)
                order by sentence_index limit %(limit)s
                for update skip locked)
            update ai.semantic_answers a set scoring_since = now() from picked
            where a.email = %(email)s and a.channel_id = %(channel)s and a.video_id = %(video)s
              and a.sentence_index = picked.sentence_index
            returning a.sentence_index, a.original, a.retelling""",
            _key(email, channel_id, video_id, limit=limit, stale=STALE_CLAIM)).fetchall()


def save_result(email, channel_id, video_id, index, retelling, result):
    """Store a score, unless the answer was replaced while it was being scored."""
    with db.connection() as conn:
        conn.execute(f"""update ai.semantic_answers set result = %(result)s, scoring_since = null, scored_at = now()
                         where {_KEY} and sentence_index = %(index)s and retelling = %(retelling)s""",
                     _key(email, channel_id, video_id, index=index, retelling=retelling, result=Jsonb(result)))


def release(email, channel_id, video_id, indexes):
    """Give back claims after a failed scoring, so the next request retries them."""
    with db.connection() as conn:
        conn.execute(f"""update ai.semantic_answers set scoring_since = null
                         where {_KEY} and sentence_index = any(%(indexes)s) and result is null""",
                     _key(email, channel_id, video_id, indexes=list(indexes)))


def mark_charged(email, channel_id, video_id):
    """True only for the request that marked the session charged (so the quota use is recorded once)."""
    with db.connection() as conn:
        row = conn.execute(f"""update ai.semantic_sessions set charged = true where {_KEY} and not charged
                               returning 1 as marked""", _key(email, channel_id, video_id)).fetchone()
    return row is not None


def claim_summary(email, channel_id, video_id):
    """started_at if this run may write the summary: none is being written, or that one stalled."""
    with db.connection() as conn:
        row = conn.execute(f"""
            update ai.semantic_sessions set summary_status = 'generating', summary_started_at = now()
            where {_KEY} and (summary_status is distinct from 'generating' or summary_started_at < now() - %(stale)s)
            returning summary_started_at""", _key(email, channel_id, video_id, stale=STALE_CLAIM)).fetchone()
    return row['summary_started_at'] if row else None


def save_summary(email, channel_id, video_id, started_at, summary, scored):
    with db.connection() as conn:
        conn.execute(f"""update ai.semantic_sessions set summary_status = 'ready', summary = %(summary)s,
                                summary_scored = %(scored)s, summary_at = now()
                         where {_KEY} and summary_started_at = %(started)s""",
                     _key(email, channel_id, video_id, summary=Jsonb(summary), scored=scored, started=started_at))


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
