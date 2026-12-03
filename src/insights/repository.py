"""Postgres access for AI video insights (ai.video_insights, see migrations/005_video_insights.sql)."""
from psycopg.types.json import Jsonb

from core import db


def get_insight(channel_id, video_id):
    with db.connection() as conn:
        return conn.execute("""select transcript_hash, language, model, overview, sentences, created_at
                               from ai.video_insights where channel_id = %s and video_id = %s""",
                            (channel_id, video_id)).fetchone()


def insight_hashes():
    """{(channel_id, video_id): transcript_hash} for every stored insight."""
    with db.connection() as conn:
        rows = conn.execute("select channel_id, video_id, transcript_hash from ai.video_insights").fetchall()
    return {(r['channel_id'], r['video_id']): r['transcript_hash'] for r in rows}


def save_insight(channel_id, video_id, transcript_hash, language, model, overview, sentences, usage):
    with db.connection() as conn:
        conn.execute("""
            insert into ai.video_insights
                (channel_id, video_id, transcript_hash, language, model, overview, sentences, usage)
            values (%s, %s, %s, %s, %s, %s, %s, %s)
            on conflict (channel_id, video_id) do update set
                transcript_hash = excluded.transcript_hash, language = excluded.language, model = excluded.model,
                overview = excluded.overview, sentences = excluded.sentences, usage = excluded.usage,
                created_at = now()""",
            (channel_id, video_id, transcript_hash, language, model, Jsonb(overview), Jsonb(sentences), Jsonb(usage)))
