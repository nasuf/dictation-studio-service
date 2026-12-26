"""Meaning-point labels for newly graded and legacy retellings.

A single evidenced proposition gets one label. Do not infer a missing number
from an unrelated number elsewhere in the same sentence.
"""

import re
import unicodedata

from insights import european_cues

POINT_CATEGORIES = (
    'main_idea',
    'numbers',
    'negation',
    'contrast',
    'cause',
    'condition',
    'roles',
    'time',
    'direction',
    'degree',
    'entities',
    'relations',
    'other',
)
_PATTERNS = {
    'negation': r"\b(?:not|no|nothing|neither|never|without|cannot|negation)\b|n['’]t\b|否定|没有|沒有|并非|並非|不是|"
    r"从未|從未|不得|ない|なかった|ません|부정|없다|않았|아니다",
    'contrast': r'\b(?:but|however|although|despite|instead|whereas|contrast|rather than)\b|转折|轉折|对比|對比|'
    r'虽然|雖然|但是|然而|却|卻|むしろ|しかし|けれど|対比|하지만|반면|대조',
    'cause': r'\b(?:because|reason|cause|therefore|due to|as a result|consequence)\b|原因|因为|因為|因果|所以|'
    r'导致|導致|そのため|なぜなら|によって|理由|ので|때문|원인|따라서|그래서',
    'condition': r'\b(?:if|unless|provided that|condition|as long as)\b|条件|條件|如果|除非|只要|只有.+才|'
    r'ならば|場合|もし|除く|조건|만약|라면',
    'roles': r'\b(?:who did what|subject|recipient|speaker|actor|sender|agent|roles?|whom)\b|角色|谁对谁|誰對誰|'
    r'主语|主語|对象|對象|人物关系|人物關係|誰が|誰に|役割|역할|누가|누구에게',
    'time': r'\b(?:time|date|monday|tuesday|wednesday|thursday|friday|saturday|sunday|today|tomorrow|yesterday|'
    r'morning|afternoon|evening|january|february|march|april|june|july|august|september|october|november|'
    r'december|hours?|minutes?|seconds?|years?|months?|weeks?)\b|\d{1,2}:\d{2}|时间|時間|日期|時刻|'
    r'[昨今明][日天]|[0-9一二三四五六七八九十]+[年月日点點时時]|午前|午後|昨日|明日|시간|오늘|내일|어제',
    'direction': r'\b(?:rose|fell|increase[ds]?|decrease[ds]?|higher|lower|upward|downward)\b|方向|上[升昇涨漲]|下降|'
    r'下跌|增加|増加|减少|減少|증가|감소|하락|상승',
    'degree': r'\b(?:almost|nearly|only|most|degree|probably|certainly|barely|approximately)\b|程度|几乎|幾乎|大约|'
    r'大約|仅仅|僅僅|ほぼ|ほとんど|わずか|거의|정도|오직',
    'entities': r'\b(?:name|person|location|country|company name)\b|姓名|人名|地名|专名|專名|場所|固有名|이름|지명',
    'relations': r'\b(?:relationship|logical link)\b|逻辑关系|邏輯關係|論理関係|논리 관계',
    'numbers': r"\d|[%$€¥£]|\b(?:number|quantity|percent|zero|two|three|four|five|six|seven|eight|nine|ten|eleven|"
    r"twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|"
    r"sixty|seventy|eighty|ninety|hundred|thousand|million)\b|数字|數字|数量|數量|百分之|"
    r"[一二三四五六七八九十百千万億亿萬]+[个個件次人元円台本]|숫자|수량|퍼센트",
}
_CUES = {key: re.compile(pattern, re.I) for key, pattern in _PATTERNS.items()}


def matches(text: str, key: str, language: str | None = None) -> bool:
    """Find suitable new practice material, never use this to infer how a learner answered."""
    if not isinstance(text, str) or not text.strip():
        return False
    if key in ('main_idea', 'details', 'accuracy'):
        return True
    if language in european_cues.LANGUAGES:
        return european_cues.matches(text, key, language)
    if key == 'roles' and re.search(
        r'\b(?:gave|sent|told|asked|lent|borrowed|hired)\b|赠给|交给|交給|渡した|에게', text, re.I
    ):
        return True
    return key in _CUES and bool(_CUES[key].search(unicodedata.normalize('NFKC', text)))


def point_category(point: dict, index: int) -> str:
    """Keep a validated explicit label. With old data require one clear cue within the point."""
    category = point.get('category')
    if category in POINT_CATEGORIES and (category != 'main_idea' or index == 0):
        return category
    for field in ('cue', 'text'):
        value = point.get(field)
        if not isinstance(value, str) or not value.strip():
            continue
        text = unicodedata.normalize('NFKC', value[:200])
        if re.fullmatch(r'(?:point|detail|要点|要點|细节|細節|ポイント|요점)\s*\d+', text, re.I):
            continue
        found = {key for key, pattern in _CUES.items() if pattern.search(text)}
        if found == {'numbers', 'time'}:
            return 'time'
        if len(found) == 1:
            return found.pop()
        if len(found) > 1:
            break
    return 'main_idea' if index == 0 else 'other'
