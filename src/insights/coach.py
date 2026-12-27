"""Measure practice and select real listening exercises. Neither operation calls an LLM."""
import json
import math
import re
import unicodedata
from uuid import UUID

from content import repository as videos
from content.difficulty import transcript_hash
from content.errors import ContentError
from content.transcript_versions import for_learner
from insights import coach_repository as repo, european_cues, guide
from insights.listening_diagnosis import CAUSES
from payments import entitlements
from users import repository as users

CUES = {
    'direction': r"\b(?:increas|decreas|ris|fall|rose|fell|gain|los|higher|lower|grew|grow|drop)\w*\b|増加|增加|減少|减少|上昇|上升|下降|増え|減っ|증가|감소|상승|하락",
    'negation': r"\b(?:no|not|never|none|neither|cannot|without)\b|n['’]t\b|ない|ません|没有|沒有|[不没沒未]|않|없|못|아니",
    'degree': r"\b(?:almost|nearly|only|all|every|always|most|least|few|probably|barely)\b|只有|非常|大約|大约|ほとんど|だけ|少し|모두|거의|매우",
    'relations': r"\b(?:because|therefore|although|despite|however|unless|until|before|after|between|by|to)\b|但是|因为|因為|所以|如果|然而|しかし|だから|하지만|그래서",
    'time': r"\b(?:\w+day|today|tomorrow|morning|afternoon|early|later|already|weekend)\b|[昨今明][天日]|[年月日時时]|어제|오늘|내일",
    'numbers': r"\d|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million)\b|[十百千万萬億亿]",
    'functionWords': r"\b(?:a|the|to|of|in|on|at|for|from|with|by|as|into|and|or|if)\b",
    'wordEndings': r"\b[a-z]{3,}(?:ies|es|s|ed|ing)\b",
    'contractions': r"['’](?:s|ve|ll|d|re|m|t)\b",
    'longWords': r"\b[a-z]{8,}\b",
    # Not the first word of a sentence
    'entities': r"(?-i:(?<![.!?…:])\s[A-Z][a-z]{2,}\b)",
}
PATTERNS = {k: re.compile(v, re.I) for k, v in CUES.items()}
SKILLS = set(CUES) | {'nearMisses', 'fastSentences'}


def matches(row: dict, skill: str, language: str | None = None) -> bool:
    text = str(row.get('transcript') or '')
    if skill == 'fastSentences':
        try:
            seconds = float(row['end']) - float(row['start'])
        except (KeyError, TypeError, ValueError):
            return False
        return 0 < seconds <= len(text.split()) / 3
    if language in european_cues.LANGUAGES:
        return european_cues.matches(text, skill, language)
    return skill in PATTERNS and bool(PATTERNS[skill].search(text))


def level_of(video: dict) -> int | None:
    try:
        value = ((json.loads(video.get('difficulty') or '{}') or {}).get('grade') or {}).get('level')
        return value if type(value) is int and 1 <= value <= 5 else None
    except (ValueError, AttributeError):
        return None


def _int(n: object, low: int, high: int) -> int:
    if type(n) is not int or not low <= n <= high:
        raise ContentError('Invalid practice measurement', 400)
    return n


def _skills(keys: object) -> list[str]:
    if not isinstance(keys, list) or len(keys) > len(SKILLS) or any(
            not isinstance(k, str) or k not in SKILLS for k in keys):
        raise ContentError('Invalid skill', 400)
    return sorted(set(keys))


def _public(channel: str, video: str) -> tuple[dict, dict]:
    ch, item = videos.get_channel(channel), videos.get_video(channel, video)
    if not ch or not item or ch.get('visibility') != 'public' or item.get('visibility') != 'public':
        raise ContentError('Video unavailable', 404)
    return ch, item


def record(email: str, channel: str, video: str, data: dict) -> dict:
    events = data.get('events')
    version = data.get('transcriptVersion')
    if not isinstance(events, list) or not 1 <= len(events) <= 32 or not isinstance(version, str):
        raise ContentError('Invalid practice batch', 400)
    ch, item = _public(channel, video)
    item = for_learner(email, channel, video, item, bind=False, expected=version)
    rows = json.loads(item['transcript'])
    sentences = [row.get('transcript', '') for row in rows]
    clean = clean_events(events, sentences)
    language = ch.get('language') or 'en'
    candidate = repo.record(email, channel, video, version, language, level_of(item), clean,
                            lines=sum(bool(text.strip()) for text in sentences))
    if candidate:
        from insights import listening_reports
        if listening_reports.on_measurement(email, language, finished=candidate == 'finished'):
            return {'saved': True, 'reportPending': True}
    return {'saved': True}


def _contrast(value: object) -> str:
    if not isinstance(value, str) or len(value) > 56:
        return ''
    value = ' '.join(unicodedata.normalize('NFKC', value).replace('’', "'").split()).lower()
    if not value or len(value.split()) > 4 or len(value) > 56:
        return ''
    if not all(ch.isalnum() or ch in " '-.,%$€£¥°" or unicodedata.category(ch).startswith('M') for ch in value):
        return ''
    return value if any(ch.isalnum() for ch in value) else ''


def _observed_words(items: object, original: str) -> list | None:
    if not isinstance(items, list):
        return None
    verified = {}
    for item in items[:10]:
        if not isinstance(item, dict):
            continue
        word = _contrast(item.get('word'))
        typed = _contrast(item.get('typed'))
        if not word or word == typed or not guide.occurrence(unicodedata.normalize('NFKC', original), word):
            continue
        verified[word] = {'word': word, **({'typed': typed} if typed else {})}
    return list(verified.values())


def _details(value: object, second: bool) -> dict | None:
    """The client's counts, or None when they don't add up: the score alone is still worth keeping."""
    if not isinstance(value, dict):
        return None

    def whole(number: object, high: int) -> bool:
        return type(number) is int and 0 <= number <= high

    words, gap, ok, counted = (value.get(k) for k in ('words', 'gap', 'ok', 'skills'))
    causes = value.get('causes')
    if (not whole(words, 1000) or not words or not whole(gap, words) or not whole(ok, words - gap)
            or type(value.get('done')) is not bool or not isinstance(counted, dict) or not isinstance(causes, list)):
        return None
    kept = {}
    for key, pair in counted.items():
        if key not in SKILLS or not isinstance(pair, list) or len(pair) != 2 or not whole(pair[1], 1000) or not whole(
                pair[0], pair[1]):
            return None
        kept[key] = pair
    result = dict(words=words, gap=gap, ok=ok, done=value['done'], skills=kept,
                  causes=[c for c in CAUSES if c in causes])
    if whole(value.get('plays'), 10_000) and value['plays']:
        result['plays'] = min(value['plays'], 99)
    rate = value.get('rate')
    if type(rate) in (int, float) and 0.25 <= rate <= 2:
        result['rate'] = rate
    if second:
        result['second'] = True
    return result


def clean_events(events: list, sentences: list[str]) -> list:
    clean = []
    for e in events:
        try:
            event_id = str(UUID(e['id']))
        except (ValueError, TypeError, AttributeError, KeyError):
            raise ContentError('Invalid practice ID', 400) from None
        keys = _skills(e.get('keys'))
        errors = _skills(e.get('errors'))
        if not set(errors).issubset(keys):
            raise ContentError('Invalid practice errors', 400)
        idx = _int(e.get('index'), 0, len(sentences)-1)
        if not sentences[idx].strip():
            raise ContentError('Empty caption', 400)
        details = e.get('details')
        # Heard again before the subtitle was shown. Never a first answer, whatever the client says.
        second = isinstance(details, dict) and details.get('second') is True
        clean.append(dict(id=event_id, idx=idx, mode='words', details=_details(details, second),
                          wrong_words=_observed_words(e.get('wrongWords'), sentences[idx]),
                          units=_int(e.get('units'), 1, 5000), score=_int(e.get('score'), 0, 100),
                          skills=keys, errors=errors, impact=e.get('impact') is True, review=e.get('review') is True or second))
    return clean


def filters(args) -> tuple[str | None, int | None]:
    lang = args.get('language') or None
    level = args.get('level') or None
    if (lang and lang not in ('en', 'zh', 'ja', 'ko', 'de', 'es', 'fr')) or (level and level not in ('1','2','3','4','5')):
        raise ContentError('Invalid practice filter', 400)
    return lang, int(level) if level else None


def profile(email: str, args) -> dict:
    language, level = filters(args)
    days = args.get('days', '30')
    offset = args.get('offset', '0')
    if days not in ('7', '30', '90') or not re.fullmatch(r'[0-9]{1,7}', offset):
        raise ContentError('Invalid period', 400)
    full = entitlements.has_ai(email)
    empty = dict(sentences=0, videos=0, wordVideos=0, accuracy=None, skills={},
                 semantic=dict(count=0, main_idea=None, details=None, accuracy=None))
    result: dict = dict(full=full, days=int(days), first=empty, review=empty, previous=empty,
                  reports=repo.history(email, int(offset)))
    result['hasMore'] = len(result['reports']) > 20
    result['reports'] = result['reports'][:20]
    if full:
        for row in repo.stats(email, int(days), language, level):
            key = row.pop('bucket')
            result[key] = row
    return result


def _card(ch: str, vid: str, video: dict, index: int, row: dict, key: str | None, fresh: bool,
          language: str | None = None) -> dict | None:
    try:
        start, end = float(row['start']), float(row['end'])
    except (TypeError, ValueError, KeyError):
        return None
    if not (math.isfinite(end) and 0 <= start < end) or not (row.get('transcript') or '').strip():
        return None
    return dict(channelId=ch, videoId=vid, title=video.get('title', ''), index=index, start=start, end=end,
                transcript=row['transcript'], transcriptVersion=transcript_hash(video['transcript']),
                skill=key, fresh=fresh, language=language)


def _alternatives(email: str, channel: str, video: str, language: str, skill: str, level: int | None,
                  limit: int, excluded: set[str]) -> list:
    """A small scan of public same-language material. Never disclose private channels or bind a new edition."""
    opened = json.loads(users.get_user_data(email).get('dictation_progress') or '{}')
    seen = repo.seen_videos(email)
    channels = [c for c, info in videos.iter_channels()
                if info.get('visibility') == 'public' and info.get('language') == language]
    channels.sort(key=lambda c: c != channel)
    pool = []
    for ch in channels[:8]:
        ids = json.loads(videos.get_channel(ch).get('videos') or '[]')
        for vid in ids[-30:]:
            if vid == video or f'{ch}:{vid}' in opened:
                continue
            pool.append((ch, vid))
    pool.sort(key=lambda pair: pair[0] != channel)
    result = []
    for ch, vid in pool[:24]:
        try:
            _, item = _public(ch, vid)
            if not item.get('transcript') or (level and level_of(item) != level):
                continue
            # No practice in an earlier edition or an already studied video.
            if (ch, vid) in seen:
                continue
            for idx, row in enumerate(json.loads(item['transcript'])[:180]):
                if row.get('transcript') in excluded or not matches(row, skill, language):
                    continue
                card = _card(ch, vid, item, idx, row, skill, True, language)
                if card:
                    result.append(card)
                    excluded.add(card['transcript'])
                    break
            if len(result) >= limit:
                break
        except (ContentError, ValueError):
            continue
    return result


def drills(email: str, args) -> dict:
    if not entitlements.has_ai(email):
        raise ContentError('AI access required', 403)
    lang, level = filters(args)
    skill = args.get('skill') or None
    minutes = args.get('minutes', '5')
    if (skill and skill not in SKILLS) or minutes not in ('5', '10', '15'):
        raise ContentError('Invalid drill options', 400)
    count = int(minutes)
    items, cache, excluded = [], {}, set()
    queue = repo.queue(email, skill, lang, level)
    for event in queue:
        ch, vid = event['channel_id'], event['video_id']
        if lang and event['language'] != lang:
            continue
        try:
            if (ch, vid) not in cache:
                _, source = _public(ch, vid)
                video = for_learner(email, ch, vid, source, bind=False)
                cache[ch, vid] = (video, json.loads(video['transcript']))
            video, rows = cache[ch, vid]
            if transcript_hash(video['transcript']) != event['transcript_hash']:
                continue
            idx = event['sentence_index']
            key = skill or next(iter(event['errors']), None)
            item = _card(ch, vid, video, idx, rows[idx], key, False, event['language'])
            if item and item['transcript'] not in excluded:
                excluded.add(item['transcript'])
                items.append(item)
                lang = event['language']
        except (ContentError, ValueError, IndexError, KeyError):
            continue
        if len(items) >= count:
            break
    if items and items[0]['skill'] and lang:
        anchor = items[0]
        fresh = _alternatives(email, anchor['channelId'], anchor['videoId'], lang, anchor['skill'],
                              level, max(1, count//3), excluded)
        items = items[:count-len(fresh)] + fresh
    return {'items': items}
