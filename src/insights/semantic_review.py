"""Bounded, idempotent meaning practice from an owned cross-video report."""

import hashlib
import json
import logging
import threading

from psycopg.types.json import Jsonb

from content.errors import ContentError
from core import db
from insights import coach, coach_repository, moderation, semantic, semantic_repository, semantic_service
from payments import entitlements
from users import explanation_language

LIMITS = dict(zip(('trial', 'full'), entitlements.AI_LIMITS['report_retry']), perSentence=2)
log = logging.getLogger(__name__)
_LINE = """email=%(email)s and channel_id=%(ch)s and video_id=%(vid)s
           and transcript_hash=%(version)s and sentence_index=%(idx)s"""
_LIVE = "(state='ready' or (state='pending' and started_at>=now()-interval '3 minutes'))"


def _spawn(work):
    threading.Thread(target=work, daemon=True, name='semantic-review').start()


def _line(row: dict) -> tuple:
    return row['channel_id'], row['video_id'], row['transcript_hash'], row['sentence_index']


def remaining(email: str, sources: list) -> dict:
    """One indexed query per set of clips, never one query per sentence."""
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            select channel_id,video_id,transcript_hash,sentence_index,count(*) as n
            from ai.listening_retries join jsonb_to_recordset(%s)
                as s(channel_id text,video_id text,transcript_hash text)
                using(channel_id,video_id,transcript_hash)
            where email=%s and model_used and {_LIVE}
            group by channel_id,video_id,transcript_hash,sentence_index
            """,
            (Jsonb(sources), email),
        ).fetchall()
    return {_line(row): max(0, LIMITS['perSentence'] - row['n']) for row in rows}


def receipt(email: str, ticket: int) -> dict:
    with db.connection() as conn:
        row = conn.execute(
            f"""
            select id, case when state='pending' and started_at<now()-interval '3 minutes'
                            then 'failed' else state end as status,result,
                   greatest(0,%s - (select count(*) from ai.listening_retries r where
                       (r.email,r.channel_id,r.video_id,r.transcript_hash,r.sentence_index)=
                       (t.email,t.channel_id,t.video_id,t.transcript_hash,t.sentence_index) and model_used and {_LIVE}))
                    as "attemptsLeft"
            from ai.listening_retries t where email=%s and id=%s
            """,
            (LIMITS['perSentence'], email, ticket),
        ).fetchone()
    if not row:
        raise ContentError('Review unavailable', 404)
    return row


def _claim(params: dict) -> tuple[int, object | None, dict | None]:
    """Pending work holds a slot; duplicate submissions, cached grades and failures spend none."""
    with db.connection() as conn, conn.transaction():
        conn.execute('select pg_advisory_xact_lock(hashtext(%s),1719)', (params['email'],))
        prior = conn.execute(
            f"""
            select id, state, result, {_LIVE} as live, failures,
                   started_at>now()-interval '30 seconds' as cooldown
            from ai.listening_retries where {_LINE} and signature=%(signature)s""",
            params,
        ).fetchone()
        if prior and prior['live']:
            return prior['id'], None, prior['result']
        if prior and (prior['cooldown'] or prior['failures'] >= 3):
            raise ContentError('retry_later', 429)
        if params['model']:
            counts = conn.execute(
                f"""
                select count(*) filter(where {_LINE} and {_LIVE}) as per_line,
                       count(*) filter(where trial=%(trial)s and started_at>=%(since)s and {_LIVE}) as account,
                       count(*) filter(where started_at>=now()-interval '1 hour' and state='failed') as failed,
                       count(*) filter(where state='pending' and {_LIVE}) as queued
                from ai.listening_retries where email=%(email)s and model_used""",
                params,
            ).fetchone()
            assert counts
            if counts['per_line'] >= LIMITS['perSentence']:
                raise ContentError('sentence_limit', 429)
            if counts['account'] >= params['limit']:
                raise ContentError('account_limit', 429)
            if counts['queued'] >= 2 or counts['failed'] >= 5:
                raise ContentError('retry_later', 429)
        job = conn.execute(
            """
            insert into ai.listening_retries(email,channel_id,video_id,transcript_hash,sentence_index,
                                             signature,state,model_used,trial)
            values (%(email)s,%(ch)s,%(vid)s,%(version)s,%(idx)s,%(signature)s,'pending',%(model)s,%(trial)s)
            on conflict(email,channel_id,video_id,transcript_hash,sentence_index,signature)
            do update set started_at=now(), state='pending',model_used=excluded.model_used, trial=excluded.trial, result=null
            returning id,started_at""",
            params,
        ).fetchone()
        assert job
        return job['id'], job['started_at'], None


def _record(conn, params: dict, result: dict, event_id: str):
    coach_repository.record(
        params['email'],
        params['ch'],
        params['vid'],
        params['version'],
        params['lang'],
        params['level'],
        [
            dict(
                id=event_id,
                idx=params['idx'],
                mode='semantic',
                units=0,
                score=result['score'],
                skills=[],
                errors=[],
                impact=result['accuracy'] < 3,
                dimensions={k: result[k] for k in semantic.DIMENSIONS},
                meaning_points=result['points'],
                review=True,
            )
        ],
        connection=conn,
    )


def _finish(params: dict, ticket: int, stamp, grade: dict | None) -> None:
    with db.connection() as conn, conn.transaction():
        row = conn.execute(
            """
            update ai.listening_retries set state=%s,result=%s,failures=failures+%s
            where id=%s and email=%s and started_at=%s and state='pending' returning id""",
            (
                'ready' if grade else 'failed',
                Jsonb(grade) if grade else None,
                0 if grade else 1,
                ticket,
                params['email'],
                stamp,
            ),
        ).fetchone()
        if row and grade:
            _record(conn, params, grade, f'retell:{ticket}')


def _repeat_for_plan(params: dict, result: dict, ticket: int) -> None:
    # Reusing a grade in a later exercise needs a new completion receipt, but a network
    # retry of the same answer in the same exercise must not create a second measurement.
    with db.connection() as conn, conn.transaction():
        target = dict(
            channel_id=params['ch'],
            video_id=params['vid'],
            transcript_hash=params['version'],
            idx=params['idx'],
            mode='semantic',
        )
        active = conn.execute(
            """
            select d.started_at from ai.listening_days d join ai.listening_reports r on d.report_id=r.id
            where r.email=%s and r.id=%s and d.completed_at is null and d.targets @> %s
            order by d.started_at desc limit 1""",
            (params['email'], params['report'], Jsonb([target])),
        ).fetchone()
        if (
            active
            and not conn.execute(
                f"""select 1 from ai.coach_attempts where {_LINE}
                and mode='semantic' and not first_try and recorded_at>=%(since)s""",
                {**params, 'since': active['started_at']},
            ).fetchone()
        ):
            _record(conn, params, result, f"retell:{ticket}:{active['started_at'].isoformat()}")


def submit(email: str, report_id: int, data: dict) -> dict:
    from insights import listening_reports as reports

    if not isinstance(data, dict) or not isinstance(data.get('retelling'), str):
        raise ContentError('Invalid retelling', 400)
    text, idx = data['retelling'].strip(), data.get('index')
    if not text or len(text) > 1000 or '\x00' in text or type(idx) is not int or idx < 0:
        raise ContentError('Invalid retelling', 400)
    report = reports.get(email, report_id)
    ch, vid, version = data.get('channelId'), data.get('videoId'), data.get('transcriptVersion')
    if not any(
        (s['channel_id'], s['video_id'], s['transcript_hash']) == (ch, vid, version) for s in report['sources']
    ):
        raise ContentError('Exercise unavailable', 404)
    source = reports._source(email, (ch, vid, version))
    if not source or idx >= len(source[1]):
        raise ContentError('Exercise unavailable', 404)
    video, lines = source
    original = lines[idx]['transcript'].strip()
    with db.connection() as conn:
        baseline = conn.execute(
            """
            select 1 from ai.coach_attempts where email=%(email)s and channel_id=%(ch)s and video_id=%(vid)s
              and transcript_hash=%(ver)s and sentence_index=%(idx)s and mode='semantic' and first_try
              and recorded_at<=%(cutoff)s
            union all
            select 1 from ai.listening_saved join ai.listening_imports using(email)
            where email=%(email)s and channel_id=%(ch)s and video_id=%(vid)s and transcript_hash=%(ver)s
              and sentence_index=%(idx)s and mode='semantic' and state='done' and completed_at<=%(cutoff)s
            """,
            dict(email=email, ch=ch, vid=vid, ver=version, idx=idx, cutoff=report['cutoff']),
        ).fetchone()
    if not baseline or not report['content'].get('semanticCount'):
        raise ContentError('No graded retelling on this report', 403)
    language = explanation_language.for_email(email) or 'en'
    signature = hashlib.sha256(json.dumps([language, ' '.join(text.lower().split())]).encode()).hexdigest()
    cached = semantic_repository.find_scored(
        ch, vid, language, [dict(sentence_index=idx, original=original, retelling=text)]
    ).get(idx)
    account = entitlements.Account(email)
    params = dict(
        email=email,
        ch=ch,
        vid=vid,
        version=version,
        idx=idx,
        lang=report['language'],
        level=coach.level_of(video),
        report=report_id,
        signature=signature,
        model=not cached,
        limit=LIMITS['trial' if account.trial else 'full'],
        trial=account.trial,
        since=account.since,
    )
    if not cached:
        moderation.refuse_blocked(email, 'retelling', [text])
    ticket, stamp, existing = _claim(params)
    if stamp is None:
        if existing:
            _repeat_for_plan(params, existing, ticket)
        return receipt(email, ticket)
    if cached:
        _finish(params, ticket, stamp, cached)
    else:

        def work():
            grade = None
            try:
                points = semantic_repository.get_points(ch, vid, language, {idx: original})
                item = semantic_service._items(
                    [dict(sentence_index=idx, original=original, retelling=text)],
                    [row['transcript'] for row in lines],
                    points,
                )
                moderation.require_clear(email, 'retelling', [text], f'retry:{ticket}', patient=True)
                results, _ = semantic.score_retellings(item, report['language'], language, review=True)
                grade = semantic_service.shown_results(email, 'retelling', results, f'retry:{ticket}').get(idx)
            except Exception as exc:
                log.warning('Semantic practice unavailable: %s', type(exc).__name__)
            finally:
                _finish(params, ticket, stamp, grade)

        _spawn(work)
    return receipt(email, ticket)
