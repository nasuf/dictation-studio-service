"""Generate a video's AI insights with DeepSeek: an overview plus translation, words and a note per sentence,
explained in Chinese (zh) or English (en).

Sentences go in batches of BATCH with two sentences of context on each side, in parallel.
English candidate words are picked by frequency first, so the model doesn't explain everyday words.
"""
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from wordfreq import zipf_frequency

logger = logging.getLogger(__name__)

API_URL = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-flash"
BATCH = 10
PARALLEL_CALLS = 8
REQUEST_TIMEOUT_SECONDS = 180
RETRIES = 2
# Words at or above this Zipf frequency are everyday words a B1 learner knows (those=5.9, compare=4.45)
COMMON_ZIPF = 4.3
# Below this a word is so rare it's most likely a transcription fragment or a made-up sound (raffe=1.1)
NOISE_ZIPF = 1.5
MAX_WORDS_PER_SENTENCE = 4
SUPPORTED_LANGUAGES = ('en', 'ja')
# Languages the explanations are written in
OUTPUT_LANGUAGES = ('zh', 'en')

EN_OVERVIEW_PROMPT = """你是英语听力课程的编辑，学习者是母语为中文的英语学习者。
根据下面这个视频的完整字幕，输出 JSON：
{
  "summary": "3-4 句中文内容概要",
  "topics": ["2-4 个话题标签，中文"],
  "key_vocabulary": [{"word": "原文中的词或短语", "meaning": "中文释义", "example": "字幕里出现的原句，逐字照抄"}],
  "difficulty": {"cefr": "A1-C2 之一", "reason": "一句话说明（语速、词汇、句式）"},
  "listening_tips": ["2-3 条听这段视频时的听力提示，比如连读、口音、口语化表达"]
}
key_vocabulary 给 8-12 个最值得学的。只输出 JSON。"""

JA_OVERVIEW_PROMPT = EN_OVERVIEW_PROMPT.replace("英语听力", "日语听力").replace("英语学习者", "日语学习者").replace(
    '"cefr": "A1-C2 之一"', '"jlpt": "N5-N1 之一"')

EN_SENTENCE_PROMPT = """你是英语老师，给母语为中文、水平约 B1 的学习者讲解听写句子。
输入是一个 JSON：context 是前后文（仅供理解，不要讲解），sentences 是要讲解的句子（带编号 i）。
对每个要讲解的句子输出：
- translation：自然、准确的中文翻译（不要逐字直译）
- words：0-4 个词/短语，每个含
  word（原文形式）、lemma（原形）、pos（词性，英文缩写）、ipa（国际音标）、meaning（在这句话里的意思）
  单词只能从该句的 candidates 里选（已按词频去掉常见词）；常见词组成的习语或短语动词（如 figure out）可以列
  candidates 为空且没有习语时，words 给空数组；人名地名、语气词（um、uh）、拟声词和不完整的词不要列
- note：可选，一句语法、口语或听力难点说明（如连读、省略、习语）；没有就给空字符串
输出 JSON：{"items": [{"i": 编号, "translation": "...", "words": [...], "note": "..."}]}，顺序与输入一致，只输出 JSON。"""

JA_SENTENCE_PROMPT = """你是日语老师，给母语为中文、水平约 N4 的学习者讲解听写句子（字幕可能没有标点，几句连在一起）。
输入是一个 JSON：context 是前后文（仅供理解，不要讲解），sentences 是要讲解的句子（带编号 i）。
对每个要讲解的句子输出：
- translation：自然、准确的中文翻译
- words：0-4 个对 N4 学习者有难度的词/语法，每个含
  word（原文形式）、lemma（辞书形）、pos（词性，中文）、reading（平假名读音，片假名词不用给）、meaning（在这句话里的意思）
  N5 基础词（如 多い、火曜日、メニュー）不要列；与中文同形同义的汉字词不要列；人名地名店名不要列
- note：可选，一句语法、敬语或听力难点说明；没有就给空字符串
输出 JSON：{"items": [{"i": 编号, "translation": "...", "words": [...], "note": "..."}]}，顺序与输入一致，只输出 JSON。"""

EN_OVERVIEW_PROMPT_EN = """You are the editor of an English listening course. The learners are English learners at about B1 level.
From the full subtitles of this video, output JSON:
{
  "summary": "a 3-4 sentence summary of the content, in simple English",
  "topics": ["2-4 short topic tags"],
  "key_vocabulary": [{"word": "a word or phrase from the video", "meaning": "a short, simple definition as used in the video", "example": "a subtitle line that contains it, copied word for word"}],
  "difficulty": {"cefr": "one of A1-C2", "reason": "one sentence on why (speed, vocabulary, sentence structure)"},
  "listening_tips": ["2-3 tips for listening to this video, such as linking, accent or informal expressions"]
}
Give the 8-12 key_vocabulary items most worth learning. Output JSON only."""

JA_OVERVIEW_PROMPT_EN = EN_OVERVIEW_PROMPT_EN.replace("an English listening course", "a Japanese listening course").replace(
    "English learners at about B1 level", "English-speaking learners of Japanese at about JLPT N4").replace(
    '"cefr": "one of A1-C2"', '"jlpt": "one of N5-N1"')

# An English learner reading English explanations needs no translation: the analysis is the words and
# what makes the sentence hard to catch by ear
EN_SENTENCE_PROMPT_EN = """You are an English teacher explaining dictation sentences to an English learner at about B1 level.
The input is JSON: context is the surrounding lines (only to help you understand, don't explain them), sentences are the sentences to explain (each with an index i).
For each sentence to explain, output:
- translation: always an empty string (the learner reads the sentence itself, so don't restate it)
- words: 0-4 words or phrases, each with
  word (as written), lemma (base form), pos (part of speech, short English abbreviation), ipa (IPA), meaning (a short, simple definition as used in this sentence)
  pick single words only from the sentence's candidates (common words were already removed); idioms or phrasal verbs made of common words (like figure out) may be listed
  if candidates is empty and there is no idiom, give an empty array; don't list names, places, fillers (um, uh), sound words or cut-off words
- note: one or two short sentences on what makes this sentence hard to catch or understand when listening: linking, weak forms, dropped sounds, fast or unclear speech, an idiom or an informal or tricky structure. Quote the exact words. Every sentence gets a note; for an easy one, point out its one trickiest sound.
Output JSON: {"items": [{"i": index, "translation": "", "words": [...], "note": "..."}]}, in the input order, JSON only."""

JA_SENTENCE_PROMPT_EN = """You are a Japanese teacher explaining dictation sentences to an English-speaking learner at about JLPT N4 (the subtitles may lack punctuation, with several sentences run together).
The input is JSON: context is the surrounding lines (only to help you understand, don't explain them), sentences are the sentences to explain (each with an index i).
For each sentence to explain, output:
- translation: a natural, accurate English translation
- words: 0-4 words or grammar points that are hard for an N4 learner, each with
  word (as written), lemma (dictionary form), pos (part of speech, in English), reading (hiragana; not needed for katakana words), meaning (what it means in this sentence, in English)
  don't list N5 basics (like 多い, 火曜日, メニュー) or names of people, places and shops
- note: optional, one sentence on grammar, politeness or a listening difficulty; an empty string if there is none
Output JSON: {"items": [{"i": index, "translation": "...", "words": [...], "note": "..."}]}, in the input order, JSON only."""

# (video language, explanation language) -> (overview prompt, sentence prompt)
PROMPTS = {
    ('en', 'zh'): (EN_OVERVIEW_PROMPT, EN_SENTENCE_PROMPT),
    ('ja', 'zh'): (JA_OVERVIEW_PROMPT, JA_SENTENCE_PROMPT),
    ('en', 'en'): (EN_OVERVIEW_PROMPT_EN, EN_SENTENCE_PROMPT_EN),
    ('ja', 'en'): (JA_OVERVIEW_PROMPT_EN, JA_SENTENCE_PROMPT_EN),
}
# The overview call starts with this line, then the subtitles
TITLE_LINE = {'zh': "标题：{title}", 'en': "Title: {title}"}
EN_WORD = re.compile(r"[A-Za-z][A-Za-z'-]*")
FILLERS = {'um', 'uh', 'er', 'erm', 'hmm', 'mm', 'ah', 'oh', 'huh', 'ha'}


class GenerationError(Exception):
    pass


def _chat(api_key, system, user):
    """One JSON-mode chat completion -> (parsed content, usage). Retries timeouts, 429 and 5xx.
    Thinking is off: for these explanations it adds 10-20 s of hidden reasoning before the first word
    (about 70% of the output tokens) without making them better."""
    for attempt in range(RETRIES + 1):
        try:
            resp = requests.post(API_URL, timeout=REQUEST_TIMEOUT_SECONDS,
                                 headers={"Authorization": f"Bearer {api_key}"},
                                 json={"model": MODEL, "temperature": 0.3, "response_format": {"type": "json_object"},
                                       "thinking": {"type": "disabled"},
                                       "messages": [{"role": "system", "content": system},
                                                    {"role": "user", "content": user}]})
            if resp.status_code == 429 or resp.status_code >= 500:
                raise GenerationError(f"DeepSeek returned {resp.status_code}")
            resp.raise_for_status()
            data = resp.json()
            return json.loads(data["choices"][0]["message"]["content"]), data.get("usage", {})
        except (requests.RequestException, GenerationError, ValueError, KeyError) as e:
            if attempt == RETRIES:
                raise GenerationError(f"DeepSeek call failed: {type(e).__name__}: {e}") from e
            time.sleep(2 * (attempt + 1))
    raise GenerationError("DeepSeek call failed")


def en_candidates(sentence):
    """Words a B1 learner may not know. Capitalized words mid-sentence are most likely names."""
    picked = []
    for pos, raw in enumerate(EN_WORD.findall(sentence)):
        word = re.sub(r"'s$", "", raw).strip("'-")
        if not word or (pos > 0 and word[0].isupper()):
            continue
        lower = word.lower()
        if lower in FILLERS or lower in picked:
            continue
        if NOISE_ZIPF <= zipf_frequency(lower, 'en') < COMMON_ZIPF:
            picked.append(lower)
    return picked


def _clean_words(words, language, seen):
    """Drop fillers, fragments and words already explained in the previous sentences."""
    cleaned = []
    for w in words if isinstance(words, list) else []:
        if not isinstance(w, dict) or not isinstance(w.get('word'), str) or not w.get('meaning'):
            continue
        key = (w.get('lemma') or w['word']).strip().lower()
        if not key or key in seen:
            continue
        if language == 'en':
            if key in FILLERS or (' ' not in key and zipf_frequency(key, 'en') < NOISE_ZIPF):
                continue
        seen.add(key)
        cleaned.append({k: w[k] for k in ('word', 'lemma', 'pos', 'ipa', 'reading', 'meaning') if w.get(k)})
        if len(cleaned) == MAX_WORDS_PER_SENTENCE:
            break
    return cleaned


def _clean_sentences(items, count, language):
    by_index = {item.get('i'): item for item in items if isinstance(item, dict)}
    seen, sentences = set(), []
    for i in range(count):
        item = by_index.get(i)
        if not item or not isinstance(item.get('translation'), str):
            sentences.append(None)
            continue
        # Explained again only if it hasn't come up in the last few sentences
        if i % BATCH == 0:
            seen = set()
        sentences.append({'translation': item['translation'].strip(),
                          'words': _clean_words(item.get('words'), language, seen),
                          'note': (item.get('note') or '').strip()})
    return sentences


def _clean_overview(overview, sentences_text):
    if not isinstance(overview, dict) or not isinstance(overview.get('summary'), str):
        raise GenerationError("Overview has no summary")
    text = "\n".join(sentences_text)
    vocabulary = []
    for v in overview.get('key_vocabulary') or []:
        if isinstance(v, dict) and v.get('word') and v.get('meaning'):
            # Keep the example only if it really is a line of the video
            example = v.get('example') if isinstance(v.get('example'), str) else ''
            if example and example.strip().rstrip('.!?。') not in text:
                example = ''
            vocabulary.append({'word': v['word'], 'meaning': v['meaning'], 'example': example})
    overview['key_vocabulary'] = vocabulary
    return overview


def generate(title, transcript, language, output_language='zh', api_key=None, on_progress=None):
    """{overview, sentences, usage, model} for a transcript. sentences has one entry per transcript item.
    on_progress(overview, sentences), if given, is called as the overview and each batch come back (cleaned,
    with None for sentences still pending), so a caller can show the first results early."""
    if language not in SUPPORTED_LANGUAGES:
        raise GenerationError(f"Unsupported language {language}")
    if output_language not in OUTPUT_LANGUAGES:
        raise GenerationError(f"Unsupported explanation language {output_language}")
    api_key = api_key or os.getenv('DEEPSEEK_API_KEY')
    if not api_key:
        raise GenerationError("DEEPSEEK_API_KEY is not set")
    overview_prompt, sentence_prompt = PROMPTS[(language, output_language)]
    texts = [item.get('transcript', '') for item in transcript]

    def overview_call():
        return _chat(api_key, overview_prompt, TITLE_LINE[output_language].format(title=title) + "\n\n" + "\n".join(texts))

    def batch_call(start):
        chunk = [{"i": start + j, "text": t} for j, t in enumerate(texts[start:start + BATCH])]
        if language == 'en':
            for item in chunk:
                item["candidates"] = en_candidates(item["text"])
        context = texts[max(0, start - 2):start] + ["…"] + texts[start + BATCH:start + BATCH + 2]
        return _chat(api_key, sentence_prompt, json.dumps({"context": context, "sentences": chunk}, ensure_ascii=False))

    overview, overview_usage = None, None
    batches = []
    with ThreadPoolExecutor(max_workers=PARALLEL_CALLS) as pool:
        # Submitted in order, so the first batches come back first
        futures = {pool.submit(overview_call): 'overview'}
        futures.update({pool.submit(batch_call, start): start for start in range(0, len(texts), BATCH)})
        for future in as_completed(futures):
            content, usage = future.result()
            if futures[future] == 'overview':
                overview, overview_usage = _clean_overview(content, texts), usage
            else:
                batches.append((content, usage))
            if on_progress:
                items = [item for c, _ in batches for item in (c.get('items') or [])]
                on_progress(overview, _clean_sentences(items, len(texts), language))

    items = [item for content, _ in batches for item in (content.get('items') or [])]
    usage = {}
    for u in [overview_usage] + [u for _, u in batches]:
        for k in ('prompt_tokens', 'completion_tokens', 'prompt_cache_hit_tokens'):
            usage[k] = usage.get(k, 0) + (u.get(k) or 0)
    return {'overview': overview, 'sentences': _clean_sentences(items, len(texts), language),
            'usage': usage, 'model': MODEL}
