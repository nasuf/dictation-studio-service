"""Postgres access for AI video insights (ai.video_insights, see migrations 005 and 006).

One row per video and explanation language. A generation claims its row first (status 'generating'),
so concurrent requests start it only once. The claim's started_at identifies it: its writes only land
while the row still has that started_at, so a generation taken over after a stall can't overwrite the new one.
"""
from datetime import timedelta

from psycopg.types.json import Jsonb

from core import db

# A generating row not written for this long was interrupted (deploy, crash) and may be taken over
STALE_GENERATION = timedelta(minutes=10)
# A failed generation is retried once this has passed
RETRY_FAILED_AFTER = timedelta(minutes=10)

_COLUMNS = "output_language, transcript_hash, language, model, status, overview, sentences, created_at, updated_at"


def _json(value):
    return None if value is None else Jsonb(value)


def get_insight(channel_id, video_id, output_language='zh'):
    with db.connection() as conn:
        return conn.execute(f"""select {_COLUMNS} from ai.video_insights
                                where channel_id = %s and video_id = %s and output_language = %s""",
                            (channel_id, video_id, output_language)).fetchone()


def get_insights(channel_id, video_id):
    """{output_language: row} for every language of the video."""
    with db.connection() as conn:
        rows = conn.execute(f"select {_COLUMNS} from ai.video_insights where channel_id = %s and video_id = %s",
                            (channel_id, video_id)).fetchall()
    return {r['output_language']: r for r in rows}


def insight_hashes(output_language='zh'):
    """{(channel_id, video_id): transcript_hash} for every finished insight in that language."""
    with db.connection() as conn:
        rows = conn.execute("""select channel_id, video_id, transcript_hash from ai.video_insights
                               where output_language = %s and status = 'ready'""", (output_language,)).fetchall()
    return {(r['channel_id'], r['video_id']): r['transcript_hash'] for r in rows}


def save_insight(channel_id, video_id, transcript_hash, language, model, overview, sentences, usage,
                 output_language='zh'):
    """Store a finished insight (the batch job), replacing whatever the row held."""
    with db.connection() as conn:
        conn.execute("""
            insert into ai.video_insights
                (channel_id, video_id, output_language, transcript_hash, language, model, overview, sentences, usage,
                 status, started_at)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'ready', now())
            on conflict (channel_id, video_id, output_language) do update set
                transcript_hash = excluded.transcript_hash, language = excluded.language, model = excluded.model,
                overview = excluded.overview, sentences = excluded.sentences, usage = excluded.usage,
                status = 'ready', started_at = excluded.started_at, created_at = now(), updated_at = now()""",
            (channel_id, video_id, output_language, transcript_hash, language, model, _json(overview),
             Jsonb(sentences), _json(usage)))


def claim_generation(channel_id, video_id, output_language, transcript_hash, language):
    """Mark the row as generating for this transcript. Returns the claim's started_at, or None if another
    generation holds it, it failed recently, or it is already done for this transcript."""
    with db.connection() as conn:
        row = conn.execute("""
            insert into ai.video_insights
                (channel_id, video_id, output_language, transcript_hash, language, model, overview, sentences,
                 status, started_at)
            values (%s, %s, %s, %s, %s, '', null, '[]', 'generating', now())
            on conflict (channel_id, video_id, output_language) do update set
                transcript_hash = excluded.transcript_hash, language = excluded.language, model = '',
                overview = null, sentences = '[]', usage = null, status = 'generating',
                started_at = now(), created_at = now(), updated_at = now()
            where ai.video_insights.transcript_hash <> excluded.transcript_hash
               or (ai.video_insights.status = 'generating'
                   and ai.video_insights.updated_at < now() - %s)
               or (ai.video_insights.status = 'failed' and ai.video_insights.updated_at < now() - %s)
            returning started_at""",
            (channel_id, video_id, output_language, transcript_hash, language, STALE_GENERATION,
             RETRY_FAILED_AFTER)).fetchone()
    return row['started_at'] if row else None


_OWNED = "channel_id = %s and video_id = %s and output_language = %s and started_at = %s and status = 'generating'"


def save_progress(channel_id, video_id, output_language, started_at, overview, sentences):
    with db.connection() as conn:
        conn.execute(f"update ai.video_insights set overview = %s, sentences = %s, updated_at = now() where {_OWNED}",
                     (_json(overview), Jsonb(sentences), channel_id, video_id, output_language, started_at))


def finish_generation(channel_id, video_id, output_language, started_at, model, overview, sentences, usage):
    with db.connection() as conn:
        conn.execute(f"""update ai.video_insights set model = %s, overview = %s, sentences = %s, usage = %s,
                                status = 'ready', created_at = now(), updated_at = now() where {_OWNED}""",
                     (model, _json(overview), Jsonb(sentences), _json(usage),
                      channel_id, video_id, output_language, started_at))


def fail_generation(channel_id, video_id, output_language, started_at):
    with db.connection() as conn:
        conn.execute(f"update ai.video_insights set status = 'failed', updated_at = now() where {_OWNED}",
                     (channel_id, video_id, output_language, started_at))


def count_generations_since(period):
    """Generations started in the last `period` (a timedelta), across every video and language."""
    with db.connection() as conn:
        return conn.execute("select count(*) as n from ai.video_insights where started_at > now() - %s",
                            (period,)).fetchone()['n']


def find_words(words):
    """Analyzed words from every insight whose form or lemma is in `words` (lowercase):
    [{'word', 'lemma', 'output_language', 'entry'}], one row per occurrence."""
    with db.connection() as conn:
        return conn.execute("""
            select lower(w->>'word') as word, lower(coalesce(w->>'lemma', '')) as lemma, v.output_language,
                   w as entry
            from ai.video_insights v,
                 jsonb_array_elements(v.sentences) s,
                 jsonb_array_elements(case when jsonb_typeof(s->'words') = 'array' then s->'words'
                                           else '[]'::jsonb end) w
            where lower(w->>'word') = any(%s) or lower(w->>'lemma') = any(%s)""",
            (words, words)).fetchall()
