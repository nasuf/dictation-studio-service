"""Adapt the analysis to independent practice modes without inventing paired comparisons."""

from datetime import datetime, timedelta, timezone
import json

import pytest

from insights import generator, listening_analysis as reports, semantic, semantic_skills


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.setattr(generator.requests, 'post', lambda *_a, **_kw: pytest.fail('Unexpected request'))


NOW = datetime.now(timezone.utc)


def row(rank, index, mode='semantic', **changes):
    record = dict(
        channel_id='course',
        video_id=f'v{rank}',
        video_rank=rank,
        sentence_index=index,
        level=3,
        transcript_hash=f'h{rank}',
        first_try=True,
        mode=mode,
        recorded_at=NOW - timedelta(days=50 - rank),
        score=75,
        units=0 if mode == 'semantic' else 8,
        skills=['numbers'],
        errors=['numbers'],
        impact=True,
    )
    if mode == 'semantic':
        record.update(
            dimensions={'main_idea': 3, 'details': 1, 'accuracy': 2},
            points=[
                {'text': 'Prices rose', 'status': 'covered', 'category': 'direction'},
                {'text': 'fifteen percent', 'cue': 'fifteen', 'status': 'wrong'},
            ],
        )
    if mode == 'words':
        # One of twenty words differs in every sentence, always the same skill
        record['details'] = dict(words=20, gap=0, ok=19, done=True, skills={'numbers': [0, 1]}, causes=['word'])
    return {**record, **changes}


def cohort(words=0, meaning=0, *, paired=0, count=5):
    rows = []
    for i in range(1, count + 1):
        rows += [row(i, j, 'words') for j in range(words)]
        rows += [row(i, j, paired_score=75 if j < paired else None) for j in range(meaning)]
    return rows


@pytest.mark.parametrize(
    ('words', 'meaning', 'expected'),
    [
        (10, 0, 'words'),
        (0, 10, 'semantic'),
        (7, 3, 'words'),
        (3, 7, 'semantic'),
        (6, 4, 'combined'),
        (4, 6, 'combined'),
        (5, 5, 'combined'),
    ],
)
def test_views_use_last_five_only_and_never_infer_pairs_from_shared_indices(words, meaning, expected):
    earlier = cohort(words=30 if expected != 'words' else 0, meaning=30 if expected == 'words' else 0)
    latest = [r for r in cohort(words, meaning, count=10) if r['video_rank'] > 5]
    report = reports.aggregate(earlier + latest, 10)
    assert report['mode'] == expected
    assert report['recent'] == dict(words=words * 5, semantic=meaning * 5, joint=0)
    assert report['joint']['count'] == 0 and report['joint']['semanticScore'] is None
    assert report['sampleCount'] == 150 + max(words, meaning) * 5
    assert report['joint']['evidence'] == []


def test_verified_pairs_override_dominance_and_split_only_by_measured_scores():
    rows = cohort(10, 1, paired=1)
    for r in rows:
        rank = r['video_rank']
        if not r['sentence_index']:
            w, s = [(80, 80), (90, 50), (50, 90), (79, 79), (100, 100)][rank - 1]
            r['score'] = w if r['mode'] == 'words' else s
            if r['mode'] == 'semantic':
                r['paired_score'] = w
    report = reports.summarize(reports.aggregate(rows, 5), 'en', use_ai=False)
    assert report['mode'] == 'combined'
    assert report['recent'] == {'words': 45, 'semantic': 0, 'joint': 5}
    joint = report['joint']
    assert (joint['strongBoth'], joint['wordsAhead'], joint['meaningAhead'], joint['needsBoth']) == (2, 1, 1, 1)
    assert joint['wordScore'] == joint['semanticScore'] == 80
    assert len(joint['evidence']) == 3
    assert all(isinstance(item['wordScore'], int) and item['mode'] == 'semantic' for item in joint['evidence'])
    assert {p['mode'] for p in report['plan']} == {'words', 'semantic'}
    semantic_row = next(r for r in rows if r['mode'] == 'semantic')
    for change in ({'paired_score': 77}, {'transcript_hash': 'different-edition'}, {'source': 'saved'}):
        modified = [{**r, **change} if r is semantic_row else r for r in rows]
        fewer = reports.aggregate(modified, 5)
        assert fewer['mode'] == 'words' and fewer['joint']['count'] == 4
        assert fewer['joint']['wordScore'] is None and not fewer['joint']['evidence']


def test_pure_semantic_point_totals_and_dimension_errors_are_different_denominators():
    rows = cohort(meaning=10)
    for r in rows:
        r['points'].append({'text': 'five cars', 'status': 'missed'})
        r['points'].append({'text': 'before noon', 'status': 'partial', 'category': 'time'})
    result = reports.summarize(reports.aggregate(rows, 5), 'zh', use_ai=False)
    assert result['mode'] == 'semantic' and set(result['views']) == {'semantic'}
    assert result['accuracy'] is None and result['sentences'] == 0 and result['sampleCount'] == 50
    profile = result['semantic']
    assert profile['dimensions'] == {'main_idea': 100, 'details': 33, 'accuracy': 67}
    assert profile['points'] == {'covered': 50, 'partial': 50, 'missed': 50, 'wrong': 50}
    numbers = next(c for c in profile['categories'] if c['key'] == 'numbers')
    assert numbers['total'] == 100 and numbers['videos'] == 5
    priority = next(f for f in result['focus'] if f['key'] == 'numbers')
    assert priority['total'] == 50 and priority['errors'] == 50 and priority['videos'] == 5
    assert priority['mode'] == 'semantic'
    assert {e['videoId'] for e in priority['evidence']} == {'v4', 'v5'}
    for example in priority['evidence']:
        assert (
            example['point'] == 'fifteen percent' and example['status'] == 'wrong' and example['cue'] == 'fifteen'
        )
    assert all(day['mode'] == 'semantic' for day in result['plan'])
    assert '复述' in result['summary'] and '逐词首答' not in result['summary']


def test_few_retellings_cannot_become_recurring_claims_in_a_word_report():
    data = cohort(10, 1)
    measured = reports.aggregate(data, 5)
    result = reports.summarize(measured, 'en', use_ai=False)
    assert result['mode'] == 'words' and not result['views']['semantic']['adequate']
    assert not result['views']['semantic']['plan'] and not result['views']['semantic']['focus']
    assert not result['views']['combined']['plan']
    assert result['views']['semantic']['strengths'] == []
    assert 'retellings' not in json.loads(reports._message(measured))


def test_saved_rows_are_snapshots_not_stages_or_recoveries_and_first_wins():
    rows = cohort(5, 5, count=10)
    saved = [dict(r, first_try=False, source='saved', score=20) for r in rows]
    historical = reports.summarize(reports.aggregate(saved, 10), 'zh', use_ai=False)
    assert historical['sampleCount'] == 50 and historical['sourceCounts']['savedWords'] == 50
    assert historical['sourceCounts']['savedSemantic'] == 50 and historical['semantic']['score'] == 20
    assert '保存' in historical['summary']
    assert historical['trends'] == [] and historical['comparison'] is historical['semantic']['comparison'] is None
    newer = [dict(r, source='review', score=100, recorded_at=NOW) for r in rows]
    mixed = reports.aggregate(saved + newer, 10)
    assert mixed['recovered'] == mixed['semantic']['recovered'] == 0
    assert mixed['semantic']['reviewScore'] == 100
    measured = reports.aggregate(rows + saved + newer, 10)
    assert measured['sourceCounts'] == {'firstWords': 50, 'firstSemantic': 50, 'savedWords': 0, 'savedSemantic': 0}
    assert measured['accuracy'] == measured['semantic']['score'] == 75
    assert measured['recovered'] == measured['semantic']['recovered'] == 50
    assert measured['trends'][-1]['semanticReview'] == 100 and measured['trends'][-1]['semantic'] is None


def test_cross_period_semantic_comparison_only_pairs_the_same_difficulty():
    rows = cohort(meaning=10, count=50)
    for r in rows:
        r['score'] = 70 if r['video_rank'] <= 45 else 90
    report = reports.summarize(reports.aggregate(rows, 50), 'zh', use_ai=False)
    assert report['comparison'] is None
    assert report['semantic']['comparison'].pop('margin') > 0
    assert report['semantic']['comparison'] == {
        'changed': True,
        'previous': 70,
        'current': 90,
        'level': 3,
        'sentences': 50,
        'previousSentences': 50,
    }
    assert '最近 20 个视频' in report['summary'] and '最近 50 个视频' in report['summary']
    for r in rows:
        if r['video_rank'] > 45:
            r['level'] = 1
    assert reports.aggregate(rows, 50)['semantic']['comparison'] is None


def test_preliminary_never_calls_model_even_when_a_key_exists(monkeypatch):
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'not-a-real-key')
    preview = reports.preliminary(cohort(10, 10, count=2), 'zhTraditional')
    assert preview['preliminary'] and not preview['ai'] and preview['sampleCount'] == 20
    assert len(preview['focus']) == 1 and not preview['plan'] and not preview['trends']
    assert all(not v['plan'] and len(v['focus']) <= 1 for v in preview['views'].values())
    assert not any(key.startswith('_') for key in preview)


@pytest.mark.parametrize(
    ('language', 'phrase'),
    [
        ('en', 'Check content words'),
        ('zh', '核对信息。'),
        ('zhTraditional', '核對資訊。'),
        ('ja', '内容を確認します。'),
        ('ko', '내용을 확인하세요.'),
    ],
)
def test_three_views_share_one_bounded_call_without_exposing_evidence(monkeypatch, language, phrase):
    calls = []

    def chat(key, system, user, **opts):
        calls.append((system, user, opts))
        return {
            'summary': phrase,
            'tips': [phrase],
            'notes': [{'key': f['key'], 'note': phrase} for f in json.loads(user)['focus']],
        }, {}

    monkeypatch.setattr(generator, '_chat', chat)
    result = reports.summarize(reports.aggregate(cohort(10, 10), 5), language, api_key='test')
    assert len(calls) == 1 and calls[0][2] == {'retries': 0, 'max_tokens': 850}
    assert 'fifteen percent' not in calls[0][1] and 'edition' not in calls[0][1]
    assert result['ai'] and result['summary'] == phrase
    assert all(f['note'] == phrase for f in result['focus'])
    assert {f['mode'] for f in result['focus']} == {'words', 'semantic'}
    assert all(view['summary'] and len(view['plan']) == 7 for view in result['views'].values())
    assert len({json.dumps(view['plan']) for view in result['views'].values()}) == 3


@pytest.mark.parametrize(
    ('text', 'expected'),
    [
        ('百分之十五', 'numbers'),
        ('never', 'negation'),
        ('しかし', 'contrast'),
        ('because', 'cause'),
        ('如果', 'condition'),
        ('누가', 'roles'),
        ('three weeks', 'time'),
        ('unrelated', 'other'),
        ('要点2', 'other'),
        ('if not', 'other'),
    ],
)
def test_legacy_labels_are_local_conservative_and_language_aware(text, expected):
    assert semantic_skills.point_category({'text': text, 'category': 'invented'}, 1) == expected
    if expected != 'other':
        assert semantic_skills.matches(text, expected)


def test_review_uses_single_explicit_call_and_checks_categories(monkeypatch):
    calls = []

    def mock_chat(key, system, user, **kwargs):
        calls.append((system, kwargs))
        return {
            'items': [
                {
                    'i': 0,
                    'feedback': 'test',
                    'main_idea': 3,
                    'details': 1,
                    'accuracy': 3,
                    'points': [
                        {'text': 'the main claim', 'category': 'invalid', 'status': 'covered'},
                        {'text': 'fifteen', 'category': 'numbers', 'cue': 'fifteen', 'status': 'missed'},
                        {'text': 'time', 'category': 'time', 'cue': 'tomorrow', 'status': 'missed'},
                    ],
                }
            ]
        }, {}

    monkeypatch.setattr(semantic, '_chat', mock_chat)
    item = {'i': 0, 'original': 'The price rose by fifteen percent.', 'retelling': 'The price rose.'}
    result, _ = semantic.score_retellings([item], 'en', 'en', api_key='test', review=True)
    assert calls[0][1] == {'retries': 0, 'max_tokens': 900}
    assert all(term in calls[0][0] for term in ('condition', 'roles', 'cause', 'contrast'))
    points = result[0]['points']
    assert points[0]['category'] == 'main_idea'
    assert points[1]['cue'] == 'fifteen' and points[1]['category'] == 'numbers'
    assert 'cue' not in points[2]
    with pytest.raises(generator.GenerationError):
        semantic.score_retellings([item, item], 'en', 'en', api_key='test', review=True)
    assert len(calls) == 1


@pytest.mark.parametrize(
    ('source', 'line', 'cue'),
    [
        ('en', 'The bus leaves unless it rains.', 'unless'),
        ('ja', '雨の場合はバスが出ません。', '場合'),
        ('ko', '만약 비가 오면 못 가요.', '만약'),
        ('zh', '如果下雨就不去了。', '如果'),
        ('de', 'Wenn es regnet, gehen wir nicht.', 'Wenn'),
        ('es', 'Si llueve, no vamos.', 'Si'),
        ('fr', "S'il pleut, on n'y va pas.", "S'il"),
    ],
)
@pytest.mark.parametrize('language', ['en', 'zh', 'zhTraditional', 'ko', 'ja'])
def test_new_and_reused_grades_support_all_source_and_explanation_pairs(monkeypatch, source, line, cue, language):
    def chat(key, system, user):
        assert semantic.VIDEO_LANGUAGES[source] in system and semantic.OUTPUT_LANGUAGES[language] in system
        assert json.loads(user)['items'][0]['points'] == ['main', 'condition']
        return {
            'items': [
                {
                    'i': 3,
                    'main_idea': 3,
                    'details': 3,
                    'accuracy': 1,
                    'feedback': 'test',
                    'points': [
                        {'status': 'covered', 'category': 'main_idea'},
                        {'status': 'missed', 'category': 'condition', 'cue': cue},
                    ],
                }
            ]
        }, {}

    monkeypatch.setattr(semantic, '_chat', chat)
    data = [{'i': 3, 'original': line, 'retelling': 'test', 'points': ['main', 'condition']}]
    result, _ = semantic.score_retellings(data, source, language, api_key='test')
    assert result[3]['points'][1] == {'text': 'condition', 'category': 'condition', 'cue': cue, 'status': 'missed'}
    assert result[3]['accuracy'] == 3 and result[3]['details'] < 3 and result[3]['score'] < 100


def test_malformed_grades_do_not_shift_indices_or_invent_cues(monkeypatch):
    monkeypatch.setattr(semantic, '_chat', lambda *_: ([], {}))
    with pytest.raises(generator.GenerationError):
        semantic.score_retellings([], 'en', 'zh', api_key='test')
    assert semantic._cue('not', 'a notable achievement') is None
    grade = {
        'main_idea': 3,
        'details': 3,
        'accuracy': 3,
        'feedback': 'test',
        'points': [{'text': 'invalid', 'status': 'no'}, {'text': 'main', 'status': 'covered'}],
    }
    assert semantic._result(grade) is None
    assert semantic._result({**grade, 'points': [{'text': 'test', 'status': 'missed'}]})['score'] == 0
