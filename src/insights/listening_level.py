"""Where a learner's word-by-word dictation stands now, whatever the difficulty of the videos they picked.

One number per learner: the match rate to expect on a level-3 video. A level up or down shifts it by a fixed
step, recent videos count more, and the range says how far off it can be. It describes dictation on this site's
five difficulty levels, not a proficiency test, and is never turned into a CEFR level.

The step between levels is an assumption. Learners are few and hardly any two write the same sentence, so the
difficulty of a sentence cannot be measured yet. STEP_DOUBT widens the range for levels away from the practised ones.
"""
from collections import defaultdict
from math import exp, sqrt

from insights import listening_diagnosis as measures

STEP, STEP_DOUBT = 0.35, 0.15
MIDDLE = 3
# A video counts half as much once this many newer ones follow it. In simulated learners a longer memory lags behind
# someone who improves by several points, and gains a steady one less than half a point.
HALF_LIFE = 5
# What is measured lies a little in the past: the range allows for the learner having moved since
LAG = 0.08
# Fewer finished sentences than this say nothing; up to measures.EARLY the result is a first impression
MIN_SENTENCES = 20
# A weak starting point worth a few words, so that a perfect start is not read as certainty
_PRIOR, _PRIOR_INFORMATION = 1.2, 2.0
HISTORY = 12
# A range wider than this, in points, says too little to put a number on it
WIDEST = 30
# Two-sided 95% points of Student's t, by the number of videos less one
_T = {2: 4.30, 3: 3.18, 4: 2.78, 5: 2.57, 6: 2.45, 7: 2.36, 8: 2.31, 9: 2.26, 10: 2.23, 12: 2.18, 15: 2.13, 20: 2.09, 30: 2.04}


def _rate(logit: float) -> float:
    return 1 / (1 + exp(-logit))


def _quantile(freedom: int) -> float:
    return _T.get(freedom) or next((t for n, t in reversed(_T.items()) if n <= freedom), 4.30)


def _usable(rows: list[dict]) -> list[dict]:
    return [r for r in rows if measures.complete(r) and r['units'] and type(r.get('level')) is int
            and 1 <= r['level'] <= 5]


def _videos(rows: list[dict]) -> list[list[dict]]:
    """Sentences by video, in the order the videos qualified."""
    grouped = defaultdict(list)
    for row in rows:
        grouped[row['video_rank']].append(row)
    return [grouped[rank] for rank in sorted(grouped)]


def _fit(videos: list[list[dict]], half_life: float | None) -> tuple[float, float, float, int] | None:
    """(ability, its variance, mean level, degrees of freedom), or None without enough to go on."""
    rows = [r for part in videos for r in part]
    if len(videos) < measures.MIN_VIDEOS or len(rows) < MIN_SENTENCES:
        return None
    cap = measures.weights(rows)
    last = len(videos) - 1
    groups = []
    for i, part in enumerate(videos):
        weight = cap[measures.video(part[0])] * (0.5 ** ((last - i) / half_life) if half_life else 1)
        by_level = defaultdict(list)
        for row in part:
            by_level[row['level']].append((row['score'] * row['units'] / 100, row['units']))
        groups.append((weight, by_level))
    ability = _PRIOR
    for _ in range(30):
        slope, information = -(ability - _PRIOR) * _PRIOR_INFORMATION, _PRIOR_INFORMATION
        for weight, by_level in groups:
            for level, found in by_level.items():
                p = _rate(ability - STEP * (level - MIDDLE))
                units = sum(n for _, n in found)
                slope += weight * (sum(ok for ok, _ in found) - p * units)
                information += weight * units * p * (1 - p)
        move = slope / information
        ability += max(-1.0, min(1.0, move))
        if abs(move) < 1e-6:
            break
    # Words of one sentence go together, and so do sentences of one video: take whichever spreads more
    by_sentence = by_video = mass = total = square = 0.0
    for weight, by_level in groups:
        residuals = [ok - _rate(ability - STEP * (level - MIDDLE)) * n for level, found in by_level.items() for ok, n in found]
        units = sum(n for found in by_level.values() for _, n in found)
        by_sentence += weight ** 2 * sum(r * r for r in residuals)
        by_video += (weight * sum(residuals)) ** 2
        total += weight * sum(level * n for level, found in by_level.items() for _, n in found)
        mass += weight * units
        square += (weight * units) ** 2
    # How many videos the weights leave in effect
    effective = max(2.0, mass ** 2 / square)
    spread = max(by_sentence, by_video * effective / (effective - 1)) / information ** 2
    return ability, spread, total / mass, max(2, round(effective) - 1)


def _expected(fit: tuple, level: int) -> dict:
    ability, variance, centre, freedom = fit
    logit = ability - STEP * (level - MIDDLE)
    reach = _quantile(freedom) * sqrt(variance + LAG ** 2 + (STEP_DOUBT * (level - centre)) ** 2)
    return dict(level=level, score=round(100 * _rate(logit)), low=round(100 * _rate(logit - reach)), high=round(100 * _rate(logit + reach)))


def _settled(expected: dict) -> bool:
    return expected['high'] - expected['low'] <= WIDEST


def estimate(rows: list[dict], history: int = HISTORY) -> dict | None:
    """The present level from all the learner's sentences, and how it moved after each of the last videos.
    Not settled: there is enough practice, but the results vary too much from video to video for a number."""
    videos = _videos(_usable(rows))
    fit = _fit(videos, HALF_LIFE)
    if not fit:
        return None
    usual = min(5, max(1, round(fit[2])))
    sentences = sum(map(len, videos))
    now = _expected(fit, usual)
    if not _settled(now):
        return dict(settled=False, videos=len(videos), sentences=sentences)
    seen = {r['level'] for part in videos for r in part}
    points = []
    for n in range(max(measures.MIN_VIDEOS, len(videos) - history + 1), len(videos) + 1):
        then = _fit(videos[:n], HALF_LIFE)
        if then and _settled(_expected(then, usual)):
            points.append({**_expected(then, usual), 'videos': n})
    return {**now, 'settled': True, 'videos': len(videos), 'sentences': sentences, 'early': sentences < measures.EARLY,
            'levels': [_expected(fit, n) for n in range(1, 6) if {n - 1, n, n + 1} & seen and _settled(_expected(fit, n))],
            'history': points}


def change(rows: list[dict], recent: int = 5) -> dict | None:
    """The last videos against all before them, at the same difficulty. Both halves need enough of their own."""
    videos = _videos(_usable(rows))
    before, now = _fit(videos[:-recent], None), _fit(videos[-recent:], None)
    if not before or not now:
        return None
    level = min(5, max(1, round(now[2])))
    past, present = _expected(before, level), _expected(now, level)
    p = _rate((before[0] + now[0]) / 2 - STEP * (level - MIDDLE))
    spread = before[1] + now[1] + (STEP_DOUBT * (now[2] - before[2])) ** 2
    margin = round(100 * _quantile(min(before[3], now[3])) * sqrt(spread) * p * (1 - p))
    return dict(level=level, current=present['score'], previous=past['score'], margin=margin,
                sentences=sum(map(len, videos[-recent:])), previousSentences=sum(map(len, videos[:-recent])),
                changed=abs(present['score'] - past['score']) > margin, adjusted=True)
