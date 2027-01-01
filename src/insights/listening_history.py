"""One lazy, resumable import of the learner's saved answers. Never grade old text with a model."""

import json
import logging
import subprocess
import threading
from collections import defaultdict
from datetime import datetime, timezone
from itertools import batched
from pathlib import Path
from uuid import uuid4

from psycopg.types.json import Jsonb

from content import repository as videos, transcript_versions
from content.difficulty import transcript_hash
from core import db
from insights import coach
from users import repository as users

log = logging.getLogger(__name__)
_GRADER = Path(__file__).with_name('history_grader.cjs')
_slots = threading.BoundedSemaphore(1)
# Raise it when the grader measures something new. Saved answers are then measured again.
_VERSION = 3
_LANGS = ('en', 'ja', 'zh', 'ko', 'de', 'es', 'fr')


def _state(email: str) -> dict | None:
    with db.connection() as conn:
        return conn.execute(
            """
            select case when state='done' and version<%s then 'outdated' else state end as state, touched_at < now() - case when state='failed' then interval '1 minute'
                                                else interval '5 minutes' end as stale
            from ai.listening_imports where email=%s""",
            (_VERSION, email),
        ).fetchone()


def _claim(email: str, token, empty: bool) -> bool:
    with db.connection() as conn:
        return (
            conn.execute(
                """
            insert into ai.listening_imports as i(email,state,token,completed_at,version)
            values (%s,%s,%s,case when %s then now() end,%s)
            on conflict(email) do update set version=excluded.version,token=excluded.token,state=excluded.state,touched_at=now(),
                                          -- Reports made after the first import keep reading these answers
                                          completed_at=coalesce(i.completed_at,excluded.completed_at)
            where (i.state='pending' and i.touched_at<now()-interval '5 minutes')
               or (i.state='failed' and i.touched_at<now()-interval '1 minute')
               or (i.state='done' and i.version<excluded.version)
            """,
                (email, 'done' if empty else 'pending', token, empty, _VERSION),
            ).rowcount
            == 1
        )


def _saved_semantic(email: str) -> list[dict]:
    # A stored result belongs to the answer on that row. An older unscored retelling cannot be inferred.
    with db.connection() as conn:
        return conn.execute(
            """
            select a.channel_id,a.video_id,s.transcript_hash,a.sentence_index,a.original,
                   a.result,a.answered_at from ai.semantic_answers a
            join ai.semantic_sessions s using(email,channel_id,video_id)
            where a.email=%s and a.result is not null and not exists(
                select from ai.coach_attempts c where c.email=a.email and c.channel_id=a.channel_id
                  and c.video_id=a.video_id and c.sentence_index=a.sentence_index and c.first_try
                  and c.mode='semantic' and c.transcript_hash=s.transcript_hash)
            """,
            (email,),
        ).fetchall()


def _save(email: str, token, rows: list[dict]) -> None:
    with db.connection() as conn, conn.transaction():
        if not conn.execute(
            """update ai.listening_imports set touched_at=now()
                               where email=%s and token=%s and state='pending'""",
            (email, token),
        ).rowcount:
            raise RuntimeError('Import superseded')
        if rows:
            conn.execute(
                """
                insert into ai.listening_saved
                    (email,channel_id,video_id,transcript_hash,language,level,sentence_index,mode,score,units,
                     skills,errors,impact,dimensions,wrong_words,meaning_points,practiced_at,details)
                select %s,channel_id,video_id,version,lang,level,idx,mode,score,units,skills,errors,
                    impact,dimensions,wrong_words,points,stamp,details
                from jsonb_to_recordset(%s) r(channel_id text, video_id text, version text, lang text,
                    level int,idx int,mode text,score int,units int,skills text[],errors text[],impact boolean,
                    dimensions jsonb,wrong_words jsonb,points jsonb,stamp timestamptz,details jsonb)
                where not exists(select 1 from ai.coach_attempts a where a.email=%s and a.mode=r.mode
                    and a.channel_id=r.channel_id and a.video_id=r.video_id and a.transcript_hash=r.version
                    and a.sentence_index=r.idx and a.first_try)
                on conflict(email,channel_id,video_id,transcript_hash,sentence_index,mode) do update
                set score=excluded.score,units=excluded.units,skills=excluded.skills,errors=excluded.errors,
                    impact=excluded.impact,wrong_words=excluded.wrong_words,details=excluded.details
                -- A review since then may have replaced the saved answer. Keep what was measured before it.
                where excluded.mode='words' and not exists(select from ai.coach_attempts a
                    where a.email=excluded.email and a.mode='words' and a.channel_id=excluded.channel_id
                      and a.video_id=excluded.video_id and a.transcript_hash=excluded.transcript_hash
                      and a.sentence_index=excluded.sentence_index)
                """,
                (email, Jsonb(rows), email),
            )
            # First answers recorded before the details existed, when the saved text is still that answer
            conn.execute(
                """
                update ai.coach_attempts a set details=r.details,errors=r.errors,skills=r.skills,
                                               wrong_words=r.wrong_words,impact=r.impact
                from jsonb_to_recordset(%s) r(channel_id text,video_id text,version text,idx int,mode text,score int,
                    skills text[],errors text[],impact boolean,wrong_words jsonb,details jsonb)
                where a.email=%s and a.first_try and a.mode='words' and r.mode='words' and a.details is null
                  and a.channel_id=r.channel_id and a.video_id=r.video_id and a.transcript_hash=r.version
                  and a.sentence_index=r.idx and r.details is not null
                  and (a.score=r.score or not exists(select from ai.coach_attempts b
                      where b.email=a.email and b.mode='words' and not b.first_try and b.channel_id=a.channel_id
                        and b.video_id=a.video_id and b.transcript_hash=a.transcript_hash
                        and b.sentence_index=a.sentence_index))
                """,
                (Jsonb(rows), email),
            )


def _finish(email: str, token, success: bool) -> bool:
    with db.connection() as conn:
        return (
            conn.execute(
                """update ai.listening_imports set state=%s,touched_at=now(),
                                   completed_at=coalesce(completed_at,case when %s then now() end)
                               where email=%s and token=%s and state='pending'""",
                ('done' if success else 'failed', success, email, token),
            ).rowcount
            == 1
        )


def _saved_time(value) -> str | None:
    # A video-level save time can order archived videos. Never use it as a first-attempt timestamp.
    try:
        seconds = float(value)
        if seconds > 1e11:
            seconds /= 1000
        if 946684800 <= seconds <= datetime.now(timezone.utc).timestamp():
            return datetime.fromtimestamp(seconds, timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def _inputs(data) -> dict:
    if isinstance(data, str) and data.lstrip().startswith(('{', '[')):
        try:
            data = json.loads(data)
        except ValueError:
            return {}
    if isinstance(data, list):
        data = dict(enumerate(data))
    if not isinstance(data, dict):
        return {}
    return {
        int(i): text.strip()
        for i, text in data.items()
        if str(i).isascii()
        and str(i).isdigit()
        and len(str(i)) <= 7
        and isinstance(text, str)
        and text.strip()
        and len(text) <= 1500
        and '\x00' not in text
    }


def _grade(entries: list[dict]) -> list[dict]:
    # Fixed executable and script, JSON on stdin only. Never interpolate answers into JS, logs or a command.
    result = subprocess.run(
        ['node', '--max-old-space-size=128', str(_GRADER)],
        check=True,
        input=json.dumps(entries).encode(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=40,
    )
    grades = json.loads(result.stdout)
    if not isinstance(grades, list) or len(grades) != len(entries):
        raise ValueError('Incomplete history measurements')
    return grades


def _edition(key: tuple, version: str):
    ch, vid = key
    channel = videos.get_channel(ch)
    if not channel or channel.get('visibility') != 'public' or channel.get('language') not in _LANGS:
        return None
    video = videos.get_video(ch, vid)
    if not video or video.get('visibility') != 'public':
        return None
    raw = video.get('transcript')
    if not raw:
        return None
    if transcript_hash(raw) != version:
        raw = videos.redis_resource_client.hget(transcript_versions.keys(ch, vid)[0], version)
    if not raw or transcript_hash(raw) != version:
        return None
    try:
        lines = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(lines, list) or not lines:
        return None
    return lines, dict(
        channel_id=ch, video_id=vid, version=version, lang=channel['language'], level=coach.level_of(video)
    )


def _semantic(base: dict, lines: list, saved: dict) -> dict | None:
    idx, grade = saved['sentence_index'], saved['result']
    if saved['transcript_hash'] not in (None, base['version']) or not 0 <= idx < len(lines):
        return None
    if not isinstance(lines[idx], dict) or saved['original'] != str(lines[idx].get('transcript') or '').strip():
        return None
    if not isinstance(grade, dict) or type(grade.get('score')) is not int or not 0 <= grade['score'] <= 100:
        return None
    dims = {name: grade.get(name) for name in ('main_idea', 'details', 'accuracy')}
    if any(type(v) is not int or not 0 <= v <= 3 for v in dims.values()):
        return None
    return dict(
        **base,
        idx=idx,
        mode='semantic',
        score=grade['score'],
        dimensions=dims,
        skills=[],
        errors=[],
        impact=dims['accuracy'] != 3,
        units=0,
        points=grade.get('points') or [],
        stamp=saved['answered_at'].isoformat(),
    )


def _import(email: str, token, snapshots: dict, graded: list) -> None:
    by_video = defaultdict(list)
    for item in graded:
        by_video[item['channel_id'], item['video_id']].append(item)
    versions = transcript_versions.learner_hashes(email, set(snapshots).union(by_video))
    entries, pending, saved_rows = [], [], []

    def flush():
        if entries:
            for record, grade in zip(pending, _grade(entries), strict=True):
                saved_rows.append({**record, **grade})
            entries.clear()
            pending.clear()
        _save(email, token, saved_rows)
        saved_rows.clear()

    for batch in batched(sorted(versions), 32):
        for key in batch:
            resolved = _edition(key, versions[key])
            if not resolved:
                continue
            lines, base = resolved
            for scored in by_video[key]:
                item = _semantic(base, lines, scored)
                if item:
                    saved_rows.append(item)
            snapshot = snapshots.get(key)
            if not snapshot:
                continue
            inputs, stamp = snapshot
            # Do not shift out-of-range indices to a newer, shorter subtitle track.
            if any(i >= len(lines) for i in inputs):
                continue
            for i, text in inputs.items():
                line = lines[i]
                original = line.get('transcript') if isinstance(line, dict) else None
                if not isinstance(original, str) or not original.strip() or len(original) > 1500:
                    continue
                entries.append(
                    dict(
                        index=i,
                        transcript=original,
                        userInput=text,
                        start=line.get('start', 0),
                        end=line.get('end', 0),
                        language=base['lang'],
                    )
                )
                pending.append(dict(**base, mode='words', idx=i, stamp=stamp))
                if len(entries) + len(saved_rows) >= 512:
                    flush()
        flush()


def _spawn(fn):
    threading.Thread(target=fn, daemon=True, name='saved-listening-history').start()


def ensure(email: str) -> str:
    """A login badge and a visit to the page can race. Only the database claim owner imports."""
    state = _state(email)
    if state and state['state'] != 'outdated' and (state['state'] == 'done' or not state['stale']):
        return state['state']
    raw = users.redis_user_client.hget(users._user_key(email), 'dictation_progress')
    try:
        progress = json.loads(raw or '{}')
    except ValueError:
        return 'failed'
    snapshots = {}
    if not isinstance(progress, dict):
        return 'failed'
    for key, entry in progress.items():
        if not isinstance(entry, dict) or key.count(':') != 1:
            continue
        typed = _inputs(entry.get('userInput'))
        if typed:
            snapshots[tuple(key.split(':'))] = typed, _saved_time(entry.get('currentTime'))
    graded = _saved_semantic(email)
    token = uuid4()
    empty = not snapshots and not graded
    if not empty and not _slots.acquire(blocking=False):
        return 'pending'
    try:
        won = _claim(email, token, empty)
    except Exception:
        if not empty:
            _slots.release()
        raise
    if not won or empty:
        if not empty:
            _slots.release()
        return 'done' if won else (_state(email) or {}).get('state', 'pending')

    def work():
        from insights import listening_reports

        try:
            _import(email, token, snapshots, graded)
            if _finish(email, token, True):
                listening_reports.after_import(email)
        except Exception as exc:
            log.warning("History import interrupted (%s)", type(exc).__name__)
            _finish(email, token, False)
        finally:
            _slots.release()

    try:
        _spawn(work)
    except RuntimeError:
        _slots.release()
        _finish(email, token, False)
        return 'failed'
    return (_state(email) or {}).get('state', 'pending')
