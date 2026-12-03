"""Video difficulty level (1 easiest - 5 hardest) from the transcript, no AI involved.

Score = weighted speaking rate, sentence length and share of rare words, each scaled to [0, 1] over
the range seen in our English videos (5th-95th percentile, December 2026). Only English for now.
"""
import hashlib
import json
import re

from wordfreq import zipf_frequency

VERSION = 1
WORD = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")
# Below this Zipf frequency a word is rare for a learner (vocabulary=3.8, syllable=3.3)
RARE_ZIPF = 3.5
RANGES = {'wpm': (120, 200), 'words_per_sentence': (11.5, 19.5), 'rare_ratio': (0.015, 0.09)}
WEIGHTS = {'wpm': 0.35, 'words_per_sentence': 0.25, 'rare_ratio': 0.40}
LEVEL_CUTOFFS = (0.25, 0.42, 0.58, 0.75)
MIN_WORDS = 30


def transcript_hash(transcript_json):
    return hashlib.md5(transcript_json.encode()).hexdigest()


def _features(transcript):
    words = content_words = rare = sentences = 0
    speech_seconds = 0.0
    for item in transcript:
        found = WORD.findall(item.get('transcript', ''))
        if not found:
            continue
        sentences += 1
        words += len(found)
        speech_seconds += max(0.0, float(item.get('end', 0)) - float(item.get('start', 0)))
        for i, word in enumerate(found):
            if i > 0 and word[0].isupper():  # most likely a name
                continue
            content_words += 1
            if zipf_frequency(word.lower(), 'en') < RARE_ZIPF:
                rare += 1
    if words < MIN_WORDS or speech_seconds <= 0 or not content_words:
        return None
    return {'wpm': words / speech_seconds * 60, 'words_per_sentence': words / sentences,
            'rare_ratio': rare / content_words}


def grade(transcript, language):
    """{level, wpm, words_per_sentence, rare_ratio} or None if the video can't be graded."""
    if language != 'en':
        return None
    features = _features(transcript)
    if not features:
        return None
    score = sum(WEIGHTS[k] * min(1.0, max(0.0, (features[k] - lo) / (hi - lo))) for k, (lo, hi) in RANGES.items())
    return {'level': 1 + sum(score >= cutoff for cutoff in LEVEL_CUTOFFS),
            'wpm': round(features['wpm']), 'words_per_sentence': round(features['words_per_sentence'], 1),
            'rare_ratio': round(features['rare_ratio'], 3)}


def cached_grade(video_data, language):
    """(grade or None, new 'difficulty' field value or None if the stored one is still current).

    The stored value remembers the transcript hash and VERSION, so edits and threshold changes regrade.
    """
    transcript_json = video_data.get('transcript')
    if not transcript_json:
        return None, None
    key = f"{VERSION}:{language}:{transcript_hash(transcript_json)}"
    try:
        stored = json.loads(video_data.get('difficulty') or 'null')
    except json.JSONDecodeError:
        stored = None
    if isinstance(stored, dict) and stored.get('key') == key:
        return stored.get('grade'), None
    result = grade(json.loads(transcript_json), language)
    return result, json.dumps({'key': key, 'grade': result})
