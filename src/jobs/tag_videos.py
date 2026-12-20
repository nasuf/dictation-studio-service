"""Give every video its topic tags (content/tags.py). Run inside the container:

docker exec dictation-studio-service python -m jobs.tag_videos --dry-run
docker exec dictation-studio-service python -m jobs.tag_videos --limit 10
docker exec dictation-studio-service python -m jobs.tag_videos

Videos that have tags already are skipped (--retag tags them again), so a rerun only fills the gaps.
A video is tagged from its AI overview when it has one, else from the start of its transcript.
"""
import argparse
import json
import logging
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed

from content import repository as content_repository
from content import tags
from content.difficulty import transcript_hash
from insights import repository as insights_repository

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger('tag_videos')

IN_PARALLEL = 4


def _overview(channel_id, video_id, current_hash):
    """The current transcript's AI overview, preferring Chinese, or None."""
    rows = insights_repository.get_insights(channel_id, video_id, current_hash)
    for language in ('zh', 'en'):
        row = rows.get(language)
        if row and row['status'] == 'ready' and row['overview']:
            return row['overview']
    return None


def _pending(retag):
    """[(channel_id, video_id, title, transcript_json)] still to tag."""
    pending = []
    for channel_id, video in content_repository.iter_all_videos():
        video_id = video.get('video_id')
        if not video_id or not video.get('transcript'):
            continue
        if not retag and tags.stored(video):
            continue
        pending.append((channel_id, video_id, video.get('title') or video_id, video['transcript']))
    return sorted(pending)


def _tag_one(job):
    channel_id, video_id, title, transcript_json = job
    overview = _overview(channel_id, video_id, transcript_hash(transcript_json))
    picked, usage = tags.pick(title, overview, None if overview else json.loads(transcript_json))
    tags.save(channel_id, video_id, picked)
    return picked, usage, overview is not None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit', type=int, help="stop after this many videos")
    parser.add_argument('--retag', action='store_true', help="tag again the videos that have tags")
    parser.add_argument('--dry-run', action='store_true', help="only list what would be tagged")
    args = parser.parse_args(argv)

    pending = _pending(args.retag)
    logger.info(f"{len(pending)} videos to tag")
    if args.dry_run:
        for channel_id, video_id, title, _ in pending[:20]:
            logger.info(f"  {channel_id}/{video_id} {title[:60]}")
        return 0

    pending = pending[:args.limit] if args.limit else pending
    done = failed = from_transcript = 0
    counts, totals = Counter(), Counter()
    with ThreadPoolExecutor(max_workers=IN_PARALLEL) as pool:
        futures = {pool.submit(_tag_one, job): job for job in pending}
        for future in as_completed(futures):
            channel_id, video_id, title, _ = futures[future]
            try:
                picked, usage, had_overview = future.result()
                done += 1
                from_transcript += not had_overview
                counts.update(picked)
                totals.update({k: usage.get(k, 0) for k in ('prompt_tokens', 'completion_tokens')})
                logger.info(f"[{done + failed}/{len(pending)}] {channel_id}/{video_id} {picked} {title[:50]}")
            except Exception as e:
                failed += 1
                logger.error(f"[{done + failed}/{len(pending)}] {channel_id}/{video_id} failed: {e}")
    logger.info(f"Tagged {done} ({from_transcript} from the transcript), failed {failed}, tokens {dict(totals)}")
    logger.info(f"Videos per tag: {dict(counts.most_common())}")
    return 1 if failed and not done else 0


if __name__ == '__main__':
    sys.exit(main())
