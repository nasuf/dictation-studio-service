"""Generate a video's AI insights with DeepSeek: an overview plus translation, words and a note per sentence.

Sentences go in batches of BATCH with two sentences of context on each side, in parallel.
English candidate words are picked by frequency first, so the model doesn't explain everyday words.
"""
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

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

EN_OVERVIEW_PROMPT = """你是英语听力课程的编辑，学习者是母语为中文的英语学习者。
根据下面这个视频的完整字幕，输出 JSON：
{
  "summary_zh": "3-4 句中文内容概要",
  "topics": ["2-4 个话题标签，中文"],
  "key_vocabulary": [{"word": "原文中的词或短语", "meaning_zh": "中文释义", "example": "字幕里出现的原句，逐字照抄"}],
  "difficulty": {"cefr": "A1-C2 之一", "reason_zh": "一句话说明（语速、词汇、句式）"},
  "listening_tips_zh": ["2-3 条听这段视频时的听力提示，比如连读、口音、口语化表达"]
}
key_vocabulary 给 8-12 个最值得学的。只输出 JSON。"""

JA_OVERVIEW_PROMPT = EN_OVERVIEW_PROMPT.replace("英语听力", "日语听力").replace("英语学习者", "日语学习者").replace(
    '"cefr": "A1-C2 之一"', '"jlpt": "N5-N1 之一"')

EN_SENTENCE_PROMPT = """你是英语老师，给母语为中文、水平约 B1 的学习者讲解听写句子。
输入是一个 JSON：context 是前后文（仅供理解，不要讲解），sentences 是要讲解的句子（带编号 i）。
对每个要讲解的句子输出：
- translation_zh：自然、准确的中文翻译（不要逐字直译）
- words：0-4 个词/短语，每个含
  word（原文形式）、lemma（原形）、pos（词性，英文缩写）、ipa（国际音标）、meaning_zh（在这句话里的意思）
  单词只能从该句的 candidates 里选（已按词频去掉常见词）；常见词组成的习语或短语动词（如 figure out）可以列
  candidates 为空且没有习语时，words 给空数组；人名地名、语气词（um、uh）、拟声词和不完整的词不要列
- note_zh：可选，一句语法、口语或听力难点说明（如连读、省略、习语）；没有就给空字符串
输出 JSON：{"items": [{"i": 编号, "translation_zh": "...", "words": [...], "note_zh": "..."}]}，顺序与输入一致，只输出 JSON。"""

JA_SENTENCE_PROMPT = """你是日语老师，给母语为中文、水平约 N4 的学习者讲解听写句子（字幕可能没有标点，几句连在一起）。
输入是一个 JSON：context 是前后文（仅供理解，不要讲解），sentences 是要讲解的句子（带编号 i）。
对每个要讲解的句子输出：
- translation_zh：自然、准确的中文翻译
- words：0-4 个对 N4 学习者有难度的词/语法，每个含
  word（原文形式）、lemma（辞书形）、pos（词性，中文）、reading（平假名读音，片假名词不用给）、meaning_zh（在这句话里的意思）
  N5 基础词（如 多い、火曜日、メニュー）不要列；与中文同形同义的汉字词不要列；人名地名店名不要列
- note_zh：可选，一句语法、敬语或听力难点说明；没有就给空字符串
输出 JSON：{"items": [{"i": 编号, "translation_zh": "...", "words": [...], "note_zh": "..."}]}，顺序与输入一致，只输出 JSON。"""

PROMPTS = {'en': (EN_OVERVIEW_PROMPT, EN_SENTENCE_PROMPT), 'ja': (JA_OVERVIEW_PROMPT, JA_SENTENCE_PROMPT)}
EN_WORD = re.compile(r"[A-Za-z][A-Za-z'-]*")
FILLERS = {'um', 'uh', 'er', 'erm', 'hmm', 'mm', 'ah', 'oh', 'huh', 'ha'}


class GenerationError(Exception):
    pass


def _chat(api_key, system, user):
    """One JSON-mode chat completion -> (parsed content, usage). Retries timeouts, 429 and 5xx."""
    for attempt in range(RETRIES + 1):
        try:
            resp = requests.post(API_URL, timeout=REQUEST_TIMEOUT_SECONDS,
                                 headers={"Authorization": f"Bearer {api_key}"},
                                 json={"model": MODEL, "temperature": 0.3, "response_format": {"type": "json_object"},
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
        if not isinstance(w, dict) or not isinstance(w.get('word'), str) or not w.get('meaning_zh'):
            continue
        key = (w.get('lemma') or w['word']).strip().lower()
        if not key or key in seen:
            continue
        if language == 'en':
            if key in FILLERS or (' ' not in key and zipf_frequency(key, 'en') < NOISE_ZIPF):
                continue
        seen.add(key)
        cleaned.append({k: w[k] for k in ('word', 'lemma', 'pos', 'ipa', 'reading', 'meaning_zh') if w.get(k)})
        if len(cleaned) == MAX_WORDS_PER_SENTENCE:
            break
    return cleaned


def _clean_sentences(items, count, language):
    by_index = {item.get('i'): item for item in items if isinstance(item, dict)}
    seen, sentences = set(), []
    for i in range(count):
        item = by_index.get(i)
        if not item or not isinstance(item.get('translation_zh'), str):
            sentences.append(None)
            continue
        # Explained again only if it hasn't come up in the last few sentences
        if i % BATCH == 0:
            seen = set()
        sentences.append({'translation_zh': item['translation_zh'].strip(),
                          'words': _clean_words(item.get('words'), language, seen),
                          'note_zh': (item.get('note_zh') or '').strip()})
    return sentences


def _clean_overview(overview, sentences_text):
    if not isinstance(overview, dict) or not isinstance(overview.get('summary_zh'), str):
        raise GenerationError("Overview has no summary")
    text = "\n".join(sentences_text)
    vocabulary = []
    for v in overview.get('key_vocabulary') or []:
        if isinstance(v, dict) and v.get('word') and v.get('meaning_zh'):
            # Keep the example only if it really is a line of the video
            example = v.get('example') if isinstance(v.get('example'), str) else ''
            if example and example.strip().rstrip('.!?。') not in text:
                example = ''
            vocabulary.append({'word': v['word'], 'meaning_zh': v['meaning_zh'], 'example': example})
    overview['key_vocabulary'] = vocabulary
    return overview


def generate(title, transcript, language, api_key=None):
    """{overview, sentences, usage, model} for a transcript. sentences has one entry per transcript item."""
    if language not in SUPPORTED_LANGUAGES:
        raise GenerationError(f"Unsupported language {language}")
    api_key = api_key or os.getenv('DEEPSEEK_API_KEY')
    if not api_key:
        raise GenerationError("DEEPSEEK_API_KEY is not set")
    overview_prompt, sentence_prompt = PROMPTS[language]
    texts = [item.get('transcript', '') for item in transcript]

    def overview_call():
        return _chat(api_key, overview_prompt, f"标题：{title}\n\n" + "\n".join(texts))

    def batch_call(start):
        chunk = [{"i": start + j, "text": t} for j, t in enumerate(texts[start:start + BATCH])]
        if language == 'en':
            for item in chunk:
                item["candidates"] = en_candidates(item["text"])
        context = texts[max(0, start - 2):start] + ["…"] + texts[start + BATCH:start + BATCH + 2]
        return _chat(api_key, sentence_prompt, json.dumps({"context": context, "sentences": chunk}, ensure_ascii=False))

    with ThreadPoolExecutor(max_workers=PARALLEL_CALLS) as pool:
        overview_future = pool.submit(overview_call)
        batch_futures = [pool.submit(batch_call, start) for start in range(0, len(texts), BATCH)]
        overview, overview_usage = overview_future.result()
        batches = [f.result() for f in batch_futures]

    items = [item for content, _ in batches for item in (content.get('items') or [])]
    usage = {}
    for u in [overview_usage] + [u for _, u in batches]:
        for k in ('prompt_tokens', 'completion_tokens', 'prompt_cache_hit_tokens'):
            usage[k] = usage.get(k, 0) + (u.get(k) or 0)
    return {'overview': _clean_overview(overview, texts), 'sentences': _clean_sentences(items, len(texts), language),
            'usage': usage, 'model': MODEL}
