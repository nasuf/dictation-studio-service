"""Video difficulty level (1 easiest - 5 hardest). English videos are measured, with no AI involved; for the others
a level a model estimated from the title and subtitles is used, when the video has one (ESTIMATE).

Four measures, each scaled to [0, 1] over the range seen in our English videos (5th-95th percentile,
December 2026):
- words_per_sentence: words in a sentence as it was written, up to its full stop. Not words per dictation
  step: steps are cut to suit the level, so their length says nothing about the video
- wpm: speaking rate. From the audio when known (the video's audio_metrics, see jobs.regrade_difficulty:
  words Whisper heard over the time they take, music and long silences left out). Otherwise the median
  of the sentences' rates, scaled to the audio measure, so one pause or song doesn't slow a whole video
- rare_ratio: share of rare words, names left out
- clarity: share of the words Whisper heard (accent, noise, overlapping voices, music); unknown is typical
The level cutoffs keep the share of videos each level had when they were set. Levels compare English videos
with each other: level 1 is the easiest we have, not a beginner's course.
"""
import hashlib
import json
import re
import statistics

from wordfreq import zipf_frequency

VERSION = 3
# The video hash field with the estimated level of a video that is not in English: "1" to "5"
ESTIMATE = 'level_estimate'
WORD = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")
SENTENCE_END = re.compile(r'(?:(?<=[.?!…])|(?<=[.?!…]["”’»)\]]))\s+')
# Longer than this is text without punctuation, whose sentences cannot be told apart
MAX_SENTENCE_WORDS = 40
# Below this Zipf frequency a word is rare for a learner (vocabulary=3.8, syllable=3.3)
RARE_ZIPF = 3.5
# (easiest, hardest): clarity runs backwards, a higher share heard is easier
RANGES = {'words_per_sentence': (9.6, 23.3), 'wpm': (137, 202), 'rare_ratio': (0.013, 0.09),
          'clarity': (0.997, 0.957)}
WEIGHTS = {'words_per_sentence': 0.25, 'wpm': 0.35, 'rare_ratio': 0.25, 'clarity': 0.15}
LEVEL_CUTOFFS = (0.319, 0.378, 0.426, 0.526)
# The median sentence rate of a transcript times this is about the rate measured on the audio
TEXT_TO_AUDIO_WPM = 1.04
TYPICAL_CLARITY = 0.985
# A sentence's own rate needs enough words and time to mean anything
RATE_MIN_WORDS, RATE_MIN_SECONDS = 4, 0.5
MIN_WORDS = 30


def transcript_hash(transcript_json):
    return hashlib.md5(transcript_json.encode()).hexdigest()


def _features(transcript):
    words = 0
    rates = []
    for item in transcript:
        found = WORD.findall(item.get('transcript', ''))
        words += len(found)
        seconds = float(item.get('end', 0)) - float(item.get('start', 0))
        if len(found) >= RATE_MIN_WORDS and seconds >= RATE_MIN_SECONDS:
            rates.append(len(found) / seconds * 60)

    # The rest is read from the whole text, so cutting it into other steps changes nothing
    text = ' '.join(item.get('transcript', '') for item in transcript)
    sentences = [found for part in SENTENCE_END.split(text) if (found := WORD.findall(part))]
    content = [word for found in sentences for i, word in enumerate(found)
               if i == 0 or not word[0].isupper()]  # a capital inside a sentence is most likely a name
    if words < MIN_WORDS or not rates or not content:
        return None
    rare = sum(zipf_frequency(word.lower(), 'en') < RARE_ZIPF for word in content)
    return {'text_wpm': statistics.median(rates), 'words_per_sentence': min(words / len(sentences), MAX_SENTENCE_WORDS),
            'rare_ratio': rare / len(content)}


def _scaled(value, low, high):
    return min(1.0, max(0.0, (value - low) / (high - low)))


def grade(transcript, language, audio=None, estimate=None):
    """{level, score, wpm, words_per_sentence, rare_ratio, clarity, from_audio}, for other languages than
    English {level, estimated}, or None if the video can't be graded. audio: {wpm, clarity} measured on the
    video's audio, if known. estimate: the ESTIMATE field."""
    if language != 'en':
        return {'level': int(estimate), 'estimated': True} if estimate in ('1', '2', '3', '4', '5') else None
    features = _features(transcript)
    if not features:
        return None
    audio_wpm, clarity = (audio.get('wpm'), audio.get('clarity')) if audio else (None, None)
    from_audio = bool(audio_wpm and clarity)
    measures = {'words_per_sentence': features['words_per_sentence'], 'rare_ratio': features['rare_ratio'],
                'wpm': audio_wpm if audio_wpm and clarity else features['text_wpm'] * TEXT_TO_AUDIO_WPM,
                'clarity': clarity if audio_wpm and clarity else TYPICAL_CLARITY}
    score = sum(WEIGHTS[k] * _scaled(measures[k], *RANGES[k]) for k in WEIGHTS)
    return {'level': 1 + sum(score >= cutoff for cutoff in LEVEL_CUTOFFS), 'score': round(score, 3),
            'wpm': round(measures['wpm']), 'words_per_sentence': round(measures['words_per_sentence'], 1),
            'rare_ratio': round(measures['rare_ratio'], 3),
            'clarity': round(measures['clarity'], 3) if from_audio else None, 'from_audio': from_audio}


def stored_grade(video_data, language):
    """(grade or None, whether it can be used) from the 'difficulty' field alone, without the transcript.

    Safe because publishing a changed transcript removes the field (content/transcript_versions.py).
    """
    try:
        stored = json.loads(video_data.get('difficulty') or 'null')
    except json.JSONDecodeError:
        return None, False
    if isinstance(stored, dict) and str(stored.get('key')).startswith(f"{VERSION}:{language}:"):
        return stored.get('grade'), True
    return None, False


def cached_grade(video_data, language):
    """(grade or None, new 'difficulty' field value or None if the stored one is still current).

    The stored value remembers VERSION and the hashes of the transcript and the audio metrics, so
    edits, new audio metrics and threshold changes regrade.
    """
    transcript_json = video_data.get('transcript')
    if not transcript_json:
        return None, None
    audio_json = video_data.get('audio_metrics') or ''
    estimate = video_data.get(ESTIMATE) if language != 'en' else None
    key = f"{VERSION}:{language}:{transcript_hash(transcript_json)}:{transcript_hash(audio_json) if audio_json else '-'}"
    if estimate:
        key += f':{estimate}'
    try:
        stored = json.loads(video_data.get('difficulty') or 'null')
    except json.JSONDecodeError:
        stored = None
    if isinstance(stored, dict) and stored.get('key') == key:
        return stored.get('grade'), None
    try:
        audio = json.loads(audio_json) if audio_json else None
    except json.JSONDecodeError:
        audio = None
    result = grade(json.loads(transcript_json), language, audio if isinstance(audio, dict) else None, estimate)
    return result, json.dumps({'key': key, 'grade': result})
