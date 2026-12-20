"""Pre-generate AI insights for videos (users also start them on demand, see insights/service.py).
Run inside the container:

docker exec dictation-studio-service python -m jobs.generate_insights --dry-run
docker exec dictation-studio-service python -m jobs.generate_insights --visibility public --limit 5
docker exec dictation-studio-service python -m jobs.generate_insights --channel bbc_learning_english
docker exec dictation-studio-service python -m jobs.generate_insights --output-language en

Videos already generated from the same transcript are skipped, so a rerun only fills the gaps.
"""
import argparse
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

from config import VISIBILITY_ALL
from content import repository as content_repository
from content.difficulty import transcript_hash
from insights import generator, repository, service

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger('generate_insights')

VIDEOS_IN_PARALLEL = 2


def _pending(channel_filter, visibility, min_sentences, output_language):
    """[(channel_id, video_id, title, transcript, language, hash)] still to generate."""
    languages = {channel_id: data.get('language') for channel_id, data in content_repository.iter_channels()}
    done = repository.insight_hashes(output_language)
    pending = []
    for channel_id, language in sorted(languages.items()):
        if channel_filter and channel_id != channel_filter:
            continue
        if language not in generator.SUPPORTED_LANGUAGES:
            continue
        for video_id, video in content_repository.iter_channel_videos(channel_id):
            if not video or not video.get('transcript'):
                continue
            if visibility != VISIBILITY_ALL and video.get('visibility') != visibility:
                continue
            transcript = json.loads(video['transcript'])
            if len(transcript) < min_sentences:
                continue
            current = transcript_hash(video['transcript'])
            if (channel_id, video_id, current) in done:
                continue
            pending.append((channel_id, video_id, video.get('title') or video_id, transcript, language, current))
    return pending


def _generate_one(job, output_language):
    channel_id, video_id, title, transcript, language, current_hash = job
    # The queue may have waited through an edit or an on-demand request.
    current = content_repository.get_video_field(channel_id, video_id, 'transcript')
    if not current or transcript_hash(current) != current_hash:
        return None
    claim = repository.claim_generation(channel_id, video_id, output_language, current_hash, language)
    if claim is None:
        return None
    result = service.generate_claimed(claim, title, transcript, language)
    missing = sum(1 for s in result['sentences'] if s is None)
    return {'video': f"{channel_id}/{video_id}", 'sentences': len(transcript), 'missing': missing, **result['usage']}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--channel')
    parser.add_argument('--visibility', default='public', help="public, private or all")
    parser.add_argument('--limit', type=int, help="stop after this many videos")
    parser.add_argument('--min-sentences', type=int, default=10)
    parser.add_argument('--output-language', default='zh', choices=generator.OUTPUT_LANGUAGES,
                        help="the language the explanations are written in")
    parser.add_argument('--dry-run', action='store_true', help="only list what would be generated")
    args = parser.parse_args(argv)

    pending = _pending(args.channel, args.visibility, args.min_sentences, args.output_language)
    sentences = sum(len(job[3]) for job in pending)
    logger.info(f"{len(pending)} videos pending, {sentences} sentences")
    if args.dry_run:
        for channel_id, video_id, title, transcript, language, _ in pending[:20]:
            logger.info(f"  {channel_id}/{video_id} {language} {len(transcript):4d} {title[:60]}")
        return 0

    pending = pending[:args.limit] if args.limit else pending
    done = failed = skipped = 0
    totals = {}
    with ThreadPoolExecutor(max_workers=VIDEOS_IN_PARALLEL) as pool:
        futures = {pool.submit(_generate_one, job, args.output_language): job for job in pending}
        for future in as_completed(futures):
            channel_id, video_id = futures[future][0], futures[future][1]
            try:
                stats = future.result()
                if stats is None:
                    skipped += 1
                    continue
                done += 1
                for key in ('prompt_tokens', 'completion_tokens'):
                    totals[key] = totals.get(key, 0) + stats.get(key, 0)
                logger.info(f"[{done + failed + skipped}/{len(pending)}] {stats}")
            except Exception as e:
                failed += 1
                logger.error(f"[{done + failed + skipped}/{len(pending)}] {channel_id}/{video_id} failed: {e}")
    logger.info(f"Generated {done}, skipped {skipped}, failed {failed}, tokens {totals}")
    return 1 if failed and not done else 0


if __name__ == '__main__':
    sys.exit(main())
