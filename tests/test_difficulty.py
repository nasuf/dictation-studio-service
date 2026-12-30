"""Video difficulty levels (content/difficulty.py), their cache in the video hash, and the regrade job."""
import json

from content import difficulty, video_service
from jobs import regrade_difficulty

CH = 'ch1'


def _transcript(sentence, seconds_each, count=10):
    return [{'start': i * seconds_each, 'end': (i + 1) * seconds_each, 'transcript': sentence} for i in range(count)]


def test_slow_plain_speech_is_easier_than_fast_rare_vocabulary():
    easy = difficulty.grade(_transcript('I like to go to the park with my friends.', 5), 'en')
    hard = difficulty.grade(_transcript(
        'Photosynthesis converts luminous energy into chemical energy within chloroplasts of plant cells, '
        'whereupon enzymatic cascades synthesize carbohydrates from atmospheric carbon dioxide.', 6), 'en')
    assert easy['level'] == 1 and hard['level'] == 5
    assert hard['rare_ratio'] > 0.2 and easy['from_audio'] is False


def test_names_do_not_count_as_rare_words():
    graded = difficulty.grade(_transcript('Yesterday I met Xylophonia and Quorvex at the station.', 4), 'en')
    assert graded['rare_ratio'] == 0


def test_a_long_pause_in_one_sentence_does_not_slow_the_whole_video():
    steady = _transcript('We walked down to the river and sat on the bank.', 4)
    paused = [dict(item) for item in steady]
    # One sentence runs over a minute of music
    paused[3]['end'] += 60
    for item in paused[4:]:
        item['start'] += 60
        item['end'] += 60
    assert difficulty.grade(paused, 'en')['wpm'] == difficulty.grade(steady, 'en')['wpm']


def test_cutting_the_same_text_into_other_steps_changes_neither_sentences_nor_rare_words():
    sentences = ['We walked down to the river with Xylophonia and sat on the bank.', 'She asked, "Why?" Nobody knew the answer.']
    whole = [{'start': i * 8, 'end': i * 8 + 8, 'transcript': text} for i, text in enumerate(sentences * 4)]
    halves = []
    for item in whole:
        words = item['transcript'].split()
        for n, part in enumerate((words[:4], words[4:])):
            halves.append({'start': item['start'] + n * 4, 'end': item['start'] + n * 4 + 4, 'transcript': ' '.join(part)})
    one, two = difficulty.grade(whole, 'en'), difficulty.grade(halves, 'en')
    assert one['words_per_sentence'] == two['words_per_sentence'] == 6.7
    assert one['rare_ratio'] == two['rare_ratio'] == 0


def test_text_without_full_stops_is_one_long_sentence_not_an_error():
    graded = difficulty.grade(_transcript('and then we walked down to the river', 4), 'en')
    assert graded['words_per_sentence'] == difficulty.MAX_SENTENCE_WORDS


def test_audio_metrics_replace_the_text_rate_and_hard_to_hear_audio_is_harder():
    transcript = _transcript('We walked down to the river and sat on the bank for a while.', 5)
    text_only = difficulty.grade(transcript, 'en')
    clear = difficulty.grade(transcript, 'en', {'wpm': 150, 'clarity': 0.995})
    murky = difficulty.grade(transcript, 'en', {'wpm': 150, 'clarity': 0.9})
    assert clear['from_audio'] and clear['wpm'] == 150 and clear['clarity'] == 0.995
    assert text_only['clarity'] is None
    assert murky['score'] > clear['score']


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


def test_regrade_job_stores_audio_metrics_and_grades_every_video(resource_redis, tmp_path):
    resource_redis.hset(f'channel:{CH}', mapping={'id': CH, 'language': 'en'})
    transcript = json.dumps(_transcript('We walked down to the river and sat on the bank for a while.', 5))
    for vid in ('v1', 'v2'):
        resource_redis.hset(f'video:{CH}:{vid}', mapping={'video_id': vid, 'visibility': 'private', 'transcript': transcript})
    metrics = tmp_path / 'audio.json'
    metrics.write_text(json.dumps({f'{CH}:v1': {'wpm': 205, 'clarity': 0.95}}))

    result = regrade_difficulty.main(str(metrics))

    assert result['audio_metrics_stored'] == 1
    stored = json.loads(resource_redis.hget(f'video:{CH}:v1', 'difficulty'))['grade']
    assert stored['from_audio'] and stored['wpm'] == 205
    assert json.loads(resource_redis.hget(f'video:{CH}:v2', 'difficulty'))['grade']['from_audio'] is False
    # The grade is cached: listing the videos doesn't grade them again
    before = resource_redis.hget(f'video:{CH}:v1', 'difficulty')
    video_service.list_channel_videos(CH, 'all')
    assert resource_redis.hget(f'video:{CH}:v1', 'difficulty') == before
    # Visibility untouched
    assert resource_redis.hget(f'video:{CH}:v1', 'visibility') == 'private'
