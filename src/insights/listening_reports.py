"""Cross-video listening reviews. Milestones follow source language, prose follows account settings."""
import json
import logging
import threading
import time
from collections import defaultdict

from content.errors import ContentError
from insights import coach, listening_analysis as analysis, listening_repository as repo
from payments import entitlements
from users import explanation_language, repository as users

log = logging.getLogger(__name__)

INTERVAL = 5
MIN_SENTENCES = 50
MIN_PER_VIDEO = 5
LANGUAGES = ('en', 'ja', 'zh', 'ko')
_slots = threading.BoundedSemaphore(2)


def _spawn(fn):
    threading.Thread(target=fn, daemon=True, name='listening-review').start()


def _generate(job: dict) -> None:
    """Network I/O happens outside SQL connections. Only the owner can commit."""
    content = None
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and repo.waiting_for_pairs(job):
            time.sleep(2)
        rows = repo.measurements(job)
        measured = analysis.aggregate(rows, len(job['sources']), cutoff=job['cutoff'])
        if measured['sentences'] < MIN_SENTENCES or measured['videos'] < job['milestone']:
            raise ValueError('Incomplete snapshot')
        if not repo.owns(job):
            return
        content = analysis.summarize(measured, job['explanation_language'], use_ai=job['use_ai'])
    except Exception as exc:
        log.warning("Failed listening report %s (%s)", job['id'], type(exc).__name__)
    finally:
        repo.finish(job, content)


def _queue(email: str, language: str, milestone: int, sources: list[dict], trial: bool, retry: bool) -> bool:
    if not _slots.acquire(timeout=0.5):
        return False
    handed_off = False
    try:
        job = repo.reserve(email, language, milestone, trial, explanation_language.for_email(email) or 'en', sources, retry)
        if not job:
            return False

        def work():
            try:
                _generate(job)
            finally:
                _slots.release()

        _spawn(work)
        handed_off = True
        return True
    finally:
        if not handed_off:
            _slots.release()


def _by_language(sources: list) -> dict:
    grouped = defaultdict(list)
    for source in sources:
        if source['language'] in LANGUAGES:
            grouped[source['language']].append(source)
    return grouped


def _qualified(sources: list) -> list[dict]:
    return sorted((s for s in sources if s['qualified_at'] is not None),
                  key=lambda s: (s['qualified_at'], s['channel_id'], s['video_id']))


def _trial_taken(history: list) -> bool:
    return any(r['trial'] and (r['state'] != 'failed' or r['visible']) for r in history)


def _last(rows: list, language: str) -> dict | None:
    return max((r for r in rows if r['language'] == language), key=lambda r: r['milestone'], default=None)


def _schedule(email: str, grouped: dict, history: list, *, only: str | None = None,
              full: bool | None = None, retry: bool = False) -> bool:
    """One new milestone per qualified language. Never buy a backlog on enrollment or upgrade."""
    triggered = False
    for language, records in grouped.items():
        if only and language != only:
            continue
        qualified = _qualified(records)
        previous = _last(history, language)
        milestone = len(qualified)
        old = previous if previous and previous['state'] == 'pending' and previous['stale'] else None
        if retry:
            if not previous or previous['state'] != 'failed':
                raise ContentError('No failed report', 409)
            if previous['cooldown'] or previous['attempts'] >= repo.MAX_ATTEMPTS:
                raise ContentError('Please wait before retrying', 429)
            old = previous
        if old:
            milestone = old['milestone']
        elif (milestone < (previous['milestone'] if previous else 0) + INTERVAL
              or sum(s['sentences'] for s in qualified) < MIN_SENTENCES):
            continue
        if full is None:
            full = entitlements.has_ai(email)
        if not full and _trial_taken(history) and not (old and old['trial']):
            continue
        snapshot = [dict(channel_id=s['channel_id'], video_id=s['video_id'], transcript_hash=s['transcript_hash'],
                         video_rank=i) for i, s in enumerate(qualified, 1)]
        if _queue(email, language, milestone, snapshot, not full, retry):
            triggered = True
            if not full:
                break
    return triggered


def on_measurement(email: str, language: str) -> bool:
    """The measurement was committed first. A generation failure never prevents normal practice."""
    try:
        sources, history = repo.overview(email)
        return _schedule(email, _by_language(sources), history, only=language)
    except Exception as exc:
        log.warning("Could not schedule report: %s", type(exc).__name__)
        return False


def badge(email: str) -> dict:
    flags = repo.badge(email)
    if flags['stale'] or flags['due']:
        # Recover interruptions and pre-deploy measured attempts without replaying the archive.
        sources, history = repo.overview(email)
        started = _schedule(email, _by_language(sources), history)
        flags['pending'] = started or flags['pending']
    return {'unread': flags['unread'], 'pending': flags['pending']}


def _meta(row: dict) -> dict:
    return {**{k: row[k] for k in ('id', 'language', 'milestone', 'explanationLanguage', 'trial', 'unread')},
            'createdAt': row['created_at'].isoformat()}


def _durations(email: str) -> dict:
    try:
        return json.loads(users.get_user_data(email).get('duration_data') or '{}').get('channels') or {}
    except (AttributeError, ValueError, TypeError):
        return {}


def _progress(language: str, records: list, durations: dict, history: list) -> dict:
    eligible = _qualified(records)
    units = sum(r['units'] for r in records)
    times = [(durations.get(s['channel_id'], {}).get('videos') or {}).get(s['video_id']) for s in records]
    seconds = [v for v in times if isinstance(v, (float, int)) and not isinstance(v, bool) and v >= 0]
    last = _last(history, language)
    target = last['milestone'] + (INTERVAL if last['visible'] else 0) if last else INTERVAL
    return dict(language=language, videos=len(eligible), sentences=sum(r['sentences'] for r in eligible),
                practiceVideos=len(records), practiceSentences=sum(r['sentences'] for r in records),
                next=target,
                accuracy=(sum(r['credit'] for r in records) * 2 + units) // (2 * units) if units else None,
                minutes=round(sum(seconds) / 60) if seconds else None)


def overview(email: str, retry_language: str | None = None) -> dict:
    full = entitlements.has_ai(email)
    sources, history = repo.overview(email)
    grouped = _by_language(sources)
    if retry_language is not None and retry_language not in grouped:
        raise ContentError('No report to retry', 400)
    started = _schedule(email, grouped, history, full=full, only=retry_language, retry=bool(retry_language))
    if started:
        sources, history = repo.overview(email)
    elif retry_language:
        raise ContentError('Report unavailable', 409)
    durations = _durations(email)
    pending = {r['language'] for r in history if r['state'] == 'pending' and not r['stale']}
    latest = [_last(history, lang) for lang in grouped]
    issues = [r for r in latest if r and r['state'] == 'failed']
    failed = {r['language'] for r in issues}
    exhausted = [r['language'] for r in issues if r['attempts'] >= repo.MAX_ATTEMPTS]
    countdown = {r['language']: r['cooldown'] for r in issues}
    return dict(full=full, trialUsed=_trial_taken(history), history=[_meta(r) for r in history if r['visible']],
                languages=[_progress(lang, rows, durations, history) for lang, rows in grouped.items()],
                pending=sorted(pending), failed=sorted(failed - pending),
                exhausted=exhausted, retryAfterSeconds=countdown,
                minSentences=MIN_SENTENCES, minPerVideo=MIN_PER_VIDEO, interval=INTERVAL)


def get(email: str, report_id: int) -> dict:
    row = repo.ready(email, report_id)
    if not row:
        raise ContentError('Report not found', 404)
    return row


def detail(email: str, report_id: int) -> dict:
    row = get(email, report_id)
    return {**_meta(row), 'content': row['content'], 'completedDays': row['completedDays']}


def trend(email: str, args) -> dict:
    if not entitlements.has_ai(email):
        raise ContentError("Full AI access required", 403)
    lang, level = coach.filters(args)
    period = args.get('days', '30')
    if not lang or period not in ('7', '30', '90'):
        raise ContentError("Invalid trend filters", 400)
    days = int(period)
    return {'points': analysis.trend(repo.recent(email, lang, days, level), days)}


def _line_key(row: dict) -> tuple:
    return row['channel_id'], row['video_id'], row['transcript_hash'], row['sentence_index']


def _evidence_key(row: dict) -> tuple:
    return row.get('channelId'), row.get('videoId'), row.get('transcriptVersion'), row.get('index')


def _selected(report: dict, params: dict) -> tuple:
    """Clients select an exercise on an owned report, never an arbitrary private video."""
    body = report['content']
    if not isinstance(params, dict) or len(params) != 1:
        raise ContentError("Select one exercise", 400)
    if 'day' in params:
        number = params['day']
        if type(number) is int and 1 <= number <= len(body['plan']):
            step = body['plan'][number - 1]
            return step['skill'], None, None, step
    elif 'skill' in params and any(item['key'] == params['skill'] for item in body['focus']):
        return params['skill'], None, None, None
    elif 'word' in params and any(item['word'] == params['word'] for item in body['words']):
        return None, params['word'], None, None
    elif isinstance(params.get('evidence'), dict):
        request = params['evidence']
        if type(request.get('index')) is int and any(
                _evidence_key(e) == _evidence_key(request)
                for item in body['focus'] + body['words'] for e in item['evidence']):
            return None, None, _evidence_key(request), None
    raise ContentError("Exercise not available on this report", 400)


def _source(email: str, key: tuple) -> tuple[dict, list] | None:
    from content.transcript_versions import for_learner
    channel, video, version = key
    try:
        _, raw = coach._public(channel, video)
        item = for_learner(email, channel, video, raw, expected=version, bind=False)
        return item, json.loads(item['transcript'])
    except (ContentError, KeyError, ValueError):
        return None


def _targets(email: str, report: dict, skill: str | None, word: str | None, evidence: tuple | None,
             step: dict | None) -> list[dict]:
    """Pick review examples from the frozen cohort. For transfer, prefer unattempted lines
    in these same videos. The free preview cannot unlock another video or another edition.
    """
    limit = step['minutes'] if step else 5
    kind = step['kind'] if step else 'review'
    day = step['day'] if step else 0
    selected, seen, editions = [], set(), {}

    def add(key, fresh=False):
        if key[:3] not in editions:
            editions[key[:3]] = _source(email, key[:3])
        source = editions[key[:3]]
        if not source or not 0 <= key[3] < len(source[1]):
            return
        video, rows = source
        item = coach._card(key[0], key[1], video, key[3], rows[key[3]], skill, fresh)
        if item and item['transcript'] not in seen:
            selected.append(item)
            seen.add(item['transcript'])

    if evidence:
        add(evidence)
        return selected

    rows = repo.measurements({**report, 'email': email})
    originals = [r for r in rows if r['mode'] == 'words' and r['first_try']]
    latest = {_line_key(r): r for r in rows if r['mode'] == 'words'}
    if kind in ('transfer', 'test'):
        # Check recent practice too, even when the report is several weeks old.
        visited = repo.visited(email, report['sources'])
        for s in reversed(report['sources'][-20:]):
            key = s['channel_id'], s['video_id'], s['transcript_hash']
            source = _source(email, key)
            editions[key] = source
            if not source:
                continue
            for idx, row in enumerate(source[1]):
                if (*key, idx) in visited or (skill and not coach.matches(row, skill)):
                    continue
                add((*key, idx), True)
                if len(selected) >= limit:
                    return selected
                if kind == 'test':
                    break
    if word:
        originals = [r for r in originals if any(w['word'].casefold() == word.casefold()
                                                  for w in (r['wrong_words'] or []))]
    elif skill:
        originals = [r for r in originals if skill in r['skills']]
    # Spread practice across sources. Stable rotation lets the learner resume a day.
    originals.sort(key=lambda r: (bool(skill) and skill not in r['errors'],
                                  latest[_line_key(r)]['score'] == 100, not r['impact'], r['score'],
                                  (r['sentence_index'] + day * 3) % 23, r['video_rank']))
    for row in originals:
        add(_line_key(row))
        if len(selected) >= limit:
            break
    return selected


def clips(email: str, report_id: int, params: dict) -> dict:
    report = get(email, report_id)
    skill, word, evidence, step = _selected(report, params)
    items = _targets(email, report, skill, word, evidence, step)
    if step and items:
        targets = [dict(channel_id=i['channelId'], video_id=i['videoId'],
                        transcript_hash=i['transcriptVersion'], idx=i['index']) for i in items]
        repo.start_day(email, report_id, step['day'], targets)
    return {'items': items}


def complete(email: str, report_id: int, params: dict) -> dict:
    day = params.get('day') if isinstance(params, dict) else None
    if type(day) is not int or not 1 <= day <= 7:
        raise ContentError('Invalid plan day', 400)
    report = get(email, report_id)
    if not repo.complete_day(email, report_id, day):
        raise ContentError('Please submit each assigned answer first', 409)
    return {'completedDays': sorted(set(report['completedDays']) | {day})}
