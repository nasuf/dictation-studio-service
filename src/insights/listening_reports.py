"""Cross-video listening reviews. Milestones follow source language, prose follows account settings."""
import json
import logging
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from itertools import islice, zip_longest

from content import repository as videos
from content.errors import ContentError
from insights import coach, listening_analysis as analysis, listening_level, listening_repository as repo, moderation
from insights import listening_history, semantic_skills, semantic_review
from payments import entitlements, plans
from users import explanation_language, repository as users

log = logging.getLogger(__name__)

INTERVAL = 5
# A free account opens as many videos as a report needs. If they are in several languages none could ever reach it, so
# with all of them open, the ones of one language are enough, from this many
FEWEST_VIDEOS = 3
MIN_SENTENCES = 50
MIN_PER_VIDEO = 5
# A report waits until the learner leaves the video, finishes it or pauses this long: it should cover the
# whole session, not stop at the fifth sentence of the last video.
IDLE_MINUTES = 10
LANGUAGES = ('en', 'ja', 'zh', 'ko', 'de', 'es', 'fr')
_slots = threading.BoundedSemaphore(2)


def _spawn(fn):
    threading.Thread(target=fn, daemon=True, name='listening-review').start()


def _written_report(job: dict, measured: dict) -> dict:
    """The report with the model's comment, or only the measured feedback when the safety check refuses it."""
    language = job['explanation_language']
    content = analysis.summarize(measured, language, use_ai=job['use_ai'])
    if not content['ai']:
        return content
    notes = [f.get('note') for view in content['views'].values() for f in view['focus']]
    try:
        cleared = all(moderation.screen_output(job['email'], 'listening_report',
                                               [[content['summary'], content['tips'], notes]], str(job['id'])))
    except ContentError as exc:
        log.warning("Listening report %s wasn't checked: %s", job['id'], exc.message)
        cleared = False
    return content if cleared else analysis.summarize(measured, language, use_ai=False)


def _generate(job: dict) -> None:
    """Network I/O happens outside SQL connections. Only the owner can commit."""
    content = None
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and repo.waiting_for_pairs(job):
            time.sleep(2)
        rows = repo.measurements(job)
        measured = analysis.aggregate(rows, len(job['sources']), cutoff=job['cutoff'])
        if measured['sampleCount'] < MIN_SENTENCES or measured['videos'] < job['milestone']:
            raise ValueError('Incomplete snapshot')
        if not repo.owns(job):
            return
        analysis.compare_focus(measured, repo.content_before(job))
        content = _written_report(job, measured)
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


def _first_needs(email: str, full: bool, history: list) -> dict[str, int]:
    """{language: videos its first report needs} where that is fewer than INTERVAL."""
    opened = None if full or _trial_taken(history) else plans.opened_videos(email)
    if opened is None or len(opened) < plans.FREE_DICTATION_LIMIT:
        return {}
    channels = Counter(key.split(':', 1)[0] for key in opened)
    languages: Counter = Counter()
    for channel, count in channels.items():
        languages[(videos.get_channel(channel) or {}).get('language') or 'en'] += count
    return {language: count for language, count in languages.items() if FEWEST_VIDEOS <= count < INTERVAL}


def _schedule(email: str, grouped: dict, history: list, *, only: str | None = None,
              full: bool | None = None, retry: bool = False) -> bool:
    """One new milestone per qualified language. Never buy a backlog on enrollment or upgrade."""
    triggered = False
    if full is None:
        full = entitlements.has_ai(email)
    needs = _first_needs(email, full, history)
    # A single trial across languages goes to the strongest eligible cohort, not alphabetical order.
    for language, records in sorted(grouped.items(), key=lambda pair: (
            -len(_qualified(pair[1])), -sum(r['sentences'] for r in _qualified(pair[1])), pair[0])):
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
        elif (milestone < (previous['milestone'] + INTERVAL if previous else needs.get(language, INTERVAL))
              or sum(s['complete'] for s in qualified) < MIN_SENTENCES):
            continue
        if not full and _trial_taken(history) and not (old and old['trial']):
            continue
        snapshot = _snapshot(qualified)
        if _queue(email, language, milestone, snapshot, not full, retry):
            triggered = True
            if not full:
                break
    return triggered


def after_import(email: str) -> None:
    """Do not issue five-video reports while the rest of the archive is still being checked."""
    sources, history = repo.overview(email)
    _schedule(email, _by_language(sources), history)


def on_measurement(email: str, language: str, *, finished: bool = False) -> bool:
    """The measurement was committed first. A generation failure never prevents normal practice."""
    if IDLE_MINUTES and not finished:
        # Practice goes on. The badge check picks the report up once the learner has left.
        return False
    try:
        importing = listening_history.ensure(email)
        if importing != 'done':
            return importing == 'pending'
        sources, history = repo.overview(email)
        return _schedule(email, _by_language(sources), history, only=language)
    except Exception as exc:
        log.warning("Could not schedule report: %s", type(exc).__name__)
        return False


def badge(email: str, args=None) -> dict:
    left = bool(args) and args.get('left') == '1'
    importing = listening_history.ensure(email)
    used_up = len(plans.opened_videos(email) or ()) >= plans.FREE_DICTATION_LIMIT
    flags = repo.badge(email, IDLE_MINUTES, FEWEST_VIDEOS if used_up else INTERVAL)
    if importing != 'done':
        return {'unread': flags['unread'], 'pending': importing == 'pending' or flags['pending']}
    if flags['stale'] or (flags['due'] and (left or flags['idle'])):
        # Recover interruptions and pre-deploy measured attempts without replaying the archive.
        sources, history = repo.overview(email)
        started = _schedule(email, _by_language(sources), history)
        flags['pending'] = started or flags['pending']
    return {'unread': flags['unread'], 'pending': flags['pending']}


def _meta(row: dict) -> dict:
    return {**{k: row[k] for k in ('id', 'language', 'milestone', 'explanationLanguage', 'trial', 'unread')},
            'createdAt': row['created_at'].isoformat(),
            **{k:row[k] for k in ('mode','sampleCount','wordScore','semanticScore') if row.get(k) is not None}}


def _durations(email: str) -> dict:
    try:
        return json.loads(users.get_user_data(email).get('duration_data') or '{}').get('channels') or {}
    except (AttributeError, ValueError, TypeError):
        return {}


def _snapshot(records: list[dict]) -> list[dict]:
    return [dict(channel_id=s['channel_id'], video_id=s['video_id'], transcript_hash=s['transcript_hash'],
                 video_rank=i) for i, s in enumerate(records, 1)]


def _next(last: dict | None, first: int = INTERVAL) -> int:
    """How many qualifying videos the next report needs."""
    return last['milestone'] + (INTERVAL if last['visible'] else 0) if last else first


def progress(email: str, channel: str | None = None, video: str | None = None) -> dict:
    """How far the language of this video, or else the one practised last, is from its next report. It only reads:
    a learner who is still practising must not set off a report by looking at the counter."""
    language = (videos.get_channel(channel) or {}).get('language') if channel else repo.last_language(email)
    if channel and language not in LANGUAGES:
        raise ContentError('No reports for this video', 404)
    sources, history = repo.overview(email)
    if not channel:
        known = _by_language(sources)
        # Nothing practised yet: the count of a first report, whatever the language will be
        language = language if language in known else max(
            known, key=lambda name: (len(_qualified(known[name])), name), default=LANGUAGES[0])
    records = _by_language(sources).get(language, [])
    qualified, last = _qualified(records), _last(history, language)
    full = entitlements.has_ai(email)
    first = _first_needs(email, full, history).get(language, INTERVAL)
    return dict(language=language, videos=len(qualified), next=_next(last, first), first=last is None,
                complete=sum(r['complete'] for r in qualified), minSentences=MIN_SENTENCES, minPerVideo=MIN_PER_VIDEO,
                here=next((r['sentences'] for r in records if r['video_id'] == video), 0),
                locked=not full and _trial_taken(history))


def _level(email: str, language: str, qualified: list[dict]) -> dict | None:
    """Where the learner stands today, over every qualifying video. It moves with each new one, without a report."""
    if (len(qualified) < analysis.measures.MIN_VIDEOS
            or sum(r['complete'] for r in qualified) < listening_level.MIN_SENTENCES):
        return None
    rows = repo.measurements(dict(email=email, language=language, sources=_snapshot(qualified),
                                  cutoff=datetime.now(timezone.utc)))
    return listening_level.estimate(analysis.independent(rows)['words'])


def _progress(email: str, language: str, records: list, durations: dict, history: list, ready: bool, first: int = INTERVAL) -> dict:
    eligible = _qualified(records)
    units = sum(r['units'] for r in records)
    times = [(durations.get(s['channel_id'], {}).get('videos') or {}).get(s['video_id']) for s in records]
    seconds = [v for v in times if isinstance(v, (float, int)) and not isinstance(v, bool) and v >= 0]
    last = _last(history, language)
    target = _next(last, first)
    retold = [r for r in eligible if r['semantic'] >= MIN_PER_VIDEO]
    semantic_count = sum(r['semantic'] for r in retold)
    preview = None
    if ready and not last and len(retold) >= 2 and semantic_count >= 20:
        samples = repo.measurements(dict(email=email, language=language, sources=_snapshot(retold),
                                         cutoff=datetime.now(timezone.utc)))
        preview = analysis.preliminary([r for r in samples if r['mode'] == 'semantic'],
                                       explanation_language.for_email(email) or 'en')
    return dict(language=language, level=_level(email, language, eligible), videos=len(eligible), sentences=sum(r['sentences'] for r in eligible),
                complete=sum(r['complete'] for r in eligible),
                practiceVideos=len(records), practiceSentences=sum(r['sentences'] for r in records),
                next=target, preliminary=preview, semanticEligible=semantic_count, semanticVideos=len(retold),
                saved=sum(r['saved'] for r in records), words=sum(r['words'] for r in records),
                semantic=sum(r['semantic'] for r in records),
                accuracy=(sum(r['credit'] for r in records) * 2 + units) // (2 * units) if units else None,
                minutes=round(sum(seconds) / 60) if seconds else None)


def overview(email: str, retry_language: str | None = None) -> dict:
    importing = listening_history.ensure(email)
    full = entitlements.has_ai(email)
    sources, history = repo.overview(email)
    grouped = _by_language(sources)
    if retry_language is not None and retry_language not in grouped:
        raise ContentError('No report to retry', 400)
    started = importing == 'done' and _schedule(
        email, grouped, history, full=full, only=retry_language, retry=bool(retry_language))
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
    needs = _first_needs(email, full, history)
    return dict(historyPending=importing == 'pending', historyFailed=importing == 'failed',
                full=full, trialUsed=_trial_taken(history), history=[_meta(r) for r in history if r['visible']],
                languages=[_progress(email, lang, rows, durations, history, importing == 'done',
                                    needs.get(lang, INTERVAL)) for lang, rows in grouped.items()],
                pending=sorted(pending), failed=sorted(failed - pending),
                exhausted=exhausted, retryAfterSeconds=countdown,
                minSentences=MIN_SENTENCES, minPerVideo=MIN_PER_VIDEO, interval=INTERVAL,
                stages=dict(early=analysis.measures.EARLY, full=analysis.measures.FULL))


def get(email: str, report_id: int) -> dict:
    row = repo.ready(email, report_id)
    if not row:
        raise ContentError('Report not found', 404)
    return row


def detail(email: str, report_id: int, language: str | None = None) -> dict:
    row = get(email, report_id)
    content = row['content']
    requested = language if language in analysis.OUTPUT_LANGUAGES else row['explanationLanguage']
    if requested != row['explanationLanguage']:
        cached = repo.translation(email, report_id, requested)
        if cached is None:
            cached = analysis.translate_content(content, row['explanationLanguage'], requested)
            if cached:
                repo.save_translation(email, report_id, requested, cached)
        if cached:
            content = analysis.with_translation(content, cached)
    return {
        **_meta(row),
        'explanationLanguage': requested,
        'content': content,
        'completedDays': row['completedDays'],
        'completedDaysByView': row['completedDaysByView'],
    }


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


def _view(content: dict, requested) -> tuple[str, dict]:
    if not content.get('views'):
        if requested not in (None, 'words'):
            raise ContentError("View not available", 400)
        return 'words', content
    name = requested if requested is not None else content['mode']
    if not isinstance(name, str) or name not in content['views']:
        raise ContentError("View not available", 400)
    return name, content['views'][name]


def _selected(report: dict, params: dict) -> tuple:
    """Resolve a drill from the saved report. Do not trust caller-supplied eligibility or skill labels."""
    if not isinstance(params, dict):
        raise ContentError("Select one exercise", 400)
    content = report['content']
    view, body = _view(content, params.get('view'))
    requested = params.get('mode')
    options = set(params) - {'mode', 'view'}
    cause = params.get('cause')
    if options == {'cause'} and view != 'semantic' and requested in (None, 'words') and any(
            item['key'] == cause for item in (content.get('diagnosis') or {}).get('causes', [])):
        return view, 'words', None, None, None, {'cause': cause}
    if len(options) != 1 or requested not in (None, 'words', 'semantic'):
        raise ContentError("Select one exercise", 400)
    if 'day' in params:
        day = params['day']
        if type(day) is int and 1 <= day <= len(body['plan']):
            step = body['plan'][day - 1]
            return view, step.get('mode', 'words'), step.get('skill'), None, None, step
    if 'skill' in params:
        for item in body['focus']:
            mode = item.get('mode', 'words')
            if item['key'] == params['skill'] and requested in (None, mode):
                return view, mode, item['key'], None, None, None
    if (
        'word' in params
        and view != 'semantic'
        and any(item['word'] == params['word'] for item in content['words'])
    ):
        return view, 'words', None, params['word'], None, None
    if isinstance(params.get('evidence'), dict):
        evidence = params['evidence']
        examples = list(body['focus'])
        if view != 'semantic':
            examples += content['words'] + (content.get('diagnosis') or {}).get('causes', [])
        if view == 'combined' and content.get('joint'):
            examples.append(content['joint'])
        for group in examples:
            for e in group['evidence'] + group.get('pairs', []):
                mode = e.get('mode', 'words')
                if (
                    type(evidence.get('index')) is int
                    and _evidence_key(e) == _evidence_key(evidence)
                    and evidence.get('mode') in (None, mode)
                    and requested in (None, mode)
                ):
                    return view, mode, None, None, _evidence_key(e), None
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


def _suits(row: dict, skill: str | None, cause: str | None, language: str) -> bool:
    """Whether an unseen line gives practice in it. Most types of difference can come up in any line."""
    if skill:
        return coach.matches(row, skill, language)
    text = str(row.get('transcript') or '')
    if cause == 'gap':
        return len(text) >= 20 if language in ('zh', 'ja') else len(text.split()) >= 12
    related = {'weak': 'functionWords', 'ending': 'wordEndings'}.get(cause or '')
    return not related or language in ('zh', 'ja', 'ko') or coach.matches(row, related, language)


def _relevant(row: dict, step: dict) -> bool:
    details = row.get('details') or {}
    if step.get('cause'):
        return step['cause'] in (details.get('causes') or [])
    if step.get('skill'):
        matched, tried = (details.get('skills') or {}).get(step['skill'], (0, 0))
        return matched < tried if details else step['skill'] in row['errors']
    return row['score'] < 100


def _in_order(rows: list[dict], step: dict, latest: dict) -> list[dict]:
    """Relevant differences first, taking turns between the videos, the least matched of each first."""
    def rank(row):
        return (not _relevant(row, step), latest[_line_key(row)]['score'] == 100,
                bool(step.get('skill')) and not analysis.measures.complete(row))

    turns = defaultdict(int)
    placed = []
    for row in sorted(rows, key=lambda r: (rank(r), r['score'], r['video_rank'], r['sentence_index'])):
        turn = rank(row), row['video_id']
        placed.append(((rank(row), turns[turn], row['score'], row['video_rank'], row['sentence_index']), row))
        turns[turn] += 1
    return [row for _, row in sorted(placed, key=lambda item: item[0])]


def _earlier_days(rows: list[dict], plan: list[dict], step: dict, latest: dict) -> dict:
    """How often the days before this one use each sentence. It only reads the frozen report, so a day
    gets the same sentences however often, and in whatever order, the days are opened."""
    used = defaultdict(int)
    for other in plan:
        if other['day'] < step['day'] and other['kind'] in ('review', 'mixed') and other.get('mode', 'words') == 'words':
            order = sorted(_in_order(rows, other, latest), key=lambda r: used[_line_key(r)])
            for row in order[:other['minutes']]:
                used[_line_key(row)] += 1
    return used


def _unseen(editions: dict, step: dict, taken: set, language: str) -> list[tuple]:
    """New lines for one day, taking turns between the videos."""
    found = []
    for key, source in editions.items():
        fitting = ((*key, i) for i, row in enumerate(source[1] if source else []) if (*key, i) not in taken
                   and _suits(row, step.get('skill'), step.get('cause'), language))
        found.append(list(islice(fitting, 1 if step['kind'] == 'test' else step['minutes'])))
    return [key for turn in zip_longest(*found) for key in turn if key][:step['minutes']]


def _targets(
    email: str, report: dict, skill: str | None, word: str | None, evidence: tuple | None, step: dict | None,
    plan: list[dict] = []
) -> list[dict]:
    """Pick review examples from the frozen cohort. For transfer, prefer unattempted lines
    in these same videos. The free preview cannot unlock another video or another edition.
    """
    step = {'skill': skill, 'kind': 'review', 'minutes': 5, **(step or {})}
    limit, kind, cause = step['minutes'], step['kind'], step.get('cause')
    selected, seen, editions = [], set(), {}

    def add(key, fresh=False):
        if key[:3] not in editions:
            editions[key[:3]] = _source(email, key[:3])
        source = editions[key[:3]]
        if not source or not 0 <= key[3] < len(source[1]):
            return
        video, rows = source
        item = coach._card(key[0], key[1], video, key[3], rows[key[3]], skill, fresh, report['language'])
        if item and item['transcript'] not in seen:
            selected.append(item)
            seen.add(item['transcript'])

    if evidence:
        add(evidence)
        return selected

    rows = repo.measurements({**report, 'email': email})
    originals = [r for r in rows if r['mode'] == 'words' and r['source'] in ('first', 'saved')]
    latest = {_line_key(r): r for r in rows if r['mode'] == 'words'}
    if kind in ('transfer', 'test'):
        # Check recent practice too, even when the report is several weeks old.
        taken = repo.visited(email, report['sources'])
        for s in reversed(report['sources'][-20:]):
            key = s['channel_id'], s['video_id'], s['transcript_hash']
            editions[key] = _source(email, key)
        for other in plan if 'day' in step else []:
            if other['day'] < step['day'] and other['kind'] in ('transfer', 'test') and other.get('mode', 'words') == 'words':
                taken |= set(_unseen(editions, other, taken, report['language']))
        for key in _unseen(editions, step, taken, report['language']):
            add(key, True)
        if len(selected) >= limit:
            return selected
    if word:
        originals = [
            r for r in originals if any(w['word'].casefold() == word.casefold() for w in (r['wrong_words'] or []))
        ]
    used = _earlier_days(originals, plan, step, latest) if 'day' in step else {}
    if not word and (skill or cause) and 'day' not in step:
        originals = [r for r in originals if _relevant(r, step) or (skill and skill in r['skills'])]
    # Sentences of an earlier day come back only when no others are left
    ordered = sorted(_in_order(originals, step, latest), key=lambda r: used.get(_line_key(r), 0))
    for row in ordered:
        add(_line_key(row))
        if len(selected) >= limit:
            break
    return selected


def _semantic_clips(email: str, report: dict, skill, example, step) -> list[dict]:
    """Only previously scored, accessible retellings are eligible. Never open a new video here."""
    rows = repo.measurements({**report, 'email': email})
    terms = [r for r in rows if r['mode'] == 'semantic' and r['source'] in ('first', 'saved')]
    left = semantic_review.remaining(email, report['sources'])
    day = step['day'] if step else 0

    def relevant(row):
        if not skill:
            return True
        if skill in ('main_idea', 'details', 'accuracy'):
            return (row.get('dimensions') or {}).get(skill, 3) < 3
        return any(
            isinstance(point, dict)
            and point.get('status') != 'covered'
            and semantic_skills.point_category(point, i) == skill
            for i, point in enumerate(row.get('points') or [])
        )

    def available(row):
        return left.get(_line_key(row), semantic_review.LIMITS['perSentence'])

    if example:
        terms = [r for r in terms if _line_key(r) == example]
    # Prefer the least practised clips, rotate days, and spread the task across videos.
    terms.sort(
        key=lambda r: (
            not available(r),
            not relevant(r),
            -available(r),
            r['score'] == 100,
            (r['sentence_index'] + day * 3) % 13,
            (r['video_rank'] + day) % len(report['sources']),
        )
    )
    result, seen, editions = [], set(), {}
    limit = 1 if example else 2 if report['trial'] else min(5, max(2, len(terms) // 7))
    for row in terms:
        key = _line_key(row)
        if not example and not available(row):
            continue
        if key[:3] not in editions:
            editions[key[:3]] = _source(email, key[:3])
        source = editions[key[:3]]
        if not source or key[3] >= len(source[1]):
            continue
        video, lines = source
        clip = coach._card(key[0], key[1], video, key[3], lines[key[3]], skill, False, report['language'])
        if not clip or clip['transcript'] in seen:
            continue
        seen.add(clip['transcript'])
        result.append(
            {
                **clip,
                'mode': 'semantic',
                'previousScore': row['score'],
                'attemptsLeft': available(row),
                'reportId': report['id'],
            }
        )
        if len(result) >= limit:
            break
    return result


def clips(email: str, report_id: int, params: dict) -> dict:
    report = get(email, report_id)
    view, mode, skill, word, evidence, step = _selected(report, params)
    if mode == 'semantic':
        items = _semantic_clips(email, report, skill, evidence, step)
    else:
        items = _targets(email, report, skill, word, evidence, step, _view(report['content'], view)[1]['plan'])
        for item in items:
            item['mode'] = 'words'
    if step and 'day' in step and items:
        targets = [
            dict(
                channel_id=i['channelId'],
                video_id=i['videoId'],
                transcript_hash=i['transcriptVersion'],
                idx=i['index'],
                mode=mode,
            )
            for i in items
        ]
        repo.start_day(email, report_id, step['day'], targets, view)
    return {'items': items}


def complete(email: str, report_id: int, params: dict) -> dict:
    day = params.get('day') if isinstance(params, dict) else None
    if type(day) is not int or not 1 <= day <= 7:
        raise ContentError('Invalid plan day', 400)
    report = get(email, report_id)
    view, _ = _view(report['content'], params.get('view'))
    if not repo.complete_day(email, report_id, day, view):
        raise ContentError('Please submit each assigned answer first', 409)
    return {'completedDays': sorted(set(report['completedDaysByView'].get(view, [])) | {day})}


def recommendations(email: str, report_id: int, requested=None) -> dict:
    from insights.listening_recommendations import recommend

    report = get(email, report_id)
    view, _ = _view(report['content'], requested)
    return recommend(email, report, view)
