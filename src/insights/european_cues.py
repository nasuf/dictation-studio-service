"""Find German, Spanish and French lines that practise a skill.

The word lists are the ones the web app sorts mistakes with (utils/europeanLanguages.ts), copied here by
scripts/build_history_grader.sh. Like coach.CUES, they pick practice material and never judge an answer.
"""
import json
import re
import unicodedata
from pathlib import Path

_CUES = {
    language: {cue: words if isinstance(words, str) else frozenset(words) for cue, words in cues.items()}
    for language, cues in json.loads(Path(__file__).with_suffix('.json').read_text()).items()
}
LANGUAGES = tuple(_CUES)
_WORD = re.compile(r"[^\W\d_]+(?:['\u2019-][^\W\d_]+)*")
_ELIDED = re.compile(r"\b(?:[cdjlmnst]|qu|jusqu|lorsqu|puisqu)['\u2019][^\W\d_]", re.I)
_NAME = re.compile(r"[^\W\d_][,;:]?\s+(?-i:[A-Z\u00c0-\u00de])[^\W\d_]{2,}")
_LONG = {'de': 11, 'es': 9, 'fr': 9}


def fold(word: str) -> str:
    """The form the lists are in: no case, no accents."""
    plain = ''.join(c for c in unicodedata.normalize('NFD', word.lower()) if not unicodedata.combining(c))
    return plain.replace('\u00df', 'ss').replace('\u0153', 'oe').replace('\u00e6', 'ae').replace('\u2019', "'")


def matches(text: str, key: str, language: str) -> bool:
    """Whether a line has something of this skill to practise."""
    if key == 'contractions':
        return language == 'fr' and bool(_ELIDED.search(text))
    if key == 'entities':
        return language != 'de' and bool(_NAME.search(text))
    if key == 'numbers' and re.search(r'\d', text):
        return True
    whole = [fold(word) for word in _WORD.findall(text)]
    words = {part for word in whole for part in (word, *re.split(r"['-]", word))}
    if key == 'longWords':
        return any(len(word) >= _LONG[language] for word in words)
    cues = _CUES[language]
    if key == 'wordEndings':
        return any(len(word) >= 4 and re.search(cues['inflected'], word) for word in words)
    listed = cues.get(key)
    return isinstance(listed, frozenset) and not words.isdisjoint(listed)
