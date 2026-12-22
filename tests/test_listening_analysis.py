"""Stage measurements, multilingual deterministic feedback and the one-call provider boundary."""
import json
from datetime import datetime, timedelta, timezone

import pytest
import requests

from insights import generator
from insights import listening_analysis as analysis

START = datetime(2026, 3, 1, 12, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def never_use_real_model(monkeypatch):
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)

    def blocked(*args, **kwargs):
        pytest.fail("An unintended model call was attempted")

    monkeypatch.setattr(generator.requests, 'post', blocked)


def event(rank=1, index=0, score=100, **kwargs):
    row = dict(channel_id='ch', video_id=f'vid{rank}', transcript_hash=f'edition{rank}', sentence_index=index,
               score=score, video_rank=rank, level=2, units=10, first_try=True, mode='words',
               skills=['numbers', 'functionWords'], errors=['numbers'] if score < 100 else [],
               impact=score < 100, wrong_words=None, dimensions=None, email='sensitive@example.test',
               recorded_at=START + timedelta(days=rank, minutes=index))
    return {**row, **kwargs}


def cohort(count):
    return [event(rank, i, 80 if i == 0 else 100) for rank in range(1, count + 1) for i in range(10)]


def ordered(rows):
    return sorted(rows, key=lambda row: row['recorded_at'])


def ability(report, key):
    return next(a for a in report['abilities'] if a['key'] == key)


def test_first_review_and_semantic_denominators_are_separate():
    first = [event(1, 0, 0, units=1), event(2, 1, 100, units=3)]
    reviews = [event(1, 0, 10, first_try=False), event(1, 0, 100, first_try=False),
               event(2, 2, 0, first_try=False, units=5)]
    semantic = [event(i, 2, 35, mode='semantic', units=0,
                      dimensions={'main_idea': 1, 'details': 2, 'accuracy': 3}) for i in range(1, 6)]
    result = analysis.aggregate(ordered(first + reviews + semantic + [
        event(mode='semantic', units=0, first_try=False, dimensions={'main_idea': 0})]), 5)
    assert result['accuracy'] == 75 and result['reviewAccuracy'] == 44
    assert result['sentences'] == 2 and result['semanticCount'] == 5
    assert result['repeated'] == result['recovered'] == 1
    assert ability(result, 'numbers') == dict(key='numbers', mode='words', total=2, errors=1, score=None, previous=None, videos=2)
    assert ability(result, 'main_idea')['score'] == 33
    assert ability(result, 'details')['score'] == 67
    assert ability(result, 'accuracy')['errors'] == 0
    assert not result['focus']


def test_focus_requires_recurrence_across_videos_and_matches_exact_evidence():
    rows = cohort(5)
    for row in rows:
        # A frequent skill, an overlapping skill and a very small denominator.
        row['skills'] += ['nearMisses', 'time', 'contractions', 'relations']
        if row['sentence_index'] == 0:
            row['errors'] += ['nearMisses', 'time', 'relations', 'contractions']
        if row['sentence_index'] == 0 and row['video_rank'] <= 2:
            row['skills'].append('degree')
            row['errors'].append('degree')
        if row['video_rank'] == 1:
            row['errors'].append('functionWords')
    report = analysis.aggregate(rows, 5)
    assert len(report['focus']) == 3
    assert all(f['key'] not in ('functionWords', 'degree') for f in report['focus'])
    assert ability(report, 'degree')['score'] is None
    assert ability(report, 'negation')['score'] is None
    assert ability(report, 'numbers')['score'] == 90
    for item in report['focus']:
        assert (item['errors'], item['total'], item['videos']) == (5, 50, 5)
        assert item['evidence'] == [
            {'channelId': 'ch', 'videoId': f'vid{i}', 'transcriptVersion': f'edition{i}', 'index': 0, 'mode': 'words'}
            for i in (5, 4)]
    assert [entry['day'] for entry in report['plan']] == list(range(1, 8))
    assert report['plan'][-1]['skill'] == report['focus'][0]['key']
    assert report['plan'][-1]['kind'] == 'test'
    assert all(entry['minutes'] in {5, 10, 15} for entry in report['plan'])


def test_frequent_words_count_distinct_sentences_and_use_latest_same_edition_review():
    rows = cohort(5)
    rows[0]['wrong_words'] = [{'word': 'Fifteen', 'typed': 'fifty'}, {'word': 'fifteen'}, {'word': 'oneoff'}]
    rows[10]['wrong_words'] = [{'word': 'fifteen', 'typed': 'fifty'}]
    rows[20]['wrong_words'] = None
    rows[30]['wrong_words'] = []
    rows[40]['wrong_words'] = [{'word': '??'}]

    def check(state, repeated, fixed):
        report = analysis.aggregate(ordered(rows), 5)
        assert len(report['words']) == 1
        word = report['words'][0]
        assert word['status'] == state and word['errors'] == 2 and word['videos'] == 2
        assert word['evidence'][0]['typed'] == 'fifty'
        assert report['repeated'] == repeated and report['recovered'] == fixed

    check('review', 0, 0)
    rows.append(event(1, 0, 100, first_try=False, transcript_hash='another'))
    check('review', 0, 0)
    rows.append(event(1, 0, 100, first_try=False, recorded_at=START + timedelta(days=10)))
    check('improving', 1, 1)
    rows.append(event(2, 0, 100, first_try=False, recorded_at=START + timedelta(days=11)))
    check('recovered', 2, 2)
    rows.append(event(2, 0, 90, first_try=False, recorded_at=START + timedelta(days=12)))
    check('improving', 2, 1)


def test_recovered_targets_are_not_promoted_as_unresolved_weaknesses():
    rows = cohort(5) + [event(i, first_try=False, recorded_at=START + timedelta(days=8)) for i in range(1, 6)]
    result = analysis.aggregate(rows, 5)
    assert result['focus'] == []
    assert result['repeated'] == result['recovered'] == 5
    assert ability(result, 'numbers')['errors'] == 5
    assert all(day['skill'] is None for day in result['plan'])


def test_last_five_comparison_excludes_unknown_difficulty_and_avoids_cherry_picking():
    rows = []
    for rank in range(1, 12):
        level = {1: 3, 2: 3, 6: 3, 7: 3, 3: 2, 8: 2}.get(rank)
        rows += [event(rank, i, 60 if rank <= 5 else 80, level=level) for i in range(5)]
    report = analysis.aggregate(rows, 10)
    assert report['videos'] == 10 and report['sentences'] == 50
    assert report['comparison'] == {'sentences': 10, 'previousSentences': 10, 'current': 80, 'previous': 60, 'level': 3}
    assert report['accuracy'] == 70
    assert ability(report, 'numbers')['previous'] == 0
    assert analysis.aggregate(rows, 5)['comparison'] is None
    assert analysis.aggregate(rows[1:], 10)['comparison'] is None
    one_video = [dict(row, video_id='same') if row['video_rank'] <= 5 else row for row in rows]
    assert analysis.aggregate(one_video, 10)['comparison'] is None
    assert analysis.aggregate([dict(r, level=None) for r in rows], 10)['comparison'] is None


def test_long_term_comparison_uses_disjoint_windows_and_localized_measurements():
    rows = [event(i, j, 60 if i <= 25 else 80 if i <= 40 else 90) for i in range(1, 51) for j in range(5)]
    report = analysis.aggregate(rows, 50)
    assert report['_longTerm'][50]['previous'] == 60
    assert report['_longTerm'][20]['previous'] == 80
    assert report['_longTerm'][20]['current'] == 90
    complete = analysis.summarize(report, 'zh', use_ai=False)
    assert '_longTerm' not in complete and not complete['ai']
    assert '最近 20 个视频' in complete['summary'] and '最近 50 个视频' in complete['summary']
    assert '60%' in complete['summary'] and '90%' in complete['summary']
    unknown = analysis.aggregate([dict(r, level=None) for r in rows], 20)
    assert '样本不足' in analysis.summarize(unknown, 'zh')['summary']


def test_trends_use_utc_calendar_days_and_do_not_fill_gaps_or_blend_attempts():
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    local = (today - timedelta(minutes=15)).astimezone(timezone(timedelta(hours=8)))
    rows = [event(recorded_at=today - timedelta(days=90)),
            event(1, 1, 60, recorded_at=today - timedelta(days=89)),
            event(2, 2, 77, recorded_at=local),
            event(2, 3, 93, recorded_at=local, first_try=False),
            event(3, 4, 80, recorded_at=today, mode='semantic', units=0)]
    assert analysis.trend(rows, 7) == [
        {'date': (today - timedelta(days=1)).date().isoformat(), 'accuracy': 77, 'review': 93, 'sentences': 1,
         'semantic': None, 'semanticReview': None, 'semanticCount': 0},
        {'date': today.date().isoformat(), 'accuracy': None, 'review': None, 'sentences': 0, 'semantic': 80, 'semanticReview': None, 'semanticCount': 1}]
    stage = analysis.aggregate(rows, 5)
    assert len(stage['trends']) == 3 and stage['trends'][0]['accuracy'] == 60
    assert analysis.trend([], 30) == []


@pytest.mark.parametrize(('language', 'token'), [('zh', '视频'), ('zhTraditional', '影片'), ('en', 'videos'),
                                                ('ja', '動画'), ('ko', '동영상')])
def test_rule_only_report_supports_all_explanation_languages(language, token):
    report = analysis.aggregate(cohort(5), 5)
    for result in (analysis.summarize(report, language, api_key='unused', use_ai=False),
                   analysis.summarize(report, language)):
        assert result['ai'] is False and token in result['summary']
        assert result['tips'] and result['strengths'] and len(result['plan']) == 7
        assert '_longTerm' not in result and 'summary' not in report
    assert not analysis.summarize(analysis.aggregate([], 5), language, api_key='unused')['ai']


@pytest.mark.parametrize('failure', ['overload', 'timeout', 'json', 'unverified', 'keys', 'language', 'number'])
def test_failed_or_unverified_commentary_never_retries_or_changes_facts(monkeypatch, failure):
    calls = []

    def provider(url, **options):
        calls.append(url)
        if failure == 'timeout':
            raise requests.Timeout('unreachable')
        payload = dict(summary='Check quantities in your answers.', tips=['Play the line.'],
                       notes=[dict(key='numbers', note='Write the quantity separately.')])
        if failure == 'unverified':
            payload['summary'] = 'You misheard the speaker.'
        if failure == 'keys':
            payload['notes'][0]['key'] = 'invented'
        if failure == 'language':
            payload['summary'] = '测试'
        if failure == 'number':
            payload['summary'] = 'Your grade was 99%.'
        result = requests.Response()
        result.status_code = 503 if failure == 'overload' else 200
        result._content = (b'oops' if failure == 'json' else
                           json.dumps({'choices': [{'message': {'content': json.dumps(payload)}}]}).encode())
        return result

    monkeypatch.setattr(generator.requests, 'post', provider)
    report = analysis.aggregate(cohort(5), 5)
    result = analysis.summarize(report, 'en', 'unused')
    assert result == analysis.summarize(report, 'en', use_ai=False)
    assert len(calls) == 1


def test_one_bounded_model_request_never_sends_identity_or_raw_attempts(monkeypatch):
    calls = []

    def provider(url, **options):
        calls.append(options['json'])
        response = requests.Response()
        response.status_code = 200
        content = dict(summary='Quantities differ across several answers.', tips=['Isolate the amount and replay.'],
                       notes=[dict(key='numbers', note='Retell the amount with its unit before checking.')], accuracy=0)
        response._content = json.dumps({'choices': [{'message': {'content': json.dumps(content)}}]}).encode()
        return response

    monkeypatch.setattr(generator.requests, 'post', provider)
    rows = cohort(50)
    for row in rows:
        row['wrong_words'] = [{'word': 'fifteen', 'typed': 'SECRET_TYPED'}]
        row['transcript'] = 'SECRET_LINE'
    report = analysis.aggregate(rows, 50)
    result = analysis.summarize(report, 'en', 'test')
    assert result['ai'] and result['accuracy'] == 98
    assert result['focus'][0]['note'].startswith('Retell')
    assert 'note' not in report['focus'][0] and '_longTerm' not in result
    assert 'level 2' in result['summary']
    assert len(calls) == 1 and calls[0]['max_tokens'] == 850 and calls[0]['thinking']['type'] == 'disabled'
    payload = calls[0]['messages'][1]['content']
    assert 'fifteen' in payload and len(payload) < 2000
    assert not any(marker in payload for marker in ('SECRET', 'sensitive@example.test', 'edition', 'vid1', '2026'))


@pytest.mark.parametrize('count', [6, 7, 8, 9])
def test_late_first_milestone_includes_all_fifty_first_answers(count):
    rows = [event(i, j) for i in range(1, count + 1) for j in range(5)]
    rows.extend(event(count, i + 5) for i in range(50 - len(rows)))
    snapshot = rows[-1]['recorded_at']
    rows.append(event(count, 51, 0, recorded_at=snapshot + timedelta(days=1)))
    result = analysis.aggregate(rows, count, cutoff=snapshot)
    assert (result['videos'], result['sentences'], result['accuracy']) == (count, 50, 100)
    assert result['comparison'] is None
    assert all(a['previous'] is None for a in result['abilities'])
    assert not analysis.aggregate(rows, count, cutoff=snapshot + timedelta(days=100))['trends']
