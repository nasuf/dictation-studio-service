"""Public behavior of the guide and the contextual notebook, with no network model or real user data."""
import json

import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from flask_restx import Api

import users.routes  # noqa: F401  registers notebook routes
from content.difficulty import transcript_hash
from content.transcript_versions import publish
from insights import generator, guide, repository, service
from insights.routes import ai_ns
from payments import entitlements
from users.namespace import user_ns

EMAIL = 'guide@example.test'
CH = 'ch'
VID = 'rivers'
ROWS = [{'transcript': 'On the bank, we watched the river flow.', 'start': 1.25, 'end': 4.75},
        {'transcript': 'We need to figure out the way home.', 'start': 5, 'end': 9},
        {'transcript': 'The bank closes at five this afternoon.', 'start': 10, 'end': 13},
        {'transcript': 'The bridge across the river is open today.', 'start': 14, 'end': 18}]
RAW = json.dumps(ROWS)
VERSION = transcript_hash(RAW)


def _seed(resource, video, rows, meanings, vocabulary=None, language='en', output='zh', visibility='public'):
    raw = json.dumps(rows)
    resource.hset(f'channel:{CH}', 'language', language)
    resource.hset(f'video:{CH}:{video}', mapping={'visibility': visibility, 'title': video, 'transcript': raw})
    sentences = [{'words': [{'word': 'bank', 'meaning': meaning}] if meaning else [],
                  'translation': '翻译', 'note': ''} for meaning in meanings]
    repository.save_insight(CH, video, transcript_hash(raw), language, 'cached',
                            {'summary': '概要', 'key_vocabulary': vocabulary or []}, sentences, {}, output)


@pytest.fixture
def env(redis, resource_redis, monkeypatch):
    def no_generation(*args, **kwargs):
        pytest.fail("An existing guide, notebook save, or glossary lookup must never generate")

    monkeypatch.setattr(service, '_spawn', no_generation)
    app = Flask(__name__)
    app.config['JWT_SECRET_KEY'] = 'test-secret-key-with-enough-length'
    JWTManager(app)
    api = Api(app)
    api.add_namespace(ai_ns, path='/ai')
    api.add_namespace(user_ns, path='/user')
    _seed(resource_redis, VID, ROWS, ['河岸', '', '银行', ''],
          vocabulary=[{'word': 'figure out', 'meaning': '弄清楚', 'example': ROWS[1]['transcript']}])
    headers = []
    with app.app_context():
        for email in (EMAIL, 'another@example.test'):
            redis.hset(f'user:{email}', mapping={'email': email, 'language': 'zh', 'role': 'User'})
            entitlements.grant_ai(email, 30, 'waffo_order', order_id=email)
            headers.append({'Authorization': 'Bearer ' + create_access_token(identity=email)})
    return app.test_client(), *headers


def _save(client, headers, word='bank', index=0, version=VERSION, typed='On the back, we watched the river.'):
    return client.post('/user/missed-words', headers=headers, json={
        'words': [word], 'context': {'channelId': CH, 'videoId': VID, 'transcriptVersion': version,
                                     'items': [{'word': word, 'index': index, 'typed': typed}]}})


def _lookup(client, headers, words=('bank',)):
    return client.post('/ai/glossary', headers=headers,
                       json={'words': list(words), 'includeContexts': True}).json


def test_guides_reuse_old_rows_and_ground_metrics(env, resource_redis):
    client, user, _ = env
    response = client.get(f'/ai/insights/{CH}/{VID}', headers=user).json
    assert response['overview']['metrics']['from_audio'] is False
    assert response['overview']['checks'] == [
        {'focus': 'cloze', 'index': 1, 'quote': 'figure out', 'answer': '弄清楚',
         'start': 5, 'end': 9, 'example': ROWS[1]['transcript']}]
    assert response['sentences'][0]['chunks'] == ['On the bank,', 'we watched the river flow.']
    resource_redis.hset(f'video:{CH}:{VID}', 'audio_metrics', json.dumps({'wpm': 182, 'clarity': 0.98}))
    metrics = client.get(f'/ai/insights/{CH}/{VID}', headers=user).json['overview']['metrics']
    assert metrics['wpm'] == 182 and metrics['from_audio'] is True
    assert 'metrics' not in guide.enrich({}, ROWS, {'transcript': RAW}, 'ja', [])


def test_filtered_model_fields_are_anchored_to_real_subtitles():
    lines = ['We can figure out why.', '今日はいい天気です。']
    result = generator._clean_overview({
        'summary': '测试',
        'key_vocabulary': [
            {'word': 'currency', 'meaning': '货币', 'example': lines[0]},
            {'word': 'fig', 'meaning': '无花果', 'index': 0},
            {'word': '天気', 'meaning': '天气', 'index': 1},
            {'word': 'figure out', 'meaning': '弄懂', 'index': 0}],
        'checks': [
            {'index': 0, 'quote': 'figure out', 'question': '怎么做？', 'answer': '弄清原因', 'focus': 'cause'},
            {'index': 1, 'quote': 'rainy', 'question': '天气？', 'answer': '雨天'},
            {'index': -1, 'quote': '天気', 'question': '天气？', 'answer': '天气好'}],
    }, lines)
    assert [v['word'] for v in result['key_vocabulary']] == ['天気', 'figure out']
    assert [v['quote'] for v in result['checks']] == ['figure out']
    assert 'chunks' not in guide.sentence_extras({'chunks': ['We can', 'invent words.']}, lines[0])
    assert guide.occurrence('They can’t stop.', "can't") == 'can’t'
    assert not guide.occurrence('today', 'day')


def test_sentences_preserve_polysemy_and_drop_unsupported_tips():
    items = [{'i': i, 'translation': '翻译',
              'words': [{'word': 'bank', 'meaning': meaning, 'collocation': 'the bank', 'contrast': '对比'},
                        {'word': 'currency', 'meaning': '货币'}],
              'listening': {'quote': 'never said', 'tip': '错误'}, 'expression': {'quote': 'bank', 'tip': '意思'}}
             for i, meaning in enumerate(['河岸', '银行'])]
    lines = [ROWS[0]['transcript'], ROWS[2]['transcript']]
    first, second = generator._clean_sentences(items, len(items), 'en', lines)
    assert first['words'] == [{'word': 'bank', 'meaning': '河岸', 'collocation': 'the bank', 'contrast': '对比'}]
    assert second['words'][0]['meaning'] == '银行'
    assert 'listening' not in first and first['expression']['quote'] == 'bank'


@pytest.mark.parametrize(('language', 'prompt'), [('ja', 'Japanese'), ('ko', 'Korean')])
def test_new_explanation_languages_use_edition_cache(env, redis, resource_redis, language, prompt):
    client, user, _ = env
    redis.hset(f'user:{EMAIL}', 'explanation_language', language)
    _seed(resource_redis, VID, ROWS, ['test', '', '', ''], output=language)
    result = client.get(f'/ai/insights/{CH}/{VID}', headers=user).json
    assert result['outputLanguage'] == language
    assert all(f'answers in {prompt}' in p for p in generator.PROMPTS['en', language])


def test_saved_meaning_wins_with_cross_video_examples_and_private_answers(env, resource_redis):
    client, user, other = env
    _seed(resource_redis, 'money', [ROWS[2]], ['银行'])
    _seed(resource_redis, 'hidden', [ROWS[2]], ['私人'], visibility='private')
    assert _save(client, user).status_code == 200
    assert _save(client, user, typed='my revised answer').status_code == 200
    result = _lookup(client, user)
    assert result['entries']['bank']['meaning'] == '河岸'
    saved, extra = result['contexts']['bank']
    assert saved['typed'] == 'my revised answer' and saved['videoId'] == VID and saved['saved']
    assert (saved['start'], saved['end']) == (1.25, 4.75)
    assert extra['videoId'] == 'money' and extra['meaning'] == '银行' and 'typed' not in extra
    assert all('typed' not in s for s in _lookup(client, other)['contexts']['bank'])
    assert client.delete('/user/missed-words', headers=user, json={'words': ['bank']}).status_code == 200
    assert not repository.saved_word_contexts(EMAIL, ['bank'], 'zh')


def test_notebook_overview_phrase_and_changed_edition(env, resource_redis):
    client, user, _ = env
    assert _save(client, user, 'figure out', 1).status_code == 200
    assert _lookup(client, user, ['figure out'])['entries']['figure out']['meaning'] == '弄清楚'
    # A bound learner keeps the source after publication. Do not match the same index in a new edition.
    client.get(f'/ai/insights/{CH}/{VID}', headers=user)
    publish(CH, VID, json.dumps(ROWS[::-1]), previous=RAW, source='test')
    source = _lookup(client, user, ['figure out'])['contexts']['figure out'][0]
    assert source['example'] == ROWS[1]['transcript'] and source['transcriptVersion'] == VERSION


def test_notebook_rejects_wrong_sentence_edition_or_source(env, resource_redis):
    client, user, _ = env
    assert _save(client, user, version='wrong').status_code == 409
    assert _save(client, user, index=-1).status_code == 400
    assert _save(client, user, index=1).status_code == 400
    assert _save(client, user, word='ban').status_code == 400
    resource_redis.hset(f'video:{CH}:{VID}', 'visibility', 'private')
    assert _save(client, user).status_code == 404
    assert not repository.saved_word_contexts(EMAIL, ['bank'], 'zh')


def test_trial_never_returns_paid_contexts(env, monkeypatch):
    client, user, _ = env
    assert _save(client, user).status_code == 200
    monkeypatch.setattr(entitlements, 'has_ai', lambda _: False)
    result = _lookup(client, user)
    assert not result['access']['full'] and 'contexts' not in result
    assert client.post('/ai/glossary', headers=user, json=['bad body']).status_code == 400


@pytest.mark.parametrize('output', ['zh', 'zhTraditional', 'en', 'ja', 'ko'])
def test_unspaced_japanese_saved_under_video_language(env, redis, resource_redis, output):
    client, user, _ = env
    redis.hset(f'user:{EMAIL}', 'explanation_language', output)
    rows = [{'start': 0, 'end': 3, 'transcript': '今日はいい天気ですね。'}]
    _seed(resource_redis, 'japan', rows, [''], language='ja', output=service.output_language(output),
          vocabulary=[{'word': '天気', 'meaning': '天气', 'index': 0}])
    result = client.get(f'/ai/insights/{CH}/japan', headers=user).json
    assert result['language'] == 'ja' and 'metrics' not in result['overview']
    context = {'channelId': CH, 'videoId': 'japan', 'transcriptVersion': result['transcriptVersion'],
               'items': [{'word': '天気', 'index': 0, 'typed': '今日はいい天气ですね。'}]}
    saved = client.post('/user/missed-words', headers=user, json={'words': ['天気'], 'context': context})
    assert saved.json['structured_missed_words'] == {'ja': ['天気']}
    meaning = _lookup(client, user, ['天気'])
    example = meaning['contexts']['天気'][0]
    assert example['example'] == rows[0]['transcript'] and example['typed'] == '今日はいい天气ですね。'
    if output == 'zhTraditional':
        assert example['meaning'] == '天氣'


def test_unsupported_video_language_never_uses_english_prompt(env, resource_redis):
    client, user, _ = env
    resource_redis.hset(f'channel:{CH}', 'language', 'pt')
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json == {'status': 'unavailable'}


def test_batch_cost_and_indices_do_not_cross_boundaries(monkeypatch):
    calls = []

    def chat(api_key, system, payload):
        body = json.loads(payload)
        calls.append(body)
        if 'lines' in body:
            return {'summary': '概要'}, {'prompt_tokens': 1}
        rows = [{'i': item['i'], 'translation': '正しい'} for item in body['sentences']]
        if rows[0]['i']:
            rows.append({'i': 0, 'translation': '上書き'})
        return {'items': rows}, {'prompt_tokens': 1}

    monkeypatch.setattr(generator, '_chat', chat)
    result = generator.generate('Sample', ROWS * 3, 'en', 'ja', api_key='fake')
    assert len(calls) == 3 and result['usage']['prompt_tokens'] == 3
    assert len(result['sentences']) == 12
    assert all(item['translation'] == '正しい' for item in result['sentences'])
