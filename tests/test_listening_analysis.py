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


def measured(row, **changes):
    """The word counts a client sends along: one word per skill, in a sentence of forty."""
    if row['mode'] != 'words':
        return row
    errors = [k for k in row['skills'] if k in row['errors']]
    details = dict(words=40, gap=0, ok=40 - len(errors), done=True, causes=['weak'] if errors else [],
                   skills={k: [int(k not in errors), 1] for k in row['skills']})
    return {**row, 'details': {**details, **row.get('extra', {}), **changes}}


def aggregate(rows, milestone, **options):
    return analysis.aggregate([measured(r) for r in rows], milestone, **options)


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
    result = aggregate(ordered(first + reviews + semantic + [
        event(mode='semantic', units=0, first_try=False, dimensions={'main_idea': 0})]), 5)
    # Three reviews are too few for a score of their own
    assert result['accuracy'] == 75 and result['reviewAccuracy'] is None and result['reviewCount'] == 3
    assert result['sentences'] == 2 and result['semanticCount'] == 5
    assert result['repeated'] == result['recovered'] == 1
    assert ability(result, 'numbers') == dict(
        key='numbers', mode='words', total=2, errors=1, sentences=2, score=None, low=None, high=None, previous=None, videos=2)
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
    report = aggregate(rows, 5)
    assert len(report['focus']) == 3
    assert all(f['key'] not in ('functionWords', 'degree') for f in report['focus'])
    assert ability(report, 'degree')['score'] is None
    assert ability(report, 'negation')['score'] is None
    assert ability(report, 'numbers')['score'] == 90
    for item in report['focus']:
        assert (item['errors'], item['total'], item['videos']) == (5, 50, 5)
        assert item['tentative'] and item['sentences'] == 50
    # Each sentence illustrates one skill while there are others left
    assert [[e['videoId'] for e in item['evidence']] for item in report['focus']] == [
        ['vid5', 'vid4'], ['vid3', 'vid2'], ['vid1', 'vid5']]
    assert report['focus'][0]['evidence'][0] == {
        'channelId': 'ch', 'videoId': 'vid5', 'transcriptVersion': 'edition5', 'index': 0, 'mode': 'words'}
    assert [entry['day'] for entry in report['plan']] == list(range(1, 8))
    # The common type of difference and the weak skill take turns
    assert report['plan'][0]['cause'] == report['plan'][-1]['cause'] == 'weak'
    assert report['plan'][1]['skill'] == report['focus'][0]['key']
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
        report = aggregate(ordered(rows), 5)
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
    result = aggregate(rows, 5)
    assert result['focus'] == []
    assert result['repeated'] == result['recovered'] == 5
    assert ability(result, 'numbers')['errors'] == 5
    assert all(day['skill'] is None for day in result['plan'])


def test_last_five_comparison_excludes_unknown_difficulty_and_avoids_cherry_picking():
    rows = []
    for rank in range(1, 12):
        level = {1: 3, 2: 3, 3: 3, 6: 3, 7: 3, 8: 3, 4: 2, 9: 2}.get(rank)
        rows += [event(rank, i, 60 if rank <= 5 else 80, level=level) for i in range(15)]
    report = aggregate(rows, 10)
    assert report['videos'] == 10 and report['sentences'] == 150 and report['stage'] == 'full'
    margin = report['comparison'].pop('margin')
    assert 0 < margin < 20
    assert report['comparison'] == {'sentences': 45, 'previousSentences': 45, 'current': 80, 'previous': 60, 'level': 3,
                                    'changed': True}
    # A few points are within what other sentences would give
    close = aggregate([dict(r, score=62) if r['video_rank'] > 5 else r for r in rows], 10)['comparison']
    assert (close['current'], close['previous'], close['changed']) == (62, 60, False)
    assert report['accuracy'] == 70
    assert ability(report, 'numbers')['previous'] == 0
    assert aggregate(rows, 5)['comparison'] is None
    assert aggregate(rows[6:], 10)['comparison'] is None
    one_video = [dict(row, video_id='same') if row['video_rank'] <= 5 else row for row in rows]
    assert aggregate(one_video, 10)['comparison'] is None
    assert aggregate([dict(r, level=None) for r in rows], 10)['comparison'] is None


def test_progress_is_judged_at_the_same_difficulty_and_said_in_plain_words():
    """Harder videos lower the raw score of a steady learner. That is no step back."""
    def report(rows):
        measured = aggregate(rows, 15)
        return measured, analysis.summarize(measured, 'zh', use_ai=False)['summary']
    steady, text = report([event(i, j, 85 + (i + j) % 3) for i in range(1, 16) for j in range(10)])
    assert steady['change']['changed'] is False and '和之前差不多' in text
    better, text = report([event(i, j, (60 if i <= 10 else 92) + (i + j) % 3) for i in range(1, 16) for j in range(10)])
    assert better['change']['changed'] and '你在进步' in text and f"之前大约 {better['change']['previous']}%" in text
    assert better['change']['previous'] in (60, 61, 62)
    harder = [event(i, j, (86 if i <= 10 else 81) + (i + j) % 3, level=2 if i <= 10 else 3) for i in range(1, 16) for j in range(10)]
    measured, text = report(harder)
    assert measured['change']['changed'] is False and '没之前好' not in text
    assert measured['change']['previous'] < 86
    unknown, text = report([dict(r, level=None) for r in harder])
    assert unknown['change'] is unknown['level'] is None and '之前' not in text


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
    stage = aggregate(rows, 5)
    assert len(stage['trends']) == 3 and stage['trends'][0]['accuracy'] == 60
    assert analysis.trend([], 30) == []


@pytest.mark.parametrize(('language', 'token'), [('zh', '你最弱的是'), ('zhTraditional', '最弱的是'), ('en', 'You are weakest at'),
                                                ('ja', '苦手'), ('ko', '약한')])
def test_rule_only_report_supports_all_explanation_languages(language, token):
    report = aggregate(cohort(5), 5)
    for result in (analysis.summarize(report, language, api_key='unused', use_ai=False),
                   analysis.summarize(report, language)):
        assert result['ai'] is False and token in result['summary']
        assert result['tips'] and result['strengths'] and len(result['plan']) == 7
        assert '_standing' not in result and 'summary' not in report
    assert not analysis.summarize(aggregate([], 5), language, api_key='unused')['ai']


@pytest.mark.parametrize('failure', ['overload', 'timeout', 'json', 'unverified', 'tips', 'language', 'number'])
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
        if failure == 'tips':
            payload['tips'] = ['You heard 3 words.']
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
    report = aggregate(cohort(5), 5)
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
    report = aggregate(rows, 50)
    result = analysis.summarize(report, 'en', 'test')
    assert result['ai'] and result['accuracy'] == 98
    assert result['focus'][0]['note'].startswith('Retell')
    assert 'note' not in report['focus'][0] and '_standing' not in result
    assert result['summary'].endswith('Your last 5 videos went about as well as before.')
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
    result = aggregate(rows, count, cutoff=snapshot)
    assert (result['videos'], result['sentences'], result['accuracy']) == (count, 50, 100)
    assert result['comparison'] is None
    assert all(a['previous'] is None for a in result['abilities'])
    assert not aggregate(rows, count, cutoff=snapshot + timedelta(days=100))['trends']


def test_unfinished_sentences_are_counted_apart_and_lower_no_skill():
    rows = cohort(6)
    for row in rows:
        if row['sentence_index'] >= 8:
            row.update(score=10, skills=['numbers'], errors=['numbers'], extra=dict(gap=30, ok=2, done=False, causes=['gap']))
    report = aggregate(rows, 6)
    assert (report['sentences'], report['complete'], report['incomplete']) == (60, 48, 12)
    assert report['accuracy'] == 98 and ability(report, 'numbers')['total'] == 48
    assert report['stage'] == 'collecting' and report['needed'] == 50 and report['focus'] == []
    gap = report['diagnosis']['causes'][0]
    assert (gap['key'], gap['sentences'], gap['videos']) == ('gap', 12, 6)
    assert report['plan'][0]['cause'] == 'gap' and report['plan'][0]['skill'] is None
    text = analysis.summarize(report, 'zh', use_ai=False)['summary']
    assert text.startswith('你最常见的问题：整段没写出来。写错的 18 句里，有 12 句是这样。')
    assert '写完 50 句' in text and '你最弱的是' not in text


def test_a_skill_is_named_only_when_clearly_weaker_than_the_others():
    """Differences spread evenly over every skill are not a weakness in any of them."""
    rows = [event(rank, i, 80, errors=[]) for rank in range(1, 11) for i in range(20)]
    for i, row in enumerate(rows):
        row['skills'] = ['numbers', 'functionWords', 'longWords']
        row['errors'] = [row['skills'][i % 3]] if i % 5 == 0 else []
    even = [measured(r, words=3, ok=3 - len(r['errors'])) for r in rows]
    report = analysis.aggregate(even, 10)
    assert report['stage'] == 'full' and report['focus'] == []
    assert '没有哪类词明显比别的更弱' in analysis.summarize(report, 'zh', use_ai=False)['summary']
    for i, row in enumerate(rows):
        row['errors'] = ['longWords'] if i % 3 == 0 else []
    weak = analysis.aggregate([measured(r, words=12, ok=12 - len(r['errors'])) for r in rows], 10)
    assert [f['key'] for f in weak['focus']] == ['longWords'] and not weak['focus'][0]['tentative']
    skill = ability(weak, 'longWords')
    assert skill['low'] < skill['score'] < skill['high']


def test_one_long_video_does_not_decide_the_average():
    rows = [event(1, i, 20) for i in range(60)] + [event(rank, i) for rank in range(2, 6) for i in range(5)]
    assert aggregate(rows, 5)['accuracy'] == 73  # 10 of the 60 count, against 20 others; unweighted it is 40


def test_a_second_listen_is_neither_a_first_answer_nor_a_review():
    rows = cohort(5)
    for row in rows:
        if row['sentence_index'] == 0:
            row['extra'] = dict(plays=2, rate=0.75)
        else:
            row['extra'] = dict(plays=1)
    again = [event(rank, 0, 100 if rank < 4 else 90, first_try=False, source='second',
                   errors=[], extra=dict(causes=[] if rank < 4 else ['sound'])) for rank in range(1, 6)]
    report = aggregate(ordered(rows + again), 5)
    assert report['reviewCount'] == report['repeated'] == report['recovered'] == 0
    assert report['sentences'] == 50 and all(day['review'] is None for day in report['trends'])
    assert report['diagnosis']['second'] == dict(count=5, solved=3, improved=2, persistent=[dict(key='sound', sentences=2)])
    assert report['diagnosis']['listens'] == dict(count=50, average=1.1, once=45, slowed=5)


def test_long_sentences_are_compared_only_with_enough_of_both():
    rows = cohort(5)
    for row in rows:
        long = row['sentence_index'] >= 5
        row['extra'] = dict(words=14 if long else 6, gap=5 if long and row['sentence_index'] == 9 else 0)
    assert aggregate(rows, 5)['diagnosis']['length'] == dict(
        limit=9, short=dict(total=25, gaps=0), long=dict(total=25, gaps=5))
    assert aggregate(rows[:5], 5)['diagnosis']['length'] is None


def test_answers_without_details_support_scores_but_no_skill_conclusion():
    report = analysis.aggregate(cohort(6), 6)
    assert report['accuracy'] == 98 and report['complete'] == 60
    assert report['focus'] == [] and report['diagnosis'] is None
    assert all(a['total'] == 0 and a['score'] is None for a in report['abilities'])


def test_one_unusable_note_or_tip_does_not_discard_the_comment(monkeypatch, caplog):
    reply = dict(summary='Quantities differ in several answers.', tips=['Replay the amount.', 'Try 3 times.', None],
                 notes=[dict(key='invented', note='Listen again.'), dict(key='numbers', note='99% wrong'), 'odd'])
    monkeypatch.setattr(generator, '_chat', lambda *a, **k: (reply, {}))
    result = analysis.summarize(aggregate(cohort(5), 5), 'en', 'test')
    assert result['ai'] and result['tips'] == ['Replay the amount.']
    assert all('note' not in f for f in result['focus'])
    reply['summary'] = 'You misheard it.'
    assert not analysis.summarize(aggregate(cohort(5), 5), 'en', 'test')['ai']
    assert 'summary has a number or an unsupported claim' in caplog.text


def test_each_problem_shows_what_was_written_for_what():
    """Only sentences with one kind of problem supply the pair, so it cannot illustrate another one."""
    rows = cohort(6)
    for row in rows:
        if row['score'] < 100:
            row['wrong_words'] = [{'word': f"fifteen{row['video_rank']}", 'typed': 'fifty'}]
            if row['video_rank'] == 6:
                row['extra'] = dict(causes=['weak', 'ending'])
                row['wrong_words'] = [{'word': 'mixed', 'typed': 'up'}]
            if row['video_rank'] == 5:
                row['wrong_words'] = [{'word': 'left'}]
    report = aggregate(rows, 6)
    weak = next(c for c in report['diagnosis']['causes'] if c['key'] == 'weak')
    assert [(p['word'], p.get('typed')) for p in weak['pairs']] == [
        ('fifteen4', 'fifty'), ('fifteen3', 'fifty'), ('fifteen2', 'fifty')]
    assert weak['pairs'][0]['videoId'] == 'vid4'
    assert next(c for c in report['diagnosis']['causes'] if c['key'] == 'ending')['pairs'] == []


def test_weak_spots_say_what_became_of_them_since_the_last_report():
    def report(wrong, count):
        rows = [event(rank, i, 80) for rank in range(1, count + 1) for i in range(20)]
        for i, row in enumerate(rows):
            row['skills'] = ['numbers', 'longWords', 'functionWords']
            row['errors'] = [wrong(row)] if i % 3 == 0 and wrong(row) else []
        return analysis.aggregate([measured(r, words=12, ok=12 - len(r['errors'])) for r in rows], count)
    before = report(lambda row: 'numbers', 10)
    assert [f['key'] for f in before['focus']] == ['numbers']
    stored = analysis.summarize(before, 'en', use_ai=False)
    still = report(lambda row: 'numbers', 15)
    analysis.compare_focus(still, stored)
    assert still['focus'][0]['since'] == 'still' and still['views']['words']['focus'] == still['focus'] and not still['improved']
    later = report(lambda row: 'numbers' if row['video_rank'] <= 5 else 'longWords', 40)
    analysis.compare_focus(later, stored)
    assert [(f['key'], f['since']) for f in later['focus']] == [('longWords', 'new')]
    assert [(i['key'], i['previous'] < i['current']) for i in later['improved']] == [('numbers', True)]
    # The first report, and one that was not yet allowed to name any, leave nothing to compare with
    for previous in (None, {**stored, 'stage': 'collecting'}):
        alone = report(lambda row: 'numbers', 15)
        analysis.compare_focus(alone, previous)
        assert 'since' not in alone['focus'][0] and alone['improved'] == []


@pytest.mark.parametrize(('language', 'jargon'), [
    ('zh', '样本|首答|匹配|核实|加权|跨视频|跨期|差异|语义|维度'), ('zhTraditional', '樣本|首答|比對|核實|加權|跨影片|差異|語意|維度'),
    ('en', r'sample|first attempt|verified|weighted|difference|token|recurring'), ('ja', 'サンプル|一致率|差異|傾向|集計'),
    ('ko', '표본|일치율|차이|집계|가중'), ('es', 'muestra|verificad|ponderad|coincidencia'),
    ('fr', 'échantillon|vérifié|pondéré|correspondance'), ('de', 'Stichprobe|geprüfte|gewichtet|Abweichung')])
def test_fixed_sentences_avoid_analyst_language(language, jargon):
    import re
    at = analysis._LANGS.index(language)
    for table in (analysis._COPY, analysis._LABELS, analysis._CAUSES):
        for key, texts in table.items():
            assert not re.search(jargon, re.sub(r'{\w+}', '', texts[at]), re.I), (key, texts[at])


def test_japanese_and_korean_problems_have_their_own_names():
    def summary(language):
        return analysis.summarize(aggregate([{**r, 'language': language} for r in cohort(12)], 12), 'zh', use_ai=False)
    assert '助词漏写或写错' in summary('ja')['summary'] and '助词漏写或写错' in summary('ko')['summary']
    assert '助词很短' in summary('ja')['tips'][0]
    assert '小词漏写或写错' in summary('fr')['summary'] and '助词' not in str(summary('fr'))


def test_the_model_words_known_methods_and_never_makes_up_its_own():
    facts = json.loads(analysis._message(aggregate(cohort(12), 12), 'en'))
    assert facts['methods'] == [analysis._COPY['tip_weak'][0], analysis._COPY['transfer'][0]]
    # Nothing to compare with: the model must not be led to talk about progress
    assert 'progress' not in json.loads(analysis._message(aggregate(cohort(5), 5), 'en'))
