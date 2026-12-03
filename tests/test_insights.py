"""AI video insights: generation cleanup, access gating (/ai routes) and the batch job."""
import json
import time
from unittest import mock

import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from flask_restx import Api

from conftest import set_plan
from content.difficulty import transcript_hash
from insights import generator, repository
from insights.routes import ai_ns
from jobs import generate_insights
from payments import entitlements

CH, VID = 'ch1', 'vid1'
EMAIL = 'a@x'
ADMIN = 'admin@x'
TRANSCRIPT = [{'start': i, 'end': i + 1, 'transcript': f'Sentence number {i} about photosynthesis.'}
              for i in range(12)]
LIFETIME = {'name': 'Premium', 'expireTime': 99999999999999}
PAID = {'name': 'Premium', 'expireTime': int(time.time() * 1000) + 365 * 86400000}


def _overview(**kw):
    return {'summary_zh': '概要', 'topics': ['科学'], 'difficulty': {'cefr': 'B1', 'reason_zh': '一般'},
            'listening_tips_zh': ['注意连读'], **kw}


def _sentences(count=len(TRANSCRIPT)):
    return [{'translation_zh': f'第 {i} 句', 'words': [], 'note_zh': ''} for i in range(count)]


@pytest.fixture
def env(redis, resource_redis):
    flask_app = Flask(__name__)
    flask_app.config['JWT_SECRET_KEY'] = 'test-secret-key-with-enough-length!!'
    JWTManager(flask_app)
    Api(flask_app).add_namespace(ai_ns, path='/ai')
    redis.hset(f'user:{EMAIL}', mapping={'email': EMAIL, 'role': 'User'})
    redis.hset(f'user:{ADMIN}', mapping={'email': ADMIN, 'role': 'Admin'})
    resource_redis.hset(f'channel:{CH}', mapping={'id': CH, 'language': 'en'})
    resource_redis.hset(f'video:{CH}:{VID}', mapping={'video_id': VID, 'title': 'V', 'visibility': 'public',
                                                      'transcript': json.dumps(TRANSCRIPT)})
    with flask_app.app_context():
        user = {'Authorization': 'Bearer ' + create_access_token(identity=EMAIL)}
        admin = {'Authorization': 'Bearer ' + create_access_token(identity=ADMIN)}
    return flask_app.test_client(), user, admin


def _store(overview=None, sentences=None, transcript=None):
    repository.save_insight(CH, VID, transcript_hash(json.dumps(transcript or TRANSCRIPT)), 'en', 'deepseek-flash',
                            overview or _overview(), sentences or _sentences(), {'prompt_tokens': 1})


# Generation cleanup

def test_candidates_skip_common_words_names_and_fragments():
    assert generator.en_candidates("Those muscles would compare to Georgie's babble, um, raffe.") == [
        'muscles', 'babble']


def test_cleanup_drops_duplicate_fragment_and_filler_words():
    items = [{'i': 0, 'translation_zh': '一', 'words': [
                 {'word': 'photosynthesis', 'lemma': 'photosynthesis', 'meaning_zh': '光合作用'},
                 {'word': 'raffe', 'lemma': 'raffe', 'meaning_zh': '半截词'},
                 {'word': 'um', 'lemma': 'um', 'meaning_zh': '语气词'},
                 {'word': 'Photosynthesis', 'lemma': 'photosynthesis', 'meaning_zh': '重复'},
                 {'word': 'nothing'}], 'note_zh': ' 注意 '},
             {'i': 2, 'translation_zh': '三', 'words': []}]
    cleaned = generator._clean_sentences(items, 3, 'en')
    assert [w['word'] for w in cleaned[0]['words']] == ['photosynthesis']
    assert cleaned[0]['note_zh'] == '注意'
    assert cleaned[1] is None and cleaned[2]['translation_zh'] == '三'


def test_overview_keeps_only_examples_that_are_real_lines():
    overview = _overview(key_vocabulary=[
        {'word': 'photosynthesis', 'meaning_zh': '光合作用', 'example': 'Sentence number 3 about photosynthesis.'},
        {'word': 'invented', 'meaning_zh': '编的', 'example': 'A line that never appeared.'},
        {'word': 'no meaning'}])
    cleaned = generator._clean_overview(overview, [t['transcript'] for t in TRANSCRIPT])
    assert [(v['word'], bool(v['example'])) for v in cleaned['key_vocabulary']] == [
        ('photosynthesis', True), ('invented', False)]


def test_generate_sends_candidates_and_merges_batches(monkeypatch):
    calls = []

    def fake_chat(api_key, system, user):
        calls.append((system, user))
        if system is generator.EN_OVERVIEW_PROMPT:
            return _overview(), {'prompt_tokens': 10, 'completion_tokens': 5}
        start = json.loads(user)['sentences'][0]['i']
        return ({'items': [{'i': i, 'translation_zh': f'第 {i} 句', 'words': [], 'note_zh': ''}
                           for i in range(start, min(start + generator.BATCH, len(TRANSCRIPT)))]},
                {'prompt_tokens': 20, 'completion_tokens': 30})

    monkeypatch.setattr(generator, '_chat', fake_chat)
    result = generator.generate('V', TRANSCRIPT, 'en', api_key='k')
    assert len(result['sentences']) == len(TRANSCRIPT) and all(result['sentences'])
    assert result['usage'] == {'prompt_tokens': 50, 'completion_tokens': 65, 'prompt_cache_hit_tokens': 0}
    # Batches run in parallel, so order them by their first sentence
    batch_bodies = sorted((json.loads(user) for system, user in calls if system is generator.EN_SENTENCE_PROMPT),
                          key=lambda body: body['sentences'][0]['i'])
    assert len(batch_bodies) == 2
    assert batch_bodies[0]['sentences'][0]['candidates'] == ['photosynthesis']
    assert batch_bodies[1]['context'][:2] == [t['transcript'] for t in TRANSCRIPT[8:10]]


def test_generate_rejects_unsupported_languages():
    with pytest.raises(generator.GenerationError):
        generator.generate('V', TRANSCRIPT, 'ko', api_key='k')


# Access gating

def test_nothing_generated_yet(env):
    client, user, _ = env
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json == {'status': 'unavailable'}
    assert client.get(f'/ai/insights/{CH}/nope', headers=user).status_code == 404


def test_edited_transcript_makes_the_stored_insight_unavailable(env, resource_redis):
    client, user, _ = env
    _store()
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json['status'] == 'ready'
    resource_redis.hset(f'video:{CH}:{VID}', 'transcript', json.dumps(TRANSCRIPT[:5]))
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json == {'status': 'unavailable'}


def test_paid_membership_sees_everything(env):
    client, user, _ = env
    set_plan(PAID, EMAIL)
    _store()
    body = client.get(f'/ai/insights/{CH}/{VID}', headers=user).json
    assert body['access'] == {'full': True, 'overview': {'allowed': True, 'used': 0, 'limit': -1},
                              'sentenceLimit': -1}
    assert body['overview']['summary_zh'] == '概要' and all(body['sentences'])
    assert client.get('/ai/access', headers=user).json['source'] == 'membership'


def test_lifetime_member_gets_the_trial_until_they_buy_the_ai_pack(env):
    client, user, _ = env
    set_plan(LIFETIME, EMAIL)
    _store()
    body = client.get(f'/ai/insights/{CH}/{VID}', headers=user).json
    assert body['access']['full'] is False
    assert body['overview'] is None
    assert [bool(s) for s in body['sentences']][:4] == [True, True, True, False]
    assert len(body['sentences']) == len(TRANSCRIPT)
    assert client.get('/ai/access', headers=user).json['source'] is None

    entitlements.grant_ai(EMAIL, 30, 'zpay_order', order_id='O1')
    body = client.get(f'/ai/insights/{CH}/{VID}', headers=user).json
    assert body['access']['full'] and body['overview']['summary_zh'] == '概要' and all(body['sentences'])
    access = client.get('/ai/access', headers=user).json
    assert access['source'] == 'ai_pack' and access['aiPackExpireTime'] > 0


def test_admins_have_full_access(env):
    client, _, admin = env
    _store()
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=admin).json['access']['full'] is True
    assert client.get('/ai/access', headers=admin).json['source'] == 'admin'


def test_trial_unlocks_a_limited_number_of_overviews(env, resource_redis):
    client, user, _ = env
    _store()
    for i in range(entitlements.TRIAL_OVERVIEW_VIDEOS + 1):
        resource_redis.hset(f'video:{CH}:v{i}', mapping={'video_id': f'v{i}', 'title': 'V', 'visibility': 'public',
                                                         'transcript': json.dumps(TRANSCRIPT)})
        repository.save_insight(CH, f'v{i}', transcript_hash(json.dumps(TRANSCRIPT)), 'en', 'm',
                                _overview(), _sentences(), {})

    for i in range(entitlements.TRIAL_OVERVIEW_VIDEOS):
        resp = client.post(f'/ai/insights/{CH}/v{i}/unlock-overview', headers=user)
        assert resp.status_code == 200, resp.json
        assert resp.json['overview']['summary_zh'] == '概要'
        # Reopening an unlocked video is free
        assert client.get(f'/ai/insights/{CH}/v{i}', headers=user).json['overview'] is not None

    last = entitlements.TRIAL_OVERVIEW_VIDEOS
    resp = client.post(f'/ai/insights/{CH}/v{last}/unlock-overview', headers=user)
    assert resp.status_code == 403 and resp.json['overview'] is None
    assert resp.json['access']['overview'] == {'allowed': False, 'used': entitlements.TRIAL_OVERVIEW_VIDEOS,
                                               'limit': entitlements.TRIAL_OVERVIEW_VIDEOS}
    # Reading a locked video never spends a trial
    assert client.get(f'/ai/insights/{CH}/v{last}', headers=user).json['access']['overview']['used'] == \
        entitlements.TRIAL_OVERVIEW_VIDEOS


# Glossary

def _store_words(video_id, words_per_sentence):
    sentences = [{'translation_zh': '句', 'words': words, 'note_zh': ''} for words in words_per_sentence]
    repository.save_insight(CH, video_id, 'h', 'en', 'm', _overview(), sentences + [None], {})


def _word(word, lemma, meaning):
    return {'word': word, 'lemma': lemma, 'pos': 'v.', 'ipa': '/x/', 'meaning_zh': meaning}


def test_glossary_explains_notebook_words_from_analyzed_videos(env):
    client, user, _ = env
    set_plan(PAID, EMAIL)
    _store_words('g1', [[_word('Squandered', 'squander', '浪费')], [_word('squander', 'squander', '挥霍')],
                        [_word('squandering', 'squander', '浪费')]])
    _store_words('g2', [[_word('frugal', 'frugal', '节俭的')], 'not a list'])
    body = client.post('/ai/glossary', json={'words': ['squander', 'Squandered,', 'squandering', 'frugal', 'unknown']},
                       headers=user).json
    assert body['access'] == {'full': True, 'wordLimit': -1}
    # The exact form wins over other forms of the same lemma
    assert body['entries']['squander']['meaning_zh'] == '挥霍'
    assert body['entries']['Squandered,'] == {'lemma': 'squander', 'pos': 'v.', 'ipa': '/x/', 'meaning_zh': '浪费'}
    assert body['entries']['frugal']['meaning_zh'] == '节俭的'
    assert 'unknown' not in body['entries'] and body['locked'] == []


def test_glossary_trial_explains_the_first_words_only(env):
    client, user, _ = env
    _store_words('g1', [[_word(w, w, w + '的意思')] for w in ('alpha', 'beta', 'gamma', 'delta')])
    body = client.post('/ai/glossary', json={'words': ['zzz', 'alpha', 'beta', 'gamma', 'delta']}, headers=user).json
    assert body['access'] == {'full': False, 'wordLimit': entitlements.TRIAL_GLOSSARY_WORDS}
    assert list(body['entries']) == ['alpha', 'beta', 'gamma'] and body['locked'] == ['delta']
    assert client.post('/ai/glossary', json={'words': 'alpha'}, headers=user).status_code == 400
    assert client.post('/ai/glossary', json={'words': []}, headers=user).json['entries'] == {}


# Batch job

def test_job_skips_generated_videos_and_regenerates_after_an_edit(env, resource_redis, monkeypatch):
    generated = []

    def fake_generate(title, transcript, language):
        generated.append((title, len(transcript), language))
        return {'overview': _overview(), 'sentences': _sentences(len(transcript)), 'usage': {}, 'model': 'm'}

    monkeypatch.setattr(generate_insights.generator, 'generate', fake_generate)
    resource_redis.hset(f'video:{CH}:hidden1', mapping={'video_id': 'hidden1', 'title': 'H', 'visibility': 'private',
                                                        'transcript': json.dumps(TRANSCRIPT)})
    resource_redis.hset(f'video:{CH}:short1', mapping={'video_id': 'short1', 'title': 'S', 'visibility': 'public',
                                                       'transcript': json.dumps(TRANSCRIPT[:3])})

    assert generate_insights.main([]) == 0
    assert generated == [('V', len(TRANSCRIPT), 'en')]

    assert generate_insights.main([]) == 0 and len(generated) == 1

    resource_redis.hset(f'video:{CH}:{VID}', 'transcript', json.dumps(TRANSCRIPT[:11]))
    assert generate_insights.main([]) == 0
    assert generated[-1] == ('V', 11, 'en')

    assert generate_insights.main(['--visibility', 'all']) == 0
    assert generated[-1] == ('H', len(TRANSCRIPT), 'en')


def test_job_dry_run_writes_nothing(env, monkeypatch):
    monkeypatch.setattr(generate_insights.generator, 'generate',
                        mock.Mock(side_effect=AssertionError("must not generate")))
    assert generate_insights.main(['--dry-run']) == 0
    assert repository.get_insight(CH, VID) is None
