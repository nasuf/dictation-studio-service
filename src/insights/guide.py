"""Ground shared study guides in one transcript edition without another model call."""
import math
import re

from content import difficulty


# Letters of the Latin script, with their accents, and figures
_LATIN = re.compile(r'[a-zA-Z0-9\u00aa\u00ba\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u024f]')


def text(value: object, limit: int = 300) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ''


def occurrence(sentence: str, word: str) -> str:
    """Match whole words and phrases, including contractions, in Latin script; anywhere in unspaced Japanese
    or before a Korean particle."""
    word = text(word, 120)
    if not word or not any(c.isalnum() for c in word):
        return ''
    pattern = r'\s+'.join(re.escape(part) for part in word.replace('’', "'").split())
    # A particle can directly follow a Japanese or Korean word, a letter cannot follow a Latin one.
    if _LATIN.match(word[0]):
        pattern = f'(?<!{_LATIN.pattern})' + pattern
    if _LATIN.match(word[-1]):
        pattern += f'(?!{_LATIN.pattern})'
    match = re.search(pattern, sentence.replace('’', "'"), re.IGNORECASE)
    return sentence[match.start():match.end()] if match else ''


def _line_index(item: dict, texts: list[str], word: str) -> int | None:
    index = item.get('index')
    if type(index) is int and 0 <= index < len(texts) and occurrence(texts[index], word):
        return index
    # Old overviews have an example instead of an index. Never bind a meaning to
    # a different occurrence of an ambiguous word just because it came first.
    example = text(item.get('example'), 2000).rstrip('.!?。')
    candidates = [i for i, line in enumerate(texts) if occurrence(line, word)]
    if example:
        return next((i for i in candidates if texts[i].strip().rstrip('.!?。') == example), None)
    return candidates[0] if len(candidates) == 1 else None


def vocabulary(items: object, texts: list[str]) -> list[dict]:
    result, seen = [], set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        word, meaning = text(item.get('word'), 100), text(item.get('meaning'))
        if not word or not meaning:
            continue
        index = _line_index(item, texts, word)
        key = (word.casefold(), index)
        if index is None or key in seen:
            continue
        seen.add(key)
        result.append({'word': occurrence(texts[index], word), 'meaning': meaning,
                       'index': index, 'example': texts[index]})
        if len(result) >= 12:
            break
    return result


def checks(items: object, texts: list[str]) -> list[dict]:
    result, seen = [], set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        index = item.get('index')
        if type(index) is not int or not 0 <= index < len(texts) or index in seen:
            continue
        quote = occurrence(texts[index], text(item.get('quote'), 120))
        question, answer = text(item.get('question')), text(item.get('answer'))
        if not (quote and question and answer):
            continue
        focus = item.get('focus')
        result.append({'index': index, 'quote': quote, 'question': question, 'answer': answer,
                       'focus': focus if focus in ('cause', 'contrast', 'sequence', 'detail', 'main') else 'detail'})
        seen.add(index)
        if len(result) >= 3:
            break
    return result


def sentence_extras(item: dict, source: str) -> dict:
    extras = {}
    parts = item.get('chunks')
    if isinstance(parts, list) and 2 <= len(parts) <= 6 and all(isinstance(p, str) and p.strip() for p in parts):
        # Spacing around chunks may vary; punctuation, word order and letters may not.
        if ''.join(''.join(parts).split()) == ''.join(source.split()):
            extras['chunks'] = [part.strip() for part in parts]
    if 'chunks' not in extras:
        parts = [s.strip() for s in re.split(r'(?<=[,;:!?，、。！？])\s*', source) if s.strip()]
        if 2 <= len(parts) <= 6:
            extras['chunks'] = parts
    for key in ('listening', 'expression'):
        detail = item.get(key)
        if isinstance(detail, dict):
            quote, tip = occurrence(source, text(detail.get('quote'))), text(detail.get('tip'))
            if quote and tip:
                extras[key] = {'quote': quote, 'tip': tip}
    return extras


def source_line(rows: list, index: int) -> dict:
    row = rows[index]
    source = {'index': index, 'example': row.get('transcript', '')}
    try:
        start, end = float(row['start']), float(row['end'])
        if 0 <= start < end and math.isfinite(end):
            source.update(start=start, end=end)
    except (KeyError, ValueError, TypeError):
        pass
    return source


def enrich(overview: dict, rows: list, video: dict, language: str, sentences: list) -> dict:
    """Also add timestamped recall prompts to previous-generation caches, free of model calls."""
    texts = [r.get('transcript', '') for r in rows]
    items = vocabulary(overview.get('key_vocabulary'), texts)
    checkpoints = checks(overview.get('checks'), texts)
    if not checkpoints:
        # An old overview may have no questions. Reuse its key terms as real
        # listening clozes, without presenting an invented translation as fact.
        for v in items:
            if all(c['index'] != v['index'] for c in checkpoints):
                checkpoints.append({'index': v['index'], 'focus': 'cloze', 'quote': v['word'],
                                    'answer': v['meaning']})
            if len(checkpoints) == 3:
                break
        if not checkpoints and rows:
            for index in sorted({0, len(rows) // 2, len(rows) - 1}):
                if texts[index].strip():
                    checkpoints.append({'index': index, 'focus': 'recall'})
    result = {**overview, 'key_vocabulary': [{**item, **source_line(rows, item['index'])} for item in items],
              'checks': [{**check, **source_line(rows, check['index'])} for check in checkpoints],
              'sentenceCount': len(rows)}
    # Keep truly unanchored legacy terms available in the completed overview only.
    if not overview.get('guideVersion'):
        bound = {v['word'].casefold() for v in items}
        legacy = overview.get('key_vocabulary')
        for item in legacy if isinstance(legacy, list) else []:
            if not isinstance(item, dict) or item.get('example') or not text(item.get('meaning')):
                continue
            word = text(item.get('word'))
            if word and word.casefold() not in bound and any(occurrence(line, word) for line in texts):
                result['key_vocabulary'].append({'word': word, 'meaning': text(item['meaning']), 'example': ''})
                bound.add(word.casefold())
    for c in result['checks']:
        index = c['index']
        if c['focus'] == 'recall' and index < len(sentences) and sentences[index]:
            c['answer'] = text(sentences[index].get('translation'))
    try:
        grade, _ = difficulty.cached_grade(video, language)
    except (ValueError, KeyError, TypeError, OverflowError):
        grade = None
    if grade and grade.get('wpm') and grade.get('words_per_sentence'):
        result['metrics'] = {k: grade.get(k) for k in ('wpm', 'words_per_sentence', 'rare_ratio', 'from_audio')}
    return result
