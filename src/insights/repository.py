"""Postgres access for AI video insights (ai.video_insights, see migrations 005, 006 and 011).

One row per video, transcript version and explanation language. A generation claims its row first,
so concurrent requests start it only once. The claim's started_at identifies it: its writes only land
while the row still has that started_at, so a generation taken over after a stall can't overwrite the new one.
"""
from datetime import datetime, timedelta
from typing import NamedTuple

from psycopg.types.json import Jsonb

from core import db

# A generating row not written for this long was interrupted (deploy, crash) and may be taken over
STALE_GENERATION = timedelta(minutes=10)
# A failed generation is retried once this has passed
RETRY_FAILED_AFTER = timedelta(minutes=10)

_COLUMNS = "output_language, transcript_hash, language, model, status, overview, sentences, created_at, updated_at"


def _json(value):
    return None if value is None else Jsonb(value)


def get_insight(channel_id, video_id, output_language, transcript_hash):
    with db.connection() as conn:
        return conn.execute(f"""select {_COLUMNS} from ai.video_insights
                                where channel_id = %s and video_id = %s and output_language = %s
                                  and transcript_hash = %s""",
                            (channel_id, video_id, output_language, transcript_hash)).fetchone()


def get_insights(channel_id, video_id, transcript_hash):
    """{output_language: row} for every language of this transcript version."""
    with db.connection() as conn:
        rows = conn.execute(f"""select {_COLUMNS} from ai.video_insights
                                where channel_id = %s and video_id = %s and transcript_hash = %s""",
                            (channel_id, video_id, transcript_hash)).fetchall()
    return {r['output_language']: r for r in rows}


def insight_hashes(output_language='zh'):
    """All finished (channel_id, video_id, transcript_hash) keys for this language."""
    with db.connection() as conn:
        rows = conn.execute("""select channel_id, video_id, transcript_hash from ai.video_insights
                               where output_language = %s and status = 'ready'""", (output_language,)).fetchall()
    return {(r['channel_id'], r['video_id'], r['transcript_hash']) for r in rows}


def save_insight(channel_id, video_id, transcript_hash, language, model, overview, sentences, usage,
                 output_language='zh'):
    """Import a finished insight without replacing an existing generation."""
    with db.connection() as conn:
        conn.execute("""
            insert into ai.video_insights
                (channel_id, video_id, output_language, transcript_hash, language, model, overview, sentences, usage,
                 status, started_at)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'ready', now())
            on conflict (channel_id, video_id, output_language, transcript_hash) do nothing""",
            (channel_id, video_id, output_language, transcript_hash, language, model, _json(overview),
             Jsonb(sentences), _json(usage)))


class Generation(NamedTuple):
    channel_id: str
    video_id: str
    output_language: str
    transcript_hash: str
    started_at: datetime


def claim_generation(channel_id, video_id, output_language, transcript_hash, language):
    """Mark the row as generating for this transcript. Returns the claim, or None if another
    generation holds it, it failed recently, or it is already done for this transcript."""
    with db.connection() as conn:
        row = conn.execute("""
            insert into ai.video_insights
                (channel_id, video_id, output_language, transcript_hash, language, model, overview, sentences,
                 status, started_at)
            values (%s, %s, %s, %s, %s, '', null, '[]', 'generating', now())
            on conflict (channel_id, video_id, output_language, transcript_hash) do update set
                language = excluded.language, model = '',
                overview = null, sentences = '[]', usage = null, status = 'generating',
                started_at = now(), created_at = now(), updated_at = now()
            where (ai.video_insights.status = 'generating'
                   and ai.video_insights.updated_at < now() - %s)
               or (ai.video_insights.status = 'failed' and ai.video_insights.updated_at < now() - %s)
            returning started_at""",
            (channel_id, video_id, output_language, transcript_hash, language, STALE_GENERATION,
             RETRY_FAILED_AFTER)).fetchone()
    return Generation(channel_id, video_id, output_language, transcript_hash, row['started_at']) if row else None


_OWNED = """channel_id = %s and video_id = %s and output_language = %s and transcript_hash = %s
            and started_at = %s and status = 'generating'"""


def save_progress(claim: Generation, overview, sentences):
    with db.connection() as conn:
        conn.execute(f"update ai.video_insights set overview = %s, sentences = %s, updated_at = now() where {_OWNED}",
                     (_json(overview), Jsonb(sentences), *claim))


def finish_generation(claim: Generation, model, overview, sentences, usage):
    with db.connection() as conn:
        updated = conn.execute(f"""update ai.video_insights set model = %s, overview = %s, sentences = %s, usage = %s,
                                           status = 'ready', created_at = now(), updated_at = now() where {_OWNED}""",
                               (model, _json(overview), Jsonb(sentences), _json(usage), *claim))
        return updated.rowcount == 1


def fail_generation(claim: Generation):
    with db.connection() as conn:
        conn.execute(f"update ai.video_insights set status = 'failed', updated_at = now() where {_OWNED}", claim)


def ready_insights():
    """Every finished insight, for jobs/check_saved_insights.py."""
    with db.connection() as conn:
        return conn.execute("select * from ai.video_insights where status = 'ready' order by channel_id, video_id").fetchall()


_UNCHANGED = ("channel_id = %(channel_id)s and video_id = %(video_id)s and output_language = %(output_language)s "
              "and transcript_hash = %(transcript_hash)s and status = 'ready' and updated_at = %(updated_at)s")


def replace_ready(row, overview, sentences):
    """Change a finished insight, unless it was written again since it was read."""
    with db.connection() as conn:
        conn.execute(f"update ai.video_insights set overview = %(new_overview)s, sentences = %(new_sentences)s "
                     f"where {_UNCHANGED}", {**row, 'new_overview': _json(overview), 'new_sentences': Jsonb(sentences),
                                             'overview': None, 'sentences': None, 'usage': None})


def discard_ready(row):
    """Hide a finished insight; the next learner to open the video starts a new one."""
    with db.connection() as conn:
        conn.execute(f"update ai.video_insights set status = 'failed', overview = null, sentences = '[]', "
                     f"updated_at = now() where {_UNCHANGED}", {**row, 'overview': None, 'sentences': None, 'usage': None})


def count_generations_since(period):
    """Generations started in the last `period` (a timedelta), across every video and language."""
    with db.connection() as conn:
        return conn.execute("select count(*) as n from ai.video_insights where started_at > now() - %s",
                            (period,)).fetchone()['n']


def find_words(words, output_language):
    """Matched word occurrences, with their video and version for the learner's glossary."""
    with db.connection() as conn:
        return conn.execute("""
            select v.channel_id, v.video_id, v.transcript_hash,
                   (s.n - 1)::integer as sentence_index,
                   lower(w->>'word') as word, lower(coalesce(w->>'lemma', '')) as lemma, w as entry
            from ai.video_insights v,
                 jsonb_array_elements(v.sentences) with ordinality as s(item, n),
                 jsonb_array_elements(case when jsonb_typeof(s.item->'words') = 'array' then s.item->'words'
                                           else '[]'::jsonb end) w
            where v.status = 'ready' and v.output_language = %s
              and (lower(w->>'word') = any(%s) or lower(w->>'lemma') = any(%s))""",
            (output_language, words, words)).fetchall()


def save_word_contexts(email: str, channel_id: str, video_id: str, version: str, items: list[dict]) -> None:
    with db.connection() as conn:
        conn.execute("""
            insert into ai.word_contexts (email, word, channel_id, video_id, transcript_hash, sentence_index, typed)
            select %s, c.word, %s, %s, %s, c.idx, c.typed
            from jsonb_to_recordset(%s) c(word text, idx integer, typed text)
            on conflict (email, word, channel_id, video_id, transcript_hash, sentence_index)
            do update set typed = excluded.typed, saved_at = now()""",
                     (email, channel_id, video_id, version, Jsonb(items)))


def delete_word_contexts(email: str, words: list[str]) -> None:
    with db.connection() as conn:
        conn.execute("delete from ai.word_contexts where email = %s and word = any(%s)", (email, words))


def saved_word_contexts(email: str, words: list[str], output_language: str) -> list[dict]:
    """Only this account's most recent examples. The meaning follows the active explanation language."""
    with db.connection() as conn:
        return conn.execute("""
            with recent as (
                select *, row_number() over (partition by word order by saved_at desc, sentence_index) as rn
                from ai.word_contexts where email = %s and word = any(%s)
            )
            select r.word, r.channel_id, r.video_id, r.transcript_hash, r.sentence_index, r.typed,
                   v.overview->'key_vocabulary' as vocabulary
            from recent r left join ai.video_insights v
                on (v.channel_id, v.video_id, v.transcript_hash) = (r.channel_id, r.video_id, r.transcript_hash)
                and v.output_language = %s and v.status = 'ready'
            where r.rn <= 4 order by r.rn""", (email, words, output_language)).fetchall()
