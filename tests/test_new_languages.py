"""German, Spanish, French and Korean videos: AI guides, picking exercises and grading of saved answers."""
import pytest

from insights import coach, european_cues, generator, guide, listening_history, listening_reports, semantic_skills


@pytest.mark.parametrize(('language', 'name', 'level'), [
    ('ko', 'Korean', 'topik'), ('de', 'German', 'cefr'), ('es', 'Spanish', 'cefr'), ('fr', 'French', 'cefr')])
def test_guides_teach_the_language_of_the_video(language, name, level):
    for output in generator.OUTPUT_LANGUAGES:
        overview, sentence = generator.PROMPTS[language, output]
        assert f'You teach {name} listening' in overview and f'You teach {name} listening' in sentence
        assert f'"{level}":' in overview and 'jlpt' not in overview and 'JLPT' not in sentence
    cleaned = generator._clean_overview({'summary': 's', 'difficulty': {level: 'x', 'reason': 'r'}}, ['line'])
    assert cleaned['difficulty'] == {level: 'x', 'reason': 'r'}


def test_words_are_found_whole_with_their_accents():
    assert guide.occurrence('Il a répété cet été.', 'été') == 'été'
    assert guide.occurrence('Il a répété.', 'été') == ''
    assert guide.occurrence('Die Straße ist lang.', 'straße') == 'Straße'
    assert guide.occurrence('날씨가 좋아요', '날씨') == '날씨'


def test_candidates_are_rarer_words_without_names_or_fillers():
    assert generator.candidates('Der Kellner hat einen Tisch.', 'de') == ['kellner']
    assert generator.candidates("L'éclipse, euh, à Montélimar", 'fr') == ['éclipse']
    assert generator.candidates('날씨가 좋아요', 'ko') == []


@pytest.mark.parametrize(('line', 'skill', 'language', 'found'), [
    ('Ich habe das nicht gesehen.', 'negation', 'de', True),
    ('Ich habe das gesehen.', 'negation', 'de', False),
    ('Ich sehe ein Haus.', 'entities', 'de', False),
    ('Je vais à Lyon.', 'entities', 'fr', True),
    ("J'ai faim.", 'contractions', 'fr', True),
    ('Tengo treinta años.', 'numbers', 'es', True),
    ('Nos vemos mañana.', 'time', 'es', True),
    ('No, gracias.', 'negation', 'es', True),
    ('Ein Notizbuch', 'negation', 'de', False),
    ("Il a mangé.", 'fastSentences', 'fr', False),
])
def test_practice_lines_follow_the_rules_of_the_language(line, skill, language, found):
    assert coach.matches({'transcript': line, 'start': 0, 'end': 60}, skill, language) is found


def test_meaning_practice_and_other_languages():
    assert semantic_skills.matches('Wenn es regnet, bleiben wir hier.', 'condition', 'de')
    assert not semantic_skills.matches('Wir bleiben hier.', 'condition', 'de')
    assert semantic_skills.matches('If it rains, we stay.', 'condition', 'en')
    # The lists also hold every skill the app can send
    assert all(set(european_cues._CUES[code]) == set(european_cues._CUES['de']) for code in european_cues.LANGUAGES)


def test_reports_and_saved_answers_cover_every_language():
    assert set(european_cues.LANGUAGES) <= set(listening_reports.LANGUAGES) == set(listening_history._LANGS)
    rows = [dict(index=0, transcript='Ich habe 5 Äpfel.', userInput='ich habe fünf apfel', start=0, end=3, language='de'),
            dict(index=1, transcript='Il ne mange pas.', userInput='il mange', start=0, end=3, language='fr'),
            dict(index=2, transcript='I have 5 cars.', userInput='i have five cars', start=0, end=3)]
    german, french, english = listening_history._grade(rows)
    assert german['score'] == 100 and english['score'] == 100
    assert french['score'] == 50 and set(french['errors']) == {'negation', 'functionWords'} and french['impact']


def test_explanations_in_the_wrong_language_are_asked_for_again(monkeypatch):
    replies = [{'summary': 'Mica va a la biblioteca con su amigo.'}, {'summary': '米卡和朋友去了图书馆，听了一个关于龙的故事。'}]
    calls = []

    def chat(api_key, system, user):
        calls.append(system)
        if system is generator.PROMPTS['es', 'zh'][0]:
            return replies.pop(0), {'prompt_tokens': 5}
        return {'items': [{'i': 0, 'translation': '米卡今天去了学校的图书馆。'}]}, {'prompt_tokens': 1}

    monkeypatch.setattr(generator, '_chat', chat)
    result = generator.generate('Mica', [{'transcript': 'Mica va a la biblioteca.'}], 'es', 'zh', api_key='k')
    assert '图书馆' in result['overview']['summary'] and len(calls) == 3 and result['usage']['prompt_tokens'] == 11

    replies[:] = [{'summary': 'Mica va a la biblioteca con su amigo.'}] * 2
    with pytest.raises(generator.GenerationError):
        generator.generate('Mica', [{'transcript': 'Mica va a la biblioteca.'}], 'es', 'zh', api_key='k')


def test_report_sentences_exist_in_every_explanation_language():
    import string
    from insights import listening_analysis as analysis
    from users.explanation_language import EXPLANATION_LANGUAGES
    from insights.summary import OUTPUT_LANGUAGES
    assert set(analysis._LANGS) == set(EXPLANATION_LANGUAGES) == set(OUTPUT_LANGUAGES) == set(analysis._OUTPUT_RULE)
    assert set(EXPLANATION_LANGUAGES) - {'zhTraditional'} == set(generator.OUTPUT_LANGUAGES)

    def fields(text):
        return {name for _, name, _, _ in string.Formatter().parse(text) if name}
    for texts in (*analysis._LABELS.values(), *analysis._COPY.values()):
        assert len(texts) == len(analysis._LANGS) and all(text.strip() for text in texts)
        assert all(fields(text) == fields(texts[0]) for text in texts)


@pytest.mark.parametrize('language', ['es', 'fr', 'de'])
def test_insights_can_be_stored_in_the_new_explanation_languages(pg, language):
    from insights import repository
    claim = repository.claim_generation('c', 'v', language, 'hash', 'en')
    assert claim and repository.get_insight('c', 'v', language, 'hash')['status'] == 'generating'
