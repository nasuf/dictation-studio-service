"""AI summary of one dictation attempt, written in the user's explanation language.

The client grades the attempt (utils/grading.ts) and sends the sentences the user got wrong plus
the weak-point tallies it computed; this turns that into a short, encouraging study note. The
analysis itself is shared by everyone; only this written summary sits behind the AI pack.
"""
import logging
import os

from insights.generator import MODEL, GenerationError, _chat

logger = logging.getLogger(__name__)

# Language code -> what to tell the model to write in. Everything else falls back to English.
OUTPUT_LANGUAGES = {
    'en': 'English',
    'zh': 'Simplified Chinese (简体中文)',
    'zhTraditional': 'Traditional Chinese (繁體中文)',
    'ja': 'Japanese (日本語)',
    'ko': 'Korean (한국어)',
}

# Weak-point keys the client may send, with a short gloss so the model knows what each means
WEAK_POINTS = {
    'functionWords': 'small function words (articles, prepositions, auxiliaries)',
    'wordEndings': 'word endings such as -s, -ed, -ing',
    'contractions': "contractions (it's, they're, would've)",
    'numbers': 'numbers, dates and quantities',
    'nearMisses': 'words heard almost right but misspelled',
    'longWords': 'long or uncommon words',
    'fastSentences': 'sentences spoken quickly',
}

MAX_WRONG_SENTENCES = 12

SYSTEM = """You are a supportive language-listening coach. A learner just finished a dictation
exercise. You are given a tally of the kinds of mistakes they made (how many words they left out,
not having heard them, and how many they wrote but got wrong), and the sentences they got wrong (the
correct text and what they typed) as evidence. Write a short, specific, encouraging review of the
whole attempt: where this learner is weak overall. They have already seen each sentence's mistakes
one by one, so do not walk through sentences or list their mistakes again.

Reply with a JSON object with exactly these keys:
- "summary": 2-3 sentences naming what the learner did well and the clearest pattern across their
  mistakes, including whether they mostly didn't hear words or mostly heard them but wrote them
  wrong. Quote at most one or two words as examples. Do not invent mistakes.
- "tips": an array of 2-4 short, actionable listening or study tips, each tied to a weak point above.
- "encouragement": one short closing sentence.

Write every value in {language}. Keep it concise and warm, never condescending. Do not use markdown."""


def _build_user_message(title, level, wrong, weak_points, left_out=None, written_wrong=None,
                        weak_points_left_out=None):
    lines = []
    if title:
        lines.append(f"Video title: {title}")
    if level:
        lines.append(f"Difficulty level: {level} of 5")
    if left_out or written_wrong:
        lines.append(f"Words left out (not heard): {left_out or 0}; words written but wrong: {written_wrong or 0}")
    weak_points_left_out = weak_points_left_out or {}

    def count_of(key, count):
        missed = weak_points_left_out.get(key)
        if key == 'fastSentences' or not isinstance(missed, int) or not 0 <= missed <= count:
            return f"{count}"
        return f"{count} ({missed} left out, {count - missed} written wrong)"
    tally = [f"- {WEAK_POINTS[key]}: {count_of(key, count)}" for key, count in weak_points.items()
             if key in WEAK_POINTS and count]
    if tally:
        lines.append("Mistake tally:")
        lines.extend(tally)
    if wrong:
        lines.append("\nSentences the learner got wrong (correct / typed), as evidence only:")
        for item in wrong[:MAX_WRONG_SENTENCES]:
            correct = (item.get('correct') or '').strip()
            typed = (item.get('typed') or '').strip()
            if correct:
                lines.append(f"- Correct: {correct}\n  Typed: {typed or '(left blank)'}")
    return "\n".join(lines)


def generate_dictation_summary(title, level, wrong, weak_points, ui_language, api_key=None, left_out=None,
                               written_wrong=None, weak_points_left_out=None):
    """{summary, tips, encouragement, usage, model} for one attempt, written in ui_language."""
    api_key = api_key or os.getenv('DEEPSEEK_API_KEY')
    if not api_key:
        raise GenerationError("DEEPSEEK_API_KEY is not set")
    language = OUTPUT_LANGUAGES.get(ui_language, OUTPUT_LANGUAGES['en'])
    system = SYSTEM.replace('{language}', language)
    user = _build_user_message(title, level, wrong or [], weak_points or {}, left_out, written_wrong,
                               weak_points_left_out)
    parsed, usage = _chat(api_key, system, user)
    summary = (parsed.get('summary') or '').strip()
    if not summary:
        raise GenerationError('The summary came back empty')
    tips = [str(tip).strip() for tip in (parsed.get('tips') or []) if str(tip).strip()]
    return {
        'summary': summary,
        'tips': tips[:4],
        'encouragement': (parsed.get('encouragement') or '').strip(),
        'usage': usage,
        'model': MODEL,
    }
