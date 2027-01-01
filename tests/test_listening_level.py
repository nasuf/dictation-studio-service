"""The rolling dictation level: one number at a stated difficulty, with an honest range."""
import random
from math import exp

from insights import listening_level as level


def rows(videos, *, chance, seed=1, size=12):
    """Sentences of ten words, each word right with chance(rank, video level)."""
    rng = random.Random(seed)
    result = []
    for rank, grade in enumerate(videos, 1):
        for index in range(size):
            right = sum(rng.random() < chance(rank, grade) for _ in range(10))
            result.append(dict(channel_id='c', video_id=f'v{rank}', transcript_hash='h', sentence_index=index, video_rank=rank,
                               level=grade, units=10, score=10 * right, details=dict(done=True)))
    return result


def steady(ability):
    return lambda rank, grade: 1 / (1 + exp(-(ability - level.STEP * (grade - 3))))


def test_a_steady_learner_keeps_the_level_on_harder_videos():
    climbing = rows([1] * 5 + [2] * 5 + [4] * 5 + [5] * 5, chance=steady(1.4))
    raw = [sum(r['score'] for r in climbing if r['video_rank'] in span) / (12 * 5) for span in (range(1, 6), range(16, 21))]
    found = level.estimate(climbing)
    at_three = next(item for item in found['levels'] if item['level'] == 3)
    assert raw[0] - raw[1] > 15 and at_three['low'] <= 80 <= at_three['high'] and abs(at_three['score'] - 80) <= 5
    assert [item['score'] for item in found['levels']] == sorted((item['score'] for item in found['levels']), reverse=True)
    assert not level.change(climbing)['changed']


def test_recent_practice_weighs_more_and_old_practice_still_counts():
    improving = rows([3] * 20, chance=lambda rank, grade: 0.6 if rank <= 12 else 0.9)
    found = level.estimate(improving)
    assert 80 <= found['score'] <= 90
    assert found['history'][0]['score'] < found['history'][-1]['score'] == found['score']
    assert [p['videos'] for p in found['history']] == list(range(9, 21))
    change = level.change(improving)
    assert change['changed'] and change['current'] > change['previous'] and change['margin'] > 0


def test_too_little_or_unrated_practice_has_no_level():
    chance = steady(1.2)
    assert level.estimate([]) is None
    assert level.estimate(rows([3, 3], chance=chance)) is None
    assert level.estimate(rows([3, 3, 3], chance=chance, size=6)) is None
    assert level.estimate([{**r, 'level': None} for r in rows([3] * 5, chance=chance)]) is None
    assert level.estimate([{**r, 'details': dict(done=False)} for r in rows([3] * 5, chance=chance)]) is None
    assert level.estimate(rows([3] * 4, chance=chance, size=8))['early']
    assert not level.estimate(rows([3] * 6, chance=chance))['early']
    assert level.change(rows([3] * 6, chance=chance)) is None


def test_a_perfect_start_is_not_taken_for_certainty_and_the_range_narrows():
    perfect = level.estimate(rows([3] * 3, chance=lambda *_: 1, size=8))
    assert 90 <= perfect['score'] <= 100 and perfect['low'] < perfect['score']
    few, many = (level.estimate(rows([3] * n, chance=steady(1.2), seed=3)) for n in (4, 25))
    assert many['high'] - many['low'] < few['high'] - few['low']


def test_results_that_vary_too_much_give_no_number():
    uneven = rows([2, 3, 2, 3, 2, 3], chance=lambda rank, grade: (0.98, 0.3)[rank % 2])
    assert level.estimate(uneven) == dict(settled=False, videos=6, sentences=72)
    settled = level.estimate(rows([3] * 12, chance=steady(1.2)))
    assert settled['settled'] and all(p['high'] - p['low'] <= level.WIDEST for p in settled['history'] + settled['levels'])
