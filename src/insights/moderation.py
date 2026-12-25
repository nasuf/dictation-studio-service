"""The safety check around the AI models: Waffo's Prompt Sift.

Everything a user wrote passes through here before it goes to a model (retellings, typed answers); subtitles
and statistics don't need to. What a model wrote passes through here before anyone sees it. Once Waffo is
configured nothing is generated or shown without an "allow", also when the check is down. Until then there is
no check, and the AI features work as before.
"""
import hashlib
import logging
import re
import time
from typing import NamedTuple

from content.errors import ContentError
from core import waffo
from insights import moderation_repository as repository

logger = logging.getLogger(__name__)

PATH = '/v1/actions/verification/scan-prompt'
MAX_PROMPT = 10000
TIMEOUT_S = 5
# Off the request there is time for the long texts models write
PATIENT_TIMEOUT_S = 15
MAX_WAIT_S = 20
# Told apart by the client, which shows its own message
BLOCKED = 'content_blocked'
UNAVAILABLE = 'content_check_unavailable'


class Verdict(NamedTuple):
    # allow, block, or review: also when there was no answer (then without an id), so ask again later
    action: str
    request_id: str | None = None

    @property
    def allowed(self):
        return self.action == 'allow'

    @property
    def refused(self):
        """A verdict that asking again won't change: "review" comes from fixed rules as well."""
        return not self.allowed and self.request_id is not None


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _locale(text):
    """The hint for the check: a retelling can be in the video's language or the learner's own."""
    if re.search(r'[\u3040-\u30ff]', text):
        return 'ja'
    if re.search(r'[\u4e00-\u9fff]', text):
        return 'zh'
    return None if re.search(r'[\uac00-\ud7a3]', text) else 'en'


def _packed(texts):
    """The texts in as few prompts as fit, as lists."""
    packs, size = [], 0
    for text in texts:
        if not packs or size + len(text) + 1 > MAX_PROMPT:
            packs.append([])
            size = 0
        packs[-1].append(text)
        size += len(text) + 1
    return packs


def _scan(email, kind, texts, patient):
    """One verdict for these texts together."""
    prompt = '\n'.join(texts)
    payload = {'prompt': prompt, **({'locale': _locale(prompt)} if _locale(prompt) else {})}
    for attempt in range(3 if patient else 1):
        wait = 2 * (attempt + 1)
        try:
            data = waffo.post(PATH, payload, timeout=PATIENT_TIMEOUT_S if patient else TIMEOUT_S)
        except waffo.WaffoError as e:
            logger.error(f"Safety check of a {kind} failed: {e.status} {e}")
            if e.status and e.status < 500 and e.status != 429:
                break
            wait = min(e.retry_after or wait, MAX_WAIT_S)
        else:
            action, request_id = data.get('action'), data.get('requestId')
            if action in ('allow', 'review', 'block') and isinstance(request_id, str) and request_id:
                repository.record_checks(email, kind, [_hash(t) for t in texts], request_id, action,
                                         data.get('reasonCode'))
                if data.get('reasonCode') != 'service_degraded':
                    return Verdict(action, request_id)
        if patient and attempt < 2:
            time.sleep(wait)
    return Verdict('review')


def screen(email: str, kind: str, texts: list[str], *, patient: bool = False) -> list[Verdict]:
    """A verdict for each text. patient waits and asks again when the check is busy: only off the request."""
    if not waffo.configured():
        return [Verdict('allow') for _ in texts]
    wanted = list(dict.fromkeys(piece for text in texts for piece in _pieces(text)))
    cleared = repository.cleared([_hash(t) for t in wanted]) if wanted else {}
    verdicts = {t: Verdict('allow', cleared[_hash(t)]) for t in wanted if _hash(t) in cleared}
    for pack in _packed([t for t in wanted if t not in verdicts]):
        together = _scan(email, kind, pack, patient)
        if together.request_id and not together.allowed and len(pack) > 1:
            # One of them is the reason: the others shouldn't suffer for it
            verdicts.update({t: _scan(email, kind, [t], patient) for t in pack})
        else:
            verdicts.update({t: together for t in pack})
    return [_worst([verdicts[piece] for piece in _pieces(text)]) for text in texts]


def _pieces(text):
    text = text.strip()
    return [text[i:i + MAX_PROMPT] for i in range(0, len(text), MAX_PROMPT) if text[i:i + MAX_PROMPT].strip()]


def _worst(verdicts):
    for bad in (lambda v: v.refused, lambda v: not v.allowed):
        for verdict in verdicts:
            if bad(verdict):
                return verdict
    return verdicts[0] if verdicts else Verdict('allow')


def refuse_blocked(email: str, kind: str, texts: list[str]) -> None:
    """Tell the user at once that a text can't be used. A check that is down is left to the one that every
    generation makes."""
    if any(v.refused for v in screen(email, kind, texts)):
        raise ContentError(BLOCKED, 422)


def require_clear(email: str, kind: str, texts: list[str], reference: str, *, patient: bool = False) -> None:
    """Right before a generation from all these texts: raises unless every one is cleared, and records that."""
    verdicts = screen(email, kind, texts, patient=patient)
    if any(v.refused for v in verdicts):
        raise ContentError(BLOCKED, 422)
    if not all(v.allowed for v in verdicts):
        raise ContentError(UNAVAILABLE, 503)
    record(email, kind, reference, verdicts)


def _strings(value):
    """Every text in a piece of model output, without the keys."""
    if isinstance(value, str):
        return [value]
    children = value.values() if isinstance(value, dict) else value if isinstance(value, (list, tuple)) else ()
    return [text for child in children for text in _strings(child)]


def screen_output(email: str, kind: str, items: list, reference: str) -> list[bool]:
    """Whether each piece of what a model wrote may be shown. Raises when the check is down: that is no
    verdict, so the caller must not settle for a result without the pieces. email is '' for what every
    learner shares. Only off the request: it waits."""
    kind = f'{kind}_output'
    verdicts = screen(email, kind, ['\n'.join(_strings(item)) for item in items], patient=True)
    if any(not v.allowed and not v.refused for v in verdicts):
        raise ContentError(UNAVAILABLE, 503)
    record(email, kind, reference, [v for v in verdicts if v.allowed])
    return [v.allowed for v in verdicts]


def cleared_parts(value: dict, check, required: tuple = ()) -> dict:
    """What may be shown of one piece of model output: all of it, or else only the fields and list entries that
    pass on their own, as a single word ("naked eye") can be the reason. check(items) is screen_output for its
    kind. Raises when a required field is refused."""
    if all(check([value])):
        return value
    parts = [(key, item) for key, field in value.items() for item in (field if isinstance(field, list) else [field])]
    allowed = check([item for _, item in parts])
    kept = {key: [item for (k, item), ok in zip(parts, allowed) if ok and k == key] for key in value}
    shown = {}
    for key, field in value.items():
        if isinstance(field, list):
            shown[key] = kept[key]
        elif kept[key]:
            shown[key] = field
        elif key in required:
            raise ContentError(BLOCKED, 422)
        elif isinstance(field, str):
            shown[key] = ''
    return shown


def clear_output(email: str, kind: str, value: dict, reference: str, required: tuple = ()) -> dict:
    """cleared_parts for what one learner sees."""
    return cleared_parts(value, lambda items: screen_output(email, kind, items, reference), required)


def record(email: str, kind: str, reference: str, verdicts: list[Verdict]) -> None:
    ids = list(dict.fromkeys(v.request_id for v in verdicts if v.request_id))
    if ids:
        repository.record_generation(email, kind, reference, ids)
