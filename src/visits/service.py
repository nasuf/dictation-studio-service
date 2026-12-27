"""Visits, and how far new accounts get: signed up, opened a video, wrote a sentence, wrote ten, came back."""
import json
from datetime import datetime, timedelta, timezone

from visits import repository, sources

WEEKS = 12
TEN = 10
STEPS = ('signups', 'opened', 'first', 'ten', 'returned')
# Accounts from before the source was kept
NOT_RECORDED = ''


def record(data):
    repository.add_visit(sources.clean(data.get('source')), data.get('known') is True)


def _json(raw):
    try:
        value = json.loads(raw or '{}')
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _created(raw):
    try:
        return datetime.fromtimestamp(int(raw) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _monday(moment):
    return (moment - timedelta(days=moment.weekday())).date()


def _steps(user, answered):
    """Which steps an account has reached. Progress also covers practice from before single answers were kept."""
    progress = [video for video in _json(user['dictation_progress']).values() if isinstance(video, dict)]
    written = max(answered, sum(1 for video in progress for text in (video.get('userInput') or {}).values() if text))
    days = [day for day, seconds in (_json(user['duration_data']).get('date') or {}).items() if seconds]
    return {'signups': True, 'opened': bool(progress or answered or _json(user['quota']).get('history')),
            'first': written >= 1, 'ten': written >= TEN, 'returned': len(days) >= 2}


def funnel(now=None):
    """Totals per week of sign-up and per source, newest and largest first. Admins don't count."""
    now = now or datetime.now(timezone.utc)
    start = _monday(now) - timedelta(weeks=WEEKS - 1)
    accounts = {}
    for email, user in repository.iter_accounts():
        created = _created(user['created_at'])
        if created and created.date() >= start and (user['role'] or '').strip('"').lower() != 'admin':
            accounts[email] = (_monday(created).isoformat(), user)
    answered = repository.sentences_by_account(accounts) if accounts else {}

    empty = {'visits': 0, 'newVisits': 0, **dict.fromkeys(STEPS, 0)}
    weeks = {(start + timedelta(weeks=i)).isoformat(): dict(empty) for i in range(WEEKS)}
    by_source = {}
    for row in repository.visits_since(start):
        for total in (weeks[row['week']], by_source.setdefault(row['source'], dict(empty))):
            total['visits'] += row['visits']
            total['newVisits'] += row['new']
    for email, (week, user) in accounts.items():
        reached = _steps(user, answered.get(email, 0))
        source = user['signup_source'] or NOT_RECORDED
        for total in (weeks[week], by_source.setdefault(source, dict(empty))):
            for step in STEPS:
                total[step] += reached[step]
    return {
        'since': repository.first_visit_day(),
        'weeks': [{'week': week, **total} for week, total in sorted(weeks.items(), reverse=True)],
        'sources': [{'source': source, **total} for source, total in
                    sorted(by_source.items(), key=lambda item: (-item[1]['visits'], -item[1]['signups'], item[0]))],
    }
