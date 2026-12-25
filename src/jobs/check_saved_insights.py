"""Run the safety check of model output (insights/moderation.py) over the video insights saved before it
existed. Refused parts are left out, as in a new generation. Run inside the container:

docker exec dictation-studio-service python -m jobs.check_saved_insights
docker exec dictation-studio-service python -m jobs.check_saved_insights --apply

Without --apply it only reports. What passed isn't asked for again within a week, so a rerun is quick.
"""
import argparse
import logging
import sys
from concurrent.futures import ThreadPoolExecutor

from core import waffo
from insights import generator, repository, service

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger('check_saved_insights')

# The check allows 100 requests a minute, and learners need some of them
IN_PARALLEL = 2


def _check(row, apply):
    """'clear', 'cleaned' or 'refused' (its summary can't be shown; with apply it will be generated again)."""
    name = f"{row['channel_id']}/{row['video_id']} {row['output_language']}"
    overview, sentences = generator.screened(row['overview'], row['sentences'], service.output_check(row))
    if overview is None:
        logger.warning(f"{name}: summary refused")
        if apply:
            repository.discard_ready(row)
        return 'refused'
    if (overview, sentences) == (row['overview'], row['sentences']):
        return 'clear'
    changed = [i for i, (new, old) in enumerate(zip(sentences, row['sentences'])) if new != old]
    logger.info(f"{name}: parts left out of {'the overview and ' if overview != row['overview'] else ''}"
                f"{len(changed)} sentences {changed[:10]}")
    if apply:
        repository.replace_ready(row, overview, sentences)
    return 'cleaned'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help="save the result, instead of only reporting it")
    args = parser.parse_args(argv)
    if not waffo.configured():
        logger.error("The safety check isn't set up (WAFFO_* settings)")
        return 1
    totals = {}

    def work(row):
        try:
            return _check(row, args.apply)
        except Exception as e:
            logger.error(f"{row['channel_id']}/{row['video_id']} {row['output_language']} failed: {e}")
            return 'failed'
    with ThreadPoolExecutor(max_workers=IN_PARALLEL) as pool:
        for outcome in pool.map(work, repository.ready_insights()):
            totals[outcome] = totals.get(outcome, 0) + 1
    logger.info(f"{'Applied' if args.apply else 'Report only'}: {totals}")
    return 1 if totals.get('failed') else 0


if __name__ == '__main__':
    sys.exit(main())
