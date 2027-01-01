"""Remove leftovers of the subtitle format (\\h, {\\an2}, <i>) from the stored captions. Run in the service container:

docker exec dictation-studio-service python -m jobs.clean_captions                    # only shows what would change
docker exec dictation-studio-service python -m jobs.clean_captions --apply BACKUP     # private videos
docker exec dictation-studio-service python -m jobs.clean_captions --apply BACKUP --public   # all videos
docker exec dictation-studio-service python -m jobs.clean_captions --restore BACKUP

BACKUP is written before the first change. Every caption edition is kept: whoever has started a video goes on with the
one they know. A public video gets its AI explanations again for the new edition.
"""
import json
import os
import sys

from content import repository, transcript_versions
from content.errors import ContentError
from content.transcript_utils import clean_caption

# A cleaned caption says the same, so an accepted refinement stays accepted
_KEPT = ('is_refined', 'refined_at', 'refine_version', 'refine_method')
_SAVED = ('transcript', 'original_transcript', *_KEPT)


def cleaned(raw: str | None) -> tuple[str | None, list[tuple[str, str]]]:
    """(the new JSON or None, the changed lines). Lines that differ in spacing alone are left as they are."""
    try:
        rows = json.loads(raw or '[]')
    except ValueError:
        return None, []
    changes = []
    for row in rows if isinstance(rows, list) else []:
        before = row.get('transcript') if isinstance(row, dict) else None
        after = clean_caption(before) if isinstance(before, str) else before
        if after == before or not after or before.split() == after.split():
            continue
        row['transcript'] = after
        changes.append((before, after))
    return (json.dumps(rows), changes) if changes else (None, [])


def find(public: bool) -> list[dict]:
    found = []
    for channel_id, video in repository.iter_all_videos():
        if not video.get('video_id') or not video.get('transcript') or (video.get('visibility') == 'public' and not public):
            continue
        new, changes = cleaned(video.get('transcript'))
        original, _ = cleaned(video.get('original_transcript'))
        if new or original:
            found.append(dict(channel=channel_id, video=video['video_id'], visibility=video.get('visibility'),
                              before={key: video[key] for key in _SAVED if key in video},
                              after={key: value for key, value in (('transcript', new), ('original_transcript', original)) if value},
                              changes=changes))
    return found


def _write(item: dict, fields: dict, previous: str, source: str) -> None:
    key = repository._video_key(item['channel'], item['video'])
    client = repository.redis_resource_client
    if fields.get('transcript', previous) != previous:
        transcript_versions.publish(item['channel'], item['video'], fields['transcript'], previous=previous, source=source)
        kept = {name: item['before'][name] for name in _KEPT if name in item['before']}
        if kept:
            client.hset(key, mapping=kept)
    if 'original_transcript' in fields:
        client.hset(key, 'original_transcript', fields['original_transcript'])


def apply(path: str, public: bool = False) -> int:
    found = find(public)
    if os.path.exists(path):
        raise SystemExit(f'{path} exists already')
    with open(path, 'w', encoding='utf-8') as file:
        json.dump(found, file, ensure_ascii=False)
    done = 0
    for item in found:
        try:
            _write(item, item['after'], item['before']['transcript'], 'cleanup')
            done += 1
        except ContentError as exc:
            print('skipped:', item['channel'], item['video'], exc.message)
    return done


def restore(path: str) -> int:
    """Put back what apply() changed. A video edited since then keeps its edit."""
    with open(path, encoding='utf-8') as file:
        found = json.load(file)
    done = 0
    for item in found:
        current = (repository.get_video(item['channel'], item['video']) or {}).get('transcript')
        if current != item['after'].get('transcript', item['before']['transcript']):
            print('skipped, edited since:', item['channel'], item['video'])
            continue
        _write(item, {key: item['before'][key] for key in item['after']}, current, 'cleanup undone')
        done += 1
    return done


def main(args: list[str]) -> None:
    if args[:1] == ['--restore'] and len(args) == 2:
        print('restored', restore(args[1]))
    elif args[:1] == ['--apply'] and args[1:2] and not args[1].startswith('--') and args[2:] in ([], ['--public']):
        print('cleaned', apply(args[1], '--public' in args))
    elif not args:
        for item in find(public=True):
            print(f"{item['visibility']} {item['channel']}:{item['video']} {len(item['changes'])} lines")
            for before, after in item['changes'][:2]:
                print('   -', before, '\n   +', after)
    else:
        raise SystemExit(__doc__)


if __name__ == '__main__':
    main(sys.argv[1:])
