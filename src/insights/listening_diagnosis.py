"""What the measured answers support: rates with their uncertainty, and how the differences look.

Nothing here calls a model. A rate counts words, but its uncertainty counts sentences: words of one sentence
are heard, or lost, together. A single long video cannot decide a rate on its own.
"""
from collections import defaultdict
from math import sqrt
from statistics import median

CAUSES = ('gap', 'boundary', 'weak', 'ending', 'sound', 'word', 'spelling')
# Complete answers before a report names anything (early, marked as such) and before it does so without reservation.
# On the 485 saved answers of all accounts in December 2026 they put the match rate within 9 and 5 points. No account
# had 150 answers yet, so how well named skills hold up on real learners is still to be checked.
EARLY, FULL = 50, 150
# Sentences with words of a skill: to show its rate, to name it early, to name it, and to compare two periods
MIN_SHOWN, MIN_EARLY, MIN_FULL, MIN_COMPARED = 10, 15, 30, 40
MIN_VIDEOS = 3
MIN_REVIEWS = 5
# A dozen skills are looked at together, so each has to stand out clearly. In simulated learners with no weak
# skill, 2.7 still names one in 5-8% of the reports; 2.0 did in a quarter of them.
_STANDS_OUT = 2.7
_LONG_WORDS, _LONG_CHARACTERS = 9, 16
_CHARACTER_LANGUAGES = ('zh', 'ja')


def video(row: dict) -> tuple:
    return row['channel_id'], row['video_id']


def line(row: dict) -> tuple:
    return *video(row), row['transcript_hash'], row['sentence_index']


def details(row: dict) -> dict:
    return row.get('details') or {}


def complete(row: dict) -> bool:
    """Older answers without details are taken as finished: nothing says otherwise."""
    return details(row).get('done', True)


def stage(rows: list[dict]) -> str:
    finished = [r for r in rows if complete(r)]
    if len(finished) < EARLY or len({video(r) for r in finished}) < MIN_VIDEOS:
        return 'collecting'
    return 'early' if len(finished) < FULL else 'full'


def weights(rows: list[dict]) -> dict:
    """Per video. Beyond twice the usual number of sentences (at least ten), more of them add no more weight."""
    counts = defaultdict(int)
    for row in rows:
        counts[video(row)] += 1
    if not counts:
        return {}
    limit = max(10, 2 * median(counts.values()))
    return {key: min(1, limit / n) for key, n in counts.items()}


def interval(rate: float, n: float, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval: stays inside 0..1 and is honest about small samples."""
    if n <= 0:
        return 0, 1
    spread = 1 + z * z / n
    centre = (rate + z * z / (2 * n)) / spread
    half = z * sqrt(rate * (1 - rate) / n + z * z / (4 * n * n)) / spread
    return max(0, centre - half), min(1, centre + half)


def share(samples: list[tuple[dict, float, float]], weight: dict) -> tuple[float, float] | None:
    """(rate, effective sample size) of matched over attempted, one sample per sentence."""
    used = [(weight.get(video(r), 1), ok, n) for r, ok, n in samples if n]
    total = sum(w * n for w, _, n in used)
    if not total:
        return None
    rate = sum(w * ok for w, ok, _ in used) / total
    variance = sum((w * (ok - rate * n)) ** 2 for w, ok, n in used) / total ** 2
    # Between the number of sentences and of words. With no spread at all, only the sentences are independent.
    words = sum(n for *_, n in used)
    size = rate * (1 - rate) / variance if variance else 0
    return rate, min(max(size, len(used)), words)


def skill_samples(rows: list[dict], key: str) -> list[tuple[dict, int, int]]:
    result = []
    for row in rows:
        counted = (details(row).get('skills') or {}).get(key)
        if counted and complete(row):
            result.append((row, *counted))
    return result


def word_skill(rows: list[dict], key: str, weight: dict, minimum: int = MIN_SHOWN) -> dict:
    samples = skill_samples(rows, key)
    measured = share(samples, weight)
    videos = len({video(r) for r, *_ in samples})
    result = dict(total=sum(n for *_, n in samples), errors=sum(n - ok for _, ok, n in samples),
                  sentences=len(samples), videos=videos, score=None, low=None, high=None)
    if measured and len(samples) >= minimum and videos >= (2 if minimum <= MIN_SHOWN else MIN_VIDEOS):
        low, high = interval(*measured)
        result.update(score=round(100 * measured[0]), low=round(100 * low), high=round(100 * high))
    return result


def standing_out(rows: list[dict], key: str, weight: dict, minimum: int) -> float:
    """How far a skill's error rate surely exceeds the learner's usual rate. Zero or less: no weakness shown."""
    samples = skill_samples(rows, key)
    if len(samples) < minimum or len({video(r) for r, *_ in samples}) < MIN_VIDEOS:
        return 0
    measured = share(samples, weight)
    usual = share([(r, details(r)['ok'], details(r)['words'] - details(r)['gap'])
                   for r in rows if details(r) and complete(r)], weight)
    if not measured or not usual:
        return 0
    return usual[0] - interval(*measured, z=_STANDS_OUT)[1]


def margin(first: list[tuple], second: list[tuple]) -> int:
    """Half the 95% interval of the change between two periods, in points."""
    variance = 0
    for samples in (first, second):
        measured = share(samples, {})
        if measured:
            rate, size = measured
            # Never exactly certain, even when every answer matched
            rate = min(max(rate, 0.5 / size), 1 - 0.5 / size)
            variance += rate * (1 - rate) / size
    return round(196 * sqrt(variance))


def _causes(rows: list[dict], examples) -> list[dict]:
    grouped = defaultdict(list)
    for row in rows:
        for cause in details(row).get('causes') or []:
            if cause in CAUSES:
                grouped[cause].append(row)
    result = [dict(key=key, sentences=len(found), videos=len({video(r) for r in found}),
                   share=round(100 * len(found) / len(rows)), evidence=examples(found))
              for key, found in grouped.items()]
    return sorted(result, key=lambda c: (-c['sentences'], CAUSES.index(c['key'])))


def _length(rows: list[dict], language: str | None) -> dict | None:
    limit = _LONG_CHARACTERS if language in _CHARACTER_LANGUAGES else _LONG_WORDS
    groups = {'short': [], 'long': []}
    for row in rows:
        groups['long' if details(row)['words'] >= limit else 'short'].append(row)
    if min(map(len, groups.values())) < MIN_SHOWN:
        return None
    return dict(limit=limit, **{name: dict(total=len(found), gaps=sum(bool(details(r)['gap']) for r in found))
                                for name, found in groups.items()})


def _listens(rows: list[dict]) -> dict | None:
    counted = [r for r in rows if details(r).get('plays')]
    if len(counted) < MIN_SHOWN:
        return None
    plays = [details(r)['plays'] for r in counted]
    return dict(count=len(counted), average=round(sum(plays) / len(plays), 1),
                once=sum(n == 1 and r['score'] >= 90 for n, r in zip(plays, counted, strict=True)),
                slowed=sum((details(r).get('rate') or 1) < 1 for r in counted))


def _second(first: list[dict], seconds: dict) -> dict | None:
    """Differences that a second listen resolves were missed in passing. Those that stay need sound or word work."""
    pairs = [(r, seconds[line(r)]) for r in first if line(r) in seconds]
    if not pairs:
        return None
    kept = defaultdict(int)
    for _, again in pairs:
        for cause in details(again).get('causes') or []:
            kept[cause] += 1
    return dict(count=len(pairs), solved=sum(b['score'] == 100 for _, b in pairs),
                improved=sum(a['score'] < b['score'] < 100 for a, b in pairs),
                persistent=[dict(key=k, sentences=n) for k, n in sorted(
                    kept.items(), key=lambda item: (-item[1], CAUSES.index(item[0])))[:3]])


def diagnose(rows: list[dict], first: list[dict], seconds: dict, language: str | None, examples) -> dict | None:
    measured = [r for r in rows if details(r)]
    if not measured:
        return None
    differing = [r for r in measured if details(r).get('causes')]
    return dict(count=len(measured), differing=len(differing), causes=_causes(differing, examples),
                length=_length(measured, language), listens=_listens([r for r in first if details(r)]),
                second=_second(first, seconds))


def plan_causes(diagnosis: dict | None) -> list[str]:
    """Types of difference common enough to practise. Spelling needs no listening drill."""
    if not diagnosis or diagnosis['differing'] < MIN_SHOWN:
        return []
    return [c['key'] for c in diagnosis['causes']
            if c['key'] != 'spelling' and c['sentences'] >= 3 and c['videos'] >= 2][:2]
