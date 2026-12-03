"""Video difficulty levels (content/difficulty.py) and their cache in the video hash."""
import json

from content import difficulty, video_service

CH = 'ch1'


def _transcript(sentence, seconds_each, count=10):
    return [{'start': i * seconds_each, 'end': (i + 1) * seconds_each, 'transcript': sentence} for i in range(count)]


def test_slow_plain_speech_is_easier_than_fast_rare_vocabulary():
    easy = difficulty.grade(_transcript('I like to go to the park with my friends.', 5), 'en')
    hard = difficulty.grade(_transcript(
        'Photosynthesis converts luminous energy into chemical energy within chloroplasts of plant cells today.', 4), 'en')
    assert easy['level'] == 1 and hard['level'] == 5
    assert easy['wpm'] == 120 and hard['rare_ratio'] > 0.2


def test_names_do_not_count_as_rare_words():
    graded = difficulty.grade(_transcript('Yesterday I met Xylophonia and Quorvex at the station.', 4), 'en')
    assert graded['rare_ratio'] == 0


def test_short_or_non_english_transcripts_are_not_graded():
    assert difficulty.grade(_transcript('Hello there.', 1, 3), 'en') is None
    assert difficulty.grade(_transcript('今日はカフェでコーヒーを注文します', 3), 'ja') is None


def test_video_list_grades_once_and_regrades_after_an_edit(resource_redis, monkeypatch):
    resource_redis.hset(f'channel:{CH}', mapping={'id': CH, 'language': 'en'})
    transcript = _transcript('I like to go to the park with my friends.', 5)
    resource_redis.hset(f'video:{CH}:v1', mapping={'video_id': 'v1', 'visibility': 'public',
                                                   'transcript': json.dumps(transcript)})
    calls = []
    real_grade = difficulty.grade
    monkeypatch.setattr(difficulty, 'grade', lambda *a: calls.append(a) or real_grade(*a))

    assert video_service.list_channel_videos(CH)[0]['difficulty']['level'] == 1
    assert video_service.list_channel_videos(CH)[0]['difficulty']['level'] == 1
    assert len(calls) == 1

    resource_redis.hset(f'video:{CH}:v1', 'transcript', json.dumps(transcript[:2]))
    assert video_service.list_channel_videos(CH)[0]['difficulty'] is None
    assert len(calls) == 2
