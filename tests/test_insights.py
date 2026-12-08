"""AI video insights: generation cleanup, on-demand generation, access gating (/ai routes) and the batch job."""
import json
import time
from unittest import mock

import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from flask_restx import Api

from conftest import set_plan
from content.difficulty import transcript_hash
from insights import generator, repository, service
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
    return {'summary': '概要', 'topics': ['科学'], 'difficulty': {'cefr': 'B1', 'reason': '一般'},
            'listening_tips': ['注意连读'], **kw}


def _sentences(count=len(TRANSCRIPT)):
    return [{'translation': f'第 {i} 句', 'words': [], 'note': ''} for i in range(count)]


@pytest.fixture
def generated(monkeypatch):
    """Generation runs inline with a fake model; returns the (title, sentence count, language, output) calls."""
    calls = []

    def fake_generate(title, transcript, language, output_language='zh', api_key=None, on_progress=None):
        calls.append((title, len(transcript), language, output_language))
        if on_progress:
            on_progress(None, [None] * len(transcript))
        return {'overview': _overview(), 'sentences': _sentences(len(transcript)), 'usage': {'prompt_tokens': 1},
                'model': 'm'}

    monkeypatch.setattr(service.generator, 'generate', fake_generate)
    monkeypatch.setattr(service, '_spawn', lambda work: work())
    return calls


@pytest.fixture
def env(redis, resource_redis, generated):
    flask_app = Flask(__name__)
    flask_app.config['JWT_SECRET_KEY'] = 'test-secret-key-with-enough-length!!'
    JWTManager(flask_app)
    Api(flask_app).add_namespace(ai_ns, path='/ai')
    # Chinese interface, so they read Chinese explanations
    redis.hset(f'user:{EMAIL}', mapping={'email': EMAIL, 'role': 'User', 'language': 'zh'})
    redis.hset(f'user:{ADMIN}', mapping={'email': ADMIN, 'role': 'Admin', 'language': 'zh'})
    resource_redis.hset(f'channel:{CH}', mapping={'id': CH, 'language': 'en'})
    resource_redis.hset(f'video:{CH}:{VID}', mapping={'video_id': VID, 'title': 'V', 'visibility': 'public',
                                                      'transcript': json.dumps(TRANSCRIPT)})
    with flask_app.app_context():
        user = {'Authorization': 'Bearer ' + create_access_token(identity=EMAIL)}
        admin = {'Authorization': 'Bearer ' + create_access_token(identity=ADMIN)}
    return flask_app.test_client(), user, admin


def _store(overview=None, sentences=None, transcript=None, output_language='zh'):
    repository.save_insight(CH, VID, transcript_hash(json.dumps(transcript or TRANSCRIPT)), 'en', 'deepseek-flash',
                            overview or _overview(), sentences or _sentences(), {'prompt_tokens': 1},
                            output_language)


# Generation cleanup

def test_candidates_skip_common_words_names_and_fragments():
    assert generator.en_candidates("Those muscles would compare to Georgie's babble, um, raffe.") == [
        'muscles', 'babble']


def test_cleanup_drops_duplicate_fragment_and_filler_words():
    items = [{'i': 0, 'translation': '一', 'words': [
                 {'word': 'photosynthesis', 'lemma': 'photosynthesis', 'meaning': '光合作用'},
                 {'word': 'raffe', 'lemma': 'raffe', 'meaning': '半截词'},
                 {'word': 'um', 'lemma': 'um', 'meaning': '语气词'},
                 {'word': 'Photosynthesis', 'lemma': 'photosynthesis', 'meaning': '重复'},
                 {'word': 'nothing'}], 'note': ' 注意 '},
             {'i': 2, 'translation': '三', 'words': []}]
    cleaned = generator._clean_sentences(items, 3, 'en')
    assert [w['word'] for w in cleaned[0]['words']] == ['photosynthesis']
    assert cleaned[0]['note'] == '注意'
    assert cleaned[1] is None and cleaned[2]['translation'] == '三'


def test_overview_keeps_only_examples_that_are_real_lines():
    overview = _overview(key_vocabulary=[
        {'word': 'photosynthesis', 'meaning': '光合作用', 'example': 'Sentence number 3 about photosynthesis.'},
        {'word': 'invented', 'meaning': '编的', 'example': 'A line that never appeared.'},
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
        return ({'items': [{'i': i, 'translation': f'第 {i} 句', 'words': [], 'note': ''}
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


def test_chat_turns_thinking_off(monkeypatch):
    sent = []

    class Response:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {'choices': [{'message': {'content': '{"ok": true}'}}], 'usage': {'completion_tokens': 3}}

    monkeypatch.setattr(generator.requests, 'post', lambda url, **kw: sent.append(kw['json']) or Response())
    assert generator._chat('k', 'system', 'user') == ({'ok': True}, {'completion_tokens': 3})
    assert sent[0]['thinking'] == {'type': 'disabled'}


def test_generate_rejects_unsupported_languages():
    with pytest.raises(generator.GenerationError):
        generator.generate('V', TRANSCRIPT, 'ko', api_key='k')


# Access gating

def test_first_view_generates_and_later_views_share_it(env, generated):
    client, user, _ = env
    body = client.get(f'/ai/insights/{CH}/{VID}', headers=user).json
    assert body['status'] == 'ready' and body['outputLanguage'] == 'zh'
    assert generated == [('V', len(TRANSCRIPT), 'en', 'zh')]
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json['status'] == 'ready'
    assert len(generated) == 1
    assert client.get(f'/ai/insights/{CH}/nope', headers=user).status_code == 404


def _read_in(redis, explanation_language):
    redis.hset(f'user:{EMAIL}', 'explanation_language', explanation_language)
    redis.hset(f'user:{ADMIN}', 'explanation_language', explanation_language)


def test_each_explanation_language_is_generated_once(env, generated, redis):
    client, user, _ = env
    _store()
    _read_in(redis, 'en')
    body = client.get(f'/ai/insights/{CH}/{VID}', headers=user).json
    assert body['status'] == 'ready' and body['outputLanguage'] == 'en'
    assert generated == [('V', len(TRANSCRIPT), 'en', 'en')]
    # Chinese was already there, and Traditional Chinese is converted from it
    _read_in(redis, 'zh')
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json['outputLanguage'] == 'zh'
    _read_in(redis, 'zhTraditional')
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json['outputLanguage'] == 'zh'
    assert len(generated) == 1


def test_explanation_language_ignores_the_interface_language(env, generated, redis):
    client, user, _ = env
    _store()
    # Without a pick it follows the saved interface language; ?lang= no longer matters
    redis.hset(f'user:{EMAIL}', 'language', 'zh')
    assert client.get(f'/ai/insights/{CH}/{VID}?lang=en', headers=user).json['outputLanguage'] == 'zh'
    redis.hset(f'user:{EMAIL}', 'language', 'ja')
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json['outputLanguage'] == 'en'
    _read_in(redis, 'zh')
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json['outputLanguage'] == 'zh'


def test_traditional_chinese_converts_explanations_only(env, redis):
    client, _, admin = env
    _read_in(redis, 'zhTraditional')
    _store(overview=_overview(summary='这个视频讲的是光合作用', key_vocabulary=[
               {'word': 'photosynthesis', 'meaning': '光合作用的过程', 'example': ''}]),
           sentences=[{'translation': '这是第一句', 'words': [{'word': '后', 'lemma': '后', 'meaning': '后面'}],
                       'note': '注意连读'}] + _sentences(len(TRANSCRIPT) - 1))
    body = client.get(f'/ai/insights/{CH}/{VID}', headers=admin).json
    assert body['overview']['summary'] == '這個視頻講的是光合作用'
    assert body['overview']['key_vocabulary'][0] == {'word': 'photosynthesis', 'meaning': '光合作用的過程', 'example': ''}
    first = body['sentences'][0]
    assert first['translation'] == '這是第一句' and first['note'] == '注意連讀'
    # Quoted words stay as they are in the video
    assert first['words'][0] == {'word': '后', 'lemma': '后', 'meaning': '後面'}


def test_a_running_generation_is_shared_not_started_again(env, generated, monkeypatch):
    client, user, _ = env
    pending = []
    monkeypatch.setattr(service, '_spawn', pending.append)
    first = client.get(f'/ai/insights/{CH}/{VID}', headers=user).json
    assert first['status'] == 'generating' and first['sentences'] == []
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json['status'] == 'generating'
    assert len(pending) == 1
    pending[0]()
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json['status'] == 'ready'
    assert len(generated) == 1


def test_generation_shows_partial_results(env, monkeypatch):
    client, user, _ = env

    def partial(title, transcript, language, output_language='zh', api_key=None, on_progress=None):
        on_progress(_overview(), _sentences(4) + [None] * (len(transcript) - 4))
        body = client.get(f'/ai/insights/{CH}/{VID}', headers=user).json
        assert body['status'] == 'generating' and body['overview'] is None
        assert [bool(s) for s in body['sentences']][:5] == [True, True, True, False, False]
        raise generator.GenerationError("boom")

    monkeypatch.setattr(service.generator, 'generate', partial)
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json == {'status': 'failed'}


def test_stalled_or_failed_generation_is_retried_later(env, generated, pg, monkeypatch):
    client, user, _ = env
    monkeypatch.setattr(service, '_spawn', lambda work: None)
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json['status'] == 'generating'
    pg.execute("update ai.video_insights set updated_at = now() - interval '11 minutes'")
    monkeypatch.setattr(service, '_spawn', lambda work: work())
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json['status'] == 'ready'
    assert len(generated) == 1

    pg.execute("update ai.video_insights set status = 'failed'")
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json == {'status': 'failed'}
    pg.execute("update ai.video_insights set updated_at = now() - interval '11 minutes'")
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json['status'] == 'ready'
    assert len(generated) == 2


def test_a_stale_generation_cannot_overwrite_its_successor(env):
    current = transcript_hash(json.dumps(TRANSCRIPT))
    old = repository.claim_generation(CH, VID, 'zh', current, 'en')
    assert repository.claim_generation(CH, VID, 'zh', current, 'en') is None
    with repository.db.connection() as conn:
        conn.execute("update ai.video_insights set updated_at = now() - interval '11 minutes'")
    new = repository.claim_generation(CH, VID, 'zh', current, 'en')
    assert new is not None and new != old
    repository.finish_generation(CH, VID, 'zh', old, 'm', _overview(summary='old'), _sentences(), {})
    assert repository.get_insight(CH, VID, 'zh')['status'] == 'generating'
    repository.finish_generation(CH, VID, 'zh', new, 'm', _overview(summary='new'), _sentences(), {})
    assert repository.get_insight(CH, VID, 'zh')['overview']['summary'] == 'new'


def test_edited_transcript_is_generated_again(env, generated, resource_redis):
    client, user, _ = env
    _store()
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json['status'] == 'ready'
    assert generated == []
    resource_redis.hset(f'video:{CH}:{VID}', 'transcript', json.dumps(TRANSCRIPT[:11]))
    body = client.get(f'/ai/insights/{CH}/{VID}', headers=user).json
    assert body['status'] == 'ready' and len(body['sentences']) == 11
    assert generated == [('V', 11, 'en', 'zh')]


def test_private_videos_generate_for_admins_only(env, generated, resource_redis):
    client, user, admin = env
    resource_redis.hset(f'video:{CH}:{VID}', 'visibility', 'private')
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json == {'status': 'unavailable'}
    assert generated == []
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=admin).json['status'] == 'ready'
    # Once generated, it is shown as usual
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json['status'] == 'ready'


def test_unsupported_channel_language_generates_nothing(env, generated, resource_redis):
    client, user, _ = env
    resource_redis.hset(f'channel:{CH}', 'language', 'ko')
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json == {'status': 'unavailable'}
    assert generated == []


def test_hourly_cap_stops_new_generations(env, generated, resource_redis, monkeypatch):
    client, user, _ = env
    monkeypatch.setattr(service, 'GENERATIONS_PER_HOUR', 1)
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json['status'] == 'ready'
    resource_redis.hset(f'video:{CH}:v2', mapping={'video_id': 'v2', 'title': 'V2', 'visibility': 'public',
                                                   'transcript': json.dumps(TRANSCRIPT)})
    assert client.get(f'/ai/insights/{CH}/v2', headers=user).json == {'status': 'unavailable'}
    assert len(generated) == 1


def test_paid_membership_sees_everything(env):
    client, user, _ = env
    set_plan(PAID, EMAIL)
    _store()
    body = client.get(f'/ai/insights/{CH}/{VID}', headers=user).json
    assert body['access'] == {'full': True, 'overview': {'allowed': True, 'used': 0, 'limit': -1},
                              'sentenceLimit': -1}
    assert body['overview']['summary'] == '概要' and all(body['sentences'])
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
    assert body['access']['full'] and body['overview']['summary'] == '概要' and all(body['sentences'])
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
        assert resp.json['overview']['summary'] == '概要'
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

def _store_words(video_id, words_per_sentence, output_language='zh'):
    sentences = [{'translation': '句', 'words': words, 'note': ''} for words in words_per_sentence]
    repository.save_insight(CH, video_id, 'h', 'en', 'm', _overview(), sentences + [None], {}, output_language)


def _word(word, lemma, meaning):
    return {'word': word, 'lemma': lemma, 'pos': 'v.', 'ipa': '/x/', 'meaning': meaning}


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
    assert body['entries']['squander']['meaning'] == '挥霍'
    assert body['entries']['Squandered,'] == {'lemma': 'squander', 'pos': 'v.', 'ipa': '/x/', 'meaning': '浪费'}
    assert body['entries']['frugal']['meaning'] == '节俭的'
    assert 'unknown' not in body['entries'] and body['locked'] == []


def test_glossary_trial_explains_the_first_words_only(env):
    client, user, _ = env
    _store_words('g1', [[_word(w, w, w + '的意思')] for w in ('alpha', 'beta', 'gamma', 'delta')])
    body = client.post('/ai/glossary', json={'words': ['zzz', 'alpha', 'beta', 'gamma', 'delta']}, headers=user).json
    assert body['access'] == {'full': False, 'wordLimit': entitlements.TRIAL_GLOSSARY_WORDS}
    assert list(body['entries']) == ['alpha', 'beta', 'gamma'] and body['locked'] == ['delta']
    assert client.post('/ai/glossary', json={'words': 'alpha'}, headers=user).status_code == 400
    assert client.post('/ai/glossary', json={'words': []}, headers=user).json['entries'] == {}


def test_glossary_uses_the_explanation_language(env, redis):
    client, user, _ = env
    set_plan(PAID, EMAIL)
    _store_words('g1', [[_word('frugal', 'frugal', '节俭的')]])
    _store_words('g2', [[_word('frugal', 'frugal', 'careful with money')]], 'en')
    meaning = lambda: client.post('/ai/glossary', json={'words': ['frugal']}, headers=user).json['entries'][
        'frugal']['meaning']
    _read_in(redis, 'en')
    assert meaning() == 'careful with money'
    _read_in(redis, 'zh')
    assert meaning() == '节俭的'
    _read_in(redis, 'zhTraditional')
    assert meaning() == '節儉的'


# Batch job

def test_job_skips_generated_videos_and_regenerates_after_an_edit(env, resource_redis, monkeypatch):
    generated = []

    def fake_generate(title, transcript, language, output_language='zh'):
        generated.append((title, len(transcript), language, output_language))
        return {'overview': _overview(), 'sentences': _sentences(len(transcript)), 'usage': {}, 'model': 'm'}

    monkeypatch.setattr(generate_insights.generator, 'generate', fake_generate)
    resource_redis.hset(f'video:{CH}:hidden1', mapping={'video_id': 'hidden1', 'title': 'H', 'visibility': 'private',
                                                        'transcript': json.dumps(TRANSCRIPT)})
    resource_redis.hset(f'video:{CH}:short1', mapping={'video_id': 'short1', 'title': 'S', 'visibility': 'public',
                                                       'transcript': json.dumps(TRANSCRIPT[:3])})

    assert generate_insights.main([]) == 0
    assert generated == [('V', len(TRANSCRIPT), 'en', 'zh')]

    assert generate_insights.main([]) == 0 and len(generated) == 1

    resource_redis.hset(f'video:{CH}:{VID}', 'transcript', json.dumps(TRANSCRIPT[:11]))
    assert generate_insights.main([]) == 0
    assert generated[-1] == ('V', 11, 'en', 'zh')

    assert generate_insights.main(['--visibility', 'all']) == 0
    assert generated[-1] == ('H', len(TRANSCRIPT), 'en', 'zh')

    assert generate_insights.main(['--output-language', 'en']) == 0
    assert generated[-1] == ('V', 11, 'en', 'en')


def test_job_dry_run_writes_nothing(env, monkeypatch):
    monkeypatch.setattr(generate_insights.generator, 'generate',
                        mock.Mock(side_effect=AssertionError("must not generate")))
    assert generate_insights.main(['--dry-run']) == 0
    assert repository.get_insight(CH, VID) is None


def test_english_prompts_ask_for_english_explanations(monkeypatch):
    systems = []

    def fake_chat(api_key, system, user):
        systems.append((system, user))
        if 'key_vocabulary' in system:
            return _overview(), {}
        return {'items': []}, {}

    monkeypatch.setattr(generator, '_chat', fake_chat)
    generator.generate('V', TRANSCRIPT, 'en', 'en', api_key='k')
    overview_system, overview_user = next(pair for pair in systems if 'key_vocabulary' in pair[0])
    assert overview_system is generator.EN_OVERVIEW_PROMPT_EN and overview_user.startswith('Title: V')
    assert all(system is generator.EN_SENTENCE_PROMPT_EN for system, _ in systems if system is not overview_system)
    with pytest.raises(generator.GenerationError):
        generator.generate('V', TRANSCRIPT, 'en', 'ko', api_key='k')
