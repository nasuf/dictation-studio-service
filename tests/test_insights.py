"""AI video insights: generation cleanup, on-demand generation, access gating (/ai routes) and the batch job."""
import json
import time
from unittest import mock

import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from flask_restx import Api

from conftest import set_plan
from content import transcript_service, transcript_versions
from content.difficulty import transcript_hash
from insights import generator, repository, semantic_repository, service
from insights.routes import ai_ns
from jobs import generate_insights, migrate
from payments import entitlements
from users import progress_service
from users.errors import UserError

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

    def fake_generate(title, transcript, language, output_language='zh', api_key=None, on_progress=None, check=None):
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
    redis.hset(f'user:{EMAIL}', mapping={'email': EMAIL, 'role': 'User', 'language': 'zh',
                                          'quota': json.dumps({'history': [f'{CH}:{VID}', f'{CH}:g1']})})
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
        ('photosynthesis', True)]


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


def _writing_chat(monkeypatch, overview='概要', bad=()):
    """A model that writes "bad" about the sentences in bad."""
    def chat(api_key, system, user):
        if system is generator.EN_OVERVIEW_PROMPT:
            return {**_overview(), 'summary': overview}, {}
        return {'items': [{'i': s['i'], 'translation': 'bad' if s['i'] in bad else f"第 {s['i']} 句", 'words': [],
                           'note': 'bad' if s['i'] == 4 else 'ok'} for s in json.loads(user)['sentences']]}, {}
    monkeypatch.setattr(generator, '_chat', chat)


def test_refused_output_never_reaches_a_learner(monkeypatch, sift):
    from insights import moderation
    from content.errors import ContentError

    def check(items):
        return moderation.screen_output('', 'insights', items, 'ch/v')

    shown = []
    _writing_chat(monkeypatch, bad={3, 11})
    result = generator.generate('V', TRANSCRIPT, 'en', api_key='k', check=check,
                                on_progress=lambda overview, sentences: shown.append(str(sentences)))
    assert [i for i, s in enumerate(result['sentences']) if s is None] == [3, 11]
    assert (result['sentences'][4]['translation'], result['sentences'][4]['note']) == ('第 4 句', '')
    assert result['sentences'][5]['note'] == 'ok' and not any('bad' in s for s in shown)
    _writing_chat(monkeypatch, overview='bad')
    with pytest.raises(ContentError):
        generator.generate('V', TRANSCRIPT, 'en', api_key='k', check=check)
    # No verdict: the guide isn't saved with holes, it is generated again later
    _writing_chat(monkeypatch, overview='down')
    with pytest.raises(ContentError):
        generator.generate('V', TRANSCRIPT, 'en', api_key='k', check=check)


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
        generator.generate('V', TRANSCRIPT, 'pt', api_key='k')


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

    def partial(title, transcript, language, output_language='zh', api_key=None, on_progress=None, check=None):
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
    assert not repository.finish_generation(old, 'm', _overview(summary='old'), _sentences(), {})
    assert repository.get_insight(CH, VID, 'zh', current)['status'] == 'generating'
    assert repository.finish_generation(new, 'm', _overview(summary='new'), _sentences(), {})
    assert repository.get_insight(CH, VID, 'zh', current)['overview']['summary'] == 'new'


def _publish(transcript):
    return transcript_versions.publish(CH, VID, json.dumps(transcript), previous=json.dumps(TRANSCRIPT), source='test')


def test_version_migration_preserves_existing_insights_and_allows_another_edition(pg):
    with pg.transaction(force_rollback=True):
        pg.execute("alter table ai.video_insights drop constraint video_insights_pkey")
        pg.execute("alter table ai.video_insights add primary key (channel_id, video_id, output_language)")
        insert = """insert into ai.video_insights
                      (channel_id, video_id, output_language, transcript_hash, language, model,
                       overview, sentences, usage, started_at)
                    values ('ch1', 'vid1', 'zh', %s, 'en', 'm', '{"summary":"保留"}', '[null]', '{}', now())"""
        pg.execute(insert, ('old',))
        before = pg.execute("select * from ai.video_insights").fetchall()
        pg.execute((migrate.MIGRATIONS_DIR / '011_versioned_video_insights.sql').read_text())
        assert pg.execute("select * from ai.video_insights").fetchall() == before
        pg.execute(insert, ('new',))
        assert pg.execute("select count(*) as n from ai.video_insights").fetchone()['n'] == 2


def test_semantic_history_resolves_same_transcript_and_insights_even_after_restore(env, generated, pg):
    client, user, admin = env
    pg.execute("insert into ai.semantic_sessions (email, channel_id, video_id) values (%s, %s, %s)", (EMAIL, CH, VID))
    _store()
    _store(transcript=TRANSCRIPT[:11], sentences=_sentences(11))
    old = transcript_hash(json.dumps(TRANSCRIPT))
    new = _publish(TRANSCRIPT[:11])
    url = f'/ai/insights/{CH}/{VID}'

    def check(email, headers, version, length):
        analysis = client.get(url, headers=headers).json
        video = transcript_service.get_transcript(CH, VID, email=email, include_version=True)
        assert analysis['transcriptVersion'] == video['transcriptVersion'] == version
        assert len(analysis['sentences']) == len(video['transcript']) == length

    check(EMAIL, user, old, 12)
    check(ADMIN, admin, new, 11)
    transcript_versions.activate(CH, VID, old, new)
    check(EMAIL, user, old, 12)
    check(ADMIN, admin, new, 11)
    assert generated == []


@pytest.mark.parametrize('publish_again', [False, True])
def test_new_registration_recovers_its_saved_edition_after_binding_loss(env, generated, pg, redis, resource_redis,
                                                                     publish_again):
    client, user, _ = env
    history, bindings = transcript_versions.keys(CH, VID)
    middle = _publish(TRANSCRIPT[:11])
    progress_service.init_video_progress(EMAIL, CH, VID)
    progress = progress_service.get_video_progress(EMAIL, CH, VID)
    assert progress['transcriptVersion'] == middle
    progress_service.save_progress(EMAIL, {**progress, 'userInput': {'1': 'saved'}, 'duration': 1})
    pg.execute("insert into ai.semantic_sessions (email, channel_id, video_id) values (%s, %s, %s)", (EMAIL, CH, VID))
    _store(transcript=TRANSCRIPT[:11], sentences=_sentences(11))
    if publish_again:
        transcript_versions.publish(CH, VID, json.dumps(TRANSCRIPT[:10]), previous=json.dumps(TRANSCRIPT[:11]),
                                    source='test')
    resource_redis.delete(bindings)
    before = redis.hgetall(f'user:{EMAIL}')
    assert resource_redis.hget(history, 'first') != middle
    assert transcript_versions.learner_hashes(EMAIL, {(CH, VID)}) == {(CH, VID): middle}
    assert not resource_redis.exists(bindings)
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json['transcriptVersion'] == middle
    assert client.get(f'/ai/semantic/{CH}/{VID}', headers=user).json['transcriptVersion'] == middle
    assert resource_redis.hvals(bindings) == [middle] and generated == []
    assert redis.hgetall(f'user:{EMAIL}') == before
    existing = progress_service.get_video_progress(EMAIL, CH, VID)
    assert existing['userInput'] == {'1': 'saved'}
    progress_service.save_progress(EMAIL, {**existing, 'duration': 1})


@pytest.mark.parametrize('error', ['conflict', 'missing', 'corrupt'])
def test_inconsistent_saved_edition_blocks_reads_and_writes_without_rebinding(env, generated, redis, resource_redis,
                                                                          error):
    client, user, _ = env
    history, bindings = transcript_versions.keys(CH, VID)
    transcript_service.get_transcript(CH, VID, email=EMAIL)  # Bound to the first edition.
    middle = _publish(TRANSCRIPT[:11])
    transcript_versions.publish(CH, VID, json.dumps(TRANSCRIPT[:10]), previous=json.dumps(TRANSCRIPT[:11]),
                                source='test')
    record = {'transcriptVersion': middle, 'userInput': {'0': 'saved'}, 'currentTime': 1, 'overallCompletion': 10}
    redis.hset(f'user:{EMAIL}', 'dictation_progress', json.dumps({f'{CH}:{VID}': record}))
    if error != 'conflict':
        resource_redis.delete(bindings)
        if error == 'missing':
            resource_redis.hdel(history, middle)
        else:
            resource_redis.hset(history, middle, json.dumps(TRANSCRIPT))
    before = redis.hgetall(f'user:{EMAIL}'), resource_redis.hgetall(bindings)
    assert transcript_versions.learner_hashes(EMAIL, {(CH, VID)}) == {}
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).status_code == 409
    assert client.get(f'/ai/semantic/{CH}/{VID}', headers=user).status_code == 409
    with pytest.raises(UserError) as exc:
        progress_service.save_progress(EMAIL, {**record, 'channelId': CH, 'videoId': VID, 'duration': 10,
                                               'userInput': {'0': 'wrong'}})
    assert exc.value.status == 409
    assert (redis.hgetall(f'user:{EMAIL}'), resource_redis.hgetall(bindings)) == before
    assert generated == []


@pytest.mark.parametrize('updated', [TRANSCRIPT[:11], [{**TRANSCRIPT[0], 'transcript': 'Edited.'}, *TRANSCRIPT[1:]]])
def test_edited_transcript_generates_once_and_keeps_previous_learners_insights(env, generated, redis, updated):
    client, user, admin = env
    old = transcript_hash(json.dumps(TRANSCRIPT))
    _store(overview=_overview(summary='原有解析'))
    before = repository.get_insight(CH, VID, 'zh', old)
    redis.hset(f'user:{EMAIL}', 'dictation_progress', json.dumps({f'{CH}:{VID}': {}}))
    new = _publish(updated)
    url = f'/ai/insights/{CH}/{VID}'
    legacy = client.post(url + '/unlock-overview', headers=user).json
    assert legacy['transcriptVersion'] == old and legacy['overview']['summary'] == '原有解析'
    assert len(legacy['sentences']) == len(TRANSCRIPT) and generated == []
    current = client.get(url, headers=admin).json
    assert current['transcriptVersion'] == new and current['overview']['summary'] == '概要'
    assert current['status'] == 'ready' and len(current['sentences']) == len(updated)
    assert client.get(url, headers=user).json == legacy
    assert client.get(url, headers=admin).json == current
    assert generated == [('V', len(updated), 'en', 'zh')]
    assert repository.get_insight(CH, VID, 'zh', old) == before


def test_both_editions_can_generate_and_finish_out_of_order(env, generated, redis, monkeypatch):
    client, user, admin = env
    pending = []
    monkeypatch.setattr(service, '_spawn', pending.append)
    tag = mock.Mock()
    monkeypatch.setattr(service.tags, 'tag_if_untagged', tag)
    redis.hset(f'user:{EMAIL}', 'dictation_progress', json.dumps({f'{CH}:{VID}': {}}))
    old = transcript_hash(json.dumps(TRANSCRIPT))
    new = _publish(TRANSCRIPT[:11])
    url = f'/ai/insights/{CH}/{VID}'
    for _ in range(2):
        assert client.get(url, headers=user).json['transcriptVersion'] == old
        assert client.get(url, headers=admin).json['transcriptVersion'] == new
    assert len(pending) == 2
    pending[1]()
    assert client.get(url, headers=user).json['status'] == 'generating'
    assert len(client.get(url, headers=admin).json['sentences']) == 11
    pending[0]()
    assert len(client.get(url, headers=user).json['sentences']) == 12
    assert len(client.get(url, headers=admin).json['sentences']) == 11
    assert generated == [('V', 11, 'en', 'zh'), ('V', 12, 'en', 'zh')]
    assert tag.call_count == 1


def test_coincident_claim_times_cannot_mix_version_progress_failures_or_results(pg):
    old = repository.claim_generation(CH, VID, 'zh', 'old', 'en')
    new = repository.claim_generation(CH, VID, 'zh', 'new', 'en')
    pg.execute('update ai.video_insights set started_at = %s', (old.started_at,))
    new = new._replace(started_at=old.started_at)
    repository.save_progress(old, _overview(), _sentences(2))
    assert repository.get_insight(CH, VID, 'zh', 'new')['sentences'] == []
    repository.fail_generation(new)
    assert repository.get_insight(CH, VID, 'zh', 'old')['status'] == 'generating'
    assert repository.finish_generation(old, 'm', _overview(), _sentences(), {})
    assert repository.get_insight(CH, VID, 'zh', 'new')['status'] == 'failed'
    assert repository.insight_hashes('zh') == {(CH, VID, 'old')}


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
    resource_redis.hset(f'channel:{CH}', 'language', 'pt')
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json == {'status': 'unavailable'}
    assert generated == []


def test_hourly_cap_stops_new_generations(env, generated, redis, resource_redis, monkeypatch):
    client, user, _ = env
    monkeypatch.setattr(service, 'GENERATIONS_PER_HOUR', 1)
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=user).json['status'] == 'ready'
    resource_redis.hset(f'video:{CH}:v2', mapping={'video_id': 'v2', 'title': 'V2', 'visibility': 'public',
                                                   'transcript': json.dumps(TRANSCRIPT)})
    redis.hset(f'user:{EMAIL}', 'quota', json.dumps({'history': [f'{CH}:v2']}))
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


def test_lifetime_member_chooses_videos_for_ai_until_they_buy_the_ai_pack(env, generated):
    client, user, _ = env
    set_plan(LIFETIME, EMAIL)
    url = f'/ai/insights/{CH}/{VID}'
    # Opening the page of a video neither generates nor spends anything
    body = client.get(url, headers=user).json
    assert body['status'] == 'locked' and not generated
    assert body['access'] == {'full': False, 'overview': {'allowed': False, 'used': 0, 'limit': 5}, 'sentenceLimit': 0}
    assert body['overview'] is None and body['sentences'] == []
    assert client.get('/ai/access', headers=user).json['source'] is None

    client.post(url + '/unlock-overview', headers=user)
    body = client.get(url, headers=user).json
    assert len(generated) == 1 and body['access']['overview'] == {'allowed': True, 'used': 1, 'limit': 5}
    assert body['overview']['summary'] == '概要' and all(body['sentences']) and len(body['sentences']) == len(TRANSCRIPT)

    entitlements.grant_ai(EMAIL, 30, 'waffo_order', order_id='O1')
    assert client.get(url, headers=user).json['access']['full']
    access = client.get('/ai/access', headers=user).json
    assert access['source'] == 'ai_pack' and access['aiPackExpireTime'] > 0


def test_admins_have_full_access(env):
    client, _, admin = env
    _store()
    assert client.get(f'/ai/insights/{CH}/{VID}', headers=admin).json['access']['full'] is True
    assert client.get('/ai/access', headers=admin).json['source'] == 'admin'


def test_free_ai_videos_run_out(env, resource_redis):
    client, user, _ = env
    set_plan(LIFETIME, EMAIL)
    for i in range(6):
        resource_redis.hset(f'video:{CH}:v{i}', mapping={'video_id': f'v{i}', 'title': 'V', 'visibility': 'public',
                                                         'transcript': json.dumps(TRANSCRIPT)})
        repository.save_insight(CH, f'v{i}', transcript_hash(json.dumps(TRANSCRIPT)), 'en', 'm',
                                _overview(), _sentences(), {})
    for i in range(5):
        resp = client.post(f'/ai/insights/{CH}/v{i}/unlock-overview', headers=user)
        assert resp.status_code == 200 and all(resp.json['sentences']), resp.json
        # Reopening an unlocked video is free
        assert client.get(f'/ai/insights/{CH}/v{i}', headers=user).json['overview'] is not None
    for resp in (client.post(f'/ai/insights/{CH}/v5/unlock-overview', headers=user),
                 client.get(f'/ai/insights/{CH}/v5', headers=user)):
        assert resp.json['overview'] is None and resp.json['sentences'] == []
        assert resp.json['access']['overview'] == {'allowed': False, 'used': 5, 'limit': 5}
    assert client.post(f'/ai/insights/{CH}/v5/unlock-overview', headers=user).status_code == 403


# Glossary

def _store_words(resource_redis, video_id, words_per_sentence, output_language='zh'):
    sentences = [{'translation': '句', 'words': words, 'note': ''} for words in words_per_sentence]
    raw = json.dumps(TRANSCRIPT[:len(sentences) + 1])
    resource_redis.hset(f'video:{CH}:{video_id}', 'transcript', raw)
    repository.save_insight(CH, video_id, transcript_hash(raw), 'en', 'm', _overview(), sentences + [None], {},
                            output_language)


def _word(word, lemma, meaning):
    return {'word': word, 'lemma': lemma, 'pos': 'v.', 'ipa': '/x/', 'meaning': meaning}


def test_glossary_explains_notebook_words_from_analyzed_videos(env, resource_redis):
    client, user, _ = env
    set_plan(PAID, EMAIL)
    _store_words(resource_redis, 'g1', [[_word('Squandered', 'squander', '浪费')],
                                        [_word('squander', 'squander', '挥霍')],
                                        [_word('squandering', 'squander', '浪费')]])
    _store_words(resource_redis, 'g2', [[_word('frugal', 'frugal', '节俭的')], 'not a list'])
    body = client.post('/ai/glossary', json={'words': ['squander', 'Squandered,', 'squandering', 'frugal', 'unknown']},
                       headers=user).json
    assert body['access'] == {'full': True, 'wordLimit': -1}
    # The exact form wins over other forms of the same lemma
    assert body['entries']['squander']['meaning'] == '挥霍'
    assert body['entries']['Squandered,'] == {'lemma': 'squander', 'pos': 'v.', 'ipa': '/x/', 'meaning': '浪费'}
    assert body['entries']['frugal']['meaning'] == '节俭的'
    assert 'unknown' not in body['entries'] and body['locked'] == []


def test_glossary_trial_explains_the_first_words_only(env, resource_redis, monkeypatch):
    assert entitlements.FREE_GLOSSARY_WORDS == 50
    monkeypatch.setattr(entitlements, 'FREE_GLOSSARY_WORDS', 3)
    client, user, _ = env
    _store_words(resource_redis, 'g1', [[_word(w, w, w + '的意思')] for w in ('alpha', 'beta', 'gamma', 'delta')])
    body = client.post('/ai/glossary', json={'words': ['zzz', 'alpha', 'beta', 'gamma', 'delta']}, headers=user).json
    assert body['access'] == {'full': False, 'wordLimit': entitlements.FREE_GLOSSARY_WORDS}
    assert list(body['entries']) == ['alpha', 'beta', 'gamma'] and body['locked'] == ['delta']
    assert client.post('/ai/glossary', json={'words': 'alpha'}, headers=user).status_code == 400
    assert client.post('/ai/glossary', json={'words': []}, headers=user).json['entries'] == {}


def test_glossary_trial_counts_words_across_requests(env, resource_redis, monkeypatch):
    monkeypatch.setattr(entitlements, 'FREE_GLOSSARY_WORDS', 3)
    client, user, _ = env
    _store_words(resource_redis, 'g1', [[_word(w, w, w + '的意思')] for w in ('alpha', 'beta', 'gamma', 'delta')])
    glossary = lambda words: client.post('/ai/glossary', json={'words': words}, headers=user).json
    assert list(glossary(['alpha', 'beta'])['entries']) == ['alpha', 'beta']
    body = glossary(['delta', 'gamma'])
    assert list(body['entries']) == ['delta'] and body['locked'] == ['gamma']
    # An explained word stays explained, whatever else is asked for
    body = glossary(['gamma', 'Alpha,', 'beta'])
    assert list(body['entries']) == ['Alpha,', 'beta'] and body['locked'] == ['gamma']


def test_glossary_uses_the_explanation_language(env, redis, resource_redis):
    client, user, _ = env
    set_plan(PAID, EMAIL)
    _store_words(resource_redis, 'g1', [[_word('frugal', 'frugal', '节俭的')]])
    _store_words(resource_redis, 'g2', [[_word('frugal', 'frugal', 'careful with money')]], 'en')
    meaning = lambda: client.post('/ai/glossary', json={'words': ['frugal']}, headers=user).json['entries'][
        'frugal']['meaning']
    _read_in(redis, 'en')
    assert meaning() == 'careful with money'
    _read_in(redis, 'zh')
    assert meaning() == '节俭的'
    _read_in(redis, 'zhTraditional')
    assert meaning() == '節儉的'


def test_glossary_only_reads_the_learners_version_without_binding_or_generating(env, generated, redis, resource_redis):
    client, user, admin = env
    redis.hset(f'user:{EMAIL}', 'dictation_progress', json.dumps({f'{CH}:{VID}': {}}))
    _store(sentences=[{'words': [_word('bank', 'bank', '河岸')]}])
    _publish(TRANSCRIPT[:11])

    def lookup(headers):
        return client.post('/ai/glossary', json={'words': ['bank']}, headers=headers).json['entries']

    assert lookup(user)['bank']['meaning'] == '河岸'
    assert lookup(admin) == {}
    _store(sentences=[{'words': [_word('bank', 'bank', '银行')]}], transcript=TRANSCRIPT[:11])
    assert lookup(user)['bank']['meaning'] == '河岸'
    assert lookup(admin)['bank']['meaning'] == '银行'
    history, bindings = transcript_versions.keys(CH, VID)
    resource_redis.hdel(history, transcript_hash(json.dumps(TRANSCRIPT)))
    assert lookup(user) == {}
    assert resource_redis.exists(bindings) == 0 and generated == []


def test_glossary_batch_selection_matches_read_only_resolution(env, resource_redis, redis, pg, monkeypatch):
    raw, edited = json.dumps(TRANSCRIPT), json.dumps(TRANSCRIPT[:11])
    videos = {(CH, f'g{i}') for i in range(70)}
    for channel_id, video_id in videos:
        resource_redis.hset(f'video:{channel_id}:{video_id}', 'transcript', raw)
        transcript_versions.publish(channel_id, video_id, edited, previous=raw, source='test')
    redis.hset(f'user:{EMAIL}', 'dictation_progress', json.dumps({f'{CH}:g1': {}}))
    pg.execute("insert into ai.semantic_sessions (email, channel_id, video_id) values (%s, %s, 'g2')", (EMAIL, CH))
    transcript_versions.for_learner(EMAIL, CH, 'g3', {'transcript': edited})
    transcript_versions.publish(CH, 'g3', raw, previous=edited, source='restore')
    expected = {}
    for key in videos:
        video = resource_redis.hgetall(f'video:{key[0]}:{key[1]}')
        expected[key] = transcript_hash(transcript_versions.for_learner(EMAIL, *key, video, bind=False)['transcript'])
    assert expected[CH, 'g1'] == expected[CH, 'g2'] == transcript_hash(raw)
    assert expected[CH, 'g3'] == transcript_hash(edited)
    lookup = mock.Mock(wraps=semantic_repository.session_editions)
    monkeypatch.setattr(semantic_repository, 'session_editions', lookup)
    assert transcript_versions.learner_hashes(EMAIL, videos | {(CH, 'missing')}) == expected
    lookup.assert_called_once_with(EMAIL)
    assert sum(resource_redis.hlen(transcript_versions.keys(*key)[1]) for key in videos) == 1


# Batch job

def test_job_skips_generated_videos_and_regenerates_after_an_edit(env, resource_redis, monkeypatch):
    generated = []

    def fake_generate(title, transcript, language, output_language='zh', on_progress=None, check=None):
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
    expected = {(CH, VID, transcript_hash(json.dumps(t))) for t in (TRANSCRIPT, TRANSCRIPT[:11])}
    assert repository.insight_hashes() == expected

    assert generate_insights.main(['--visibility', 'all']) == 0
    assert generated[-1] == ('H', len(TRANSCRIPT), 'en', 'zh')

    assert generate_insights.main(['--output-language', 'en']) == 0
    assert generated[-1] == ('V', 11, 'en', 'en')


def test_job_dry_run_writes_nothing(env, monkeypatch):
    monkeypatch.setattr(generate_insights.generator, 'generate',
                        mock.Mock(side_effect=AssertionError("must not generate")))
    assert generate_insights.main(['--dry-run']) == 0
    assert repository.get_insight(CH, VID, 'zh', transcript_hash(json.dumps(TRANSCRIPT))) is None


def test_queued_job_skips_changed_video_and_claimed_generation(env, generated):
    pending = generate_insights._pending(None, 'public', 10, 'zh')
    assert len(pending) == 1
    current = _publish(TRANSCRIPT[:11])
    assert generate_insights._generate_one(pending[0], 'zh') is None
    assert repository.claim_generation(CH, VID, 'zh', current, 'en')
    assert generate_insights.main([]) == 0
    assert generated == []
    assert repository.get_insight(CH, VID, 'zh', current)['status'] == 'generating'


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
    assert overview_system is generator.EN_OVERVIEW_PROMPT_EN
    assert json.loads(overview_user)['title'] == 'V'
    assert json.loads(overview_user)['lines'][0] == [0, TRANSCRIPT[0]['transcript']]
    assert all(system is generator.EN_SENTENCE_PROMPT_EN for system, _ in systems if system is not overview_system)
    with pytest.raises(generator.GenerationError):
        generator.generate('V', TRANSCRIPT, 'en', 'xx', api_key='k')


def test_korean_prompts_say_that_janayo_is_affirmative():
    """음식이 제일 중요한 거잖아요 was explained as 食物不是最重要的嘛, the opposite of what it says."""
    for output in generator.OUTPUT_LANGUAGES:
        assert 'The ending -잖아(요) is affirmative' in generator.PROMPTS['ko', output][1]
    assert not any('잖아' in prompt for (language, _), prompts in generator.PROMPTS.items() if language != 'ko'
                   for prompt in prompts)


def test_browsing_never_buys_a_generation(env, generated, pg, monkeypatch):
    client, user, _ = env
    url = f'/ai/insights/{CH}/{VID}'
    for _ in range(2):
        assert client.get(url + '?cachedOnly=1', headers=user).json['status'] == 'idle'
    assert not generated and pg.execute('select count(*) as n from ai.video_insights').fetchone()['n'] == 0
    queued = []
    monkeypatch.setattr(service, '_spawn', queued.append)
    assert client.get(url, headers=user).json['status'] == 'generating'
    assert client.get(url + '?cachedOnly=1', headers=user).json['status'] == 'generating'
    assert len(queued) == 1
    queued.pop()()
    cached = client.get(url + '?cachedOnly=1', headers=user).json
    assert cached['status'] == 'ready' and cached['overview'] and len(generated) == 1


def test_saved_insights_are_checked_afterwards(env, sift, pg):
    from jobs import check_saved_insights
    version = transcript_hash(json.dumps(TRANSCRIPT))
    sentences = _sentences(3)
    repository.save_insight(CH, VID, version, 'en', 'm', _overview(), sentences, {})
    dirty = [{**sentences[0], 'note': 'bad'}, {**sentences[1], 'translation': 'bad'}, sentences[2], None]
    repository.save_insight(CH, 'dirty', version, 'en', 'm', _overview(), dirty, {})
    repository.save_insight(CH, 'refused', version, 'en', 'm', {**_overview(), 'summary': 'bad'}, sentences, {})
    before = pg.execute('select * from ai.video_insights order by video_id').fetchall()
    assert check_saved_insights.main([]) == 0
    assert pg.execute('select * from ai.video_insights order by video_id').fetchall() == before
    assert check_saved_insights.main(['--apply']) == 0
    assert repository.get_insight(CH, VID, 'zh', version)['sentences'] == sentences
    assert repository.get_insight(CH, 'dirty', 'zh', version)['sentences'] == [
        {**sentences[0], 'note': ''}, None, sentences[2], None]
    gone = repository.get_insight(CH, 'refused', 'zh', version)
    assert (gone['status'], gone['overview'], gone['sentences']) == ('failed', None, [])


def test_saved_insights_wait_when_the_check_is_down(env, sift):
    from jobs import check_saved_insights
    version = transcript_hash(json.dumps(TRANSCRIPT))
    repository.save_insight(CH, VID, version, 'en', 'm', _overview(), [{'translation': 'down', 'words': []}], {})
    assert check_saved_insights.main(['--apply']) == 1
    assert repository.get_insight(CH, VID, 'zh', version)['sentences'][0]['translation'] == 'down'
