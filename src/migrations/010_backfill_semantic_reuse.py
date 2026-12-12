"""Fill in what 009 added for the semantic answers scored before it, with no model call:
  - semantic_answers.explanation_language: the language the answer's feedback was written in, taken to be
    its user's explanation language now (it can only have changed since if they changed it in their profile)
  - ai.semantic_points: each scored sentence's meaning points, from its result, so later learners of the
    sentence get them instead of having the model break it down again

Redis is only read. Stored points are never replaced, and a rerun changes nothing.
"""
import logging

from users import explanation_language

logger = logging.getLogger(__name__)


def run(conn):
    emails = [r['email'] for r in conn.execute(
        "select distinct email from ai.semantic_answers where explanation_language is null").fetchall()]
    languages = {email: explanation_language.for_email(email) for email in emails}
    with conn.cursor() as cur:
        cur.executemany("""update ai.semantic_answers set explanation_language = %(language)s
                           where email = %(email)s and explanation_language is null""",
                        [{'email': e, 'language': l} for e, l in languages.items()])

    # The latest scoring of each sentence and language gives its points
    rows = conn.execute("""
        select distinct on (channel_id, video_id, sentence_index, explanation_language)
               channel_id, video_id, sentence_index, explanation_language, original, result->'points' as points
        from ai.semantic_answers
        where result is not null and explanation_language is not null
          and jsonb_typeof(result->'points') = 'array' and jsonb_array_length(result->'points') > 0
        order by channel_id, video_id, sentence_index, explanation_language, scored_at desc nulls last""").fetchall()
    entries = []
    for r in rows:
        texts = [p['text'] for p in r['points'] if isinstance(p, dict) and str(p.get('text') or '').strip()]
        if len(texts) == len(r['points']):
            entries.append({**r, 'texts': texts})
    with conn.cursor() as cur:
        cur.executemany("""
            insert into ai.semantic_points (channel_id, video_id, sentence_index, explanation_language, original, points)
            values (%(channel_id)s, %(video_id)s, %(sentence_index)s, %(explanation_language)s, %(original)s,
                    to_jsonb(%(texts)s::text[]))
            on conflict do nothing""", entries)
    logger.info(f"Semantic answers of {len(languages)} users given their explanation language; "
                f"points stored for {len(entries)} sentences")
