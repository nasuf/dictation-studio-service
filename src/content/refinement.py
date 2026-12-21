"""Refinement of the active video transcript, independent of learner editions."""
import re

from content.errors import ContentError

METHODS = ('auto', 'manual', 'hybrid')
VERSION = re.compile(r'v[0-9]{1,4}(?:\.[0-9]{1,4}){0,3}')


def status(record: dict) -> dict:
    """Decode legacy hashes and new uploads to the same nullable API shape."""
    accepted = record.get('is_refined', 'false').lower() == 'true'
    timestamp = record.get('refined_at')
    return {
        'is_refined': accepted,
        'refined_at': int(timestamp) if accepted and timestamp else None,
        'refine_version': record.get('refine_version') or None,
        'refine_method': record.get('refine_method') or None,
    }


def origin(method: str | None, version: str | None) -> dict:
    """Encode provenance for Redis. Empty strings mean no known processing history."""
    if method is not None and method not in METHODS:
        raise ContentError('Invalid refine_method', 400)
    if version is not None and (not isinstance(version, str) or not VERSION.fullmatch(version)):
        raise ContentError('Invalid refine_version', 400)
    if version and method not in ('auto', 'hybrid'):
        raise ContentError('An algorithm version requires auto or hybrid refinement', 400)
    return {'refine_version': version or '', 'refine_method': method or ''}


def manual_origin(record: dict) -> dict:
    if record.get('refine_method') in ('auto', 'hybrid') or record.get('refine_version'):
        return origin('hybrid', record.get('refine_version') or None)
    return origin('manual', None)


def changed_origin(record: dict, source: str, machine: bool) -> dict:
    """A changed edition needs new acceptance. Keep known lineage on manual edits."""
    if source.startswith('Auto Refine '):
        return origin('auto', source.removeprefix('Auto Refine '))
    if machine:
        return origin('auto', None)
    if source in ('admin', 'item', 'filter'):
        return manual_origin(record)
    # Old editions and uploaded originals have no trustworthy active-version label.
    return origin(None, None)
