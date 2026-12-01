"""Run a per-video operation over many items in a thread pool and collect the results."""
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed

logger = logging.getLogger(__name__)


def run_video_batch(items, worker, max_workers, video_id_of=lambda item: item):
    """Call worker(item) for each item concurrently.

    worker returns a result dict with at least "video_id" and "success". If it raises,
    a failure result is recorded instead. Returns (results sorted by video_id, success_count, error_count).
    """
    results = []
    success_count = 0
    error_count = 0

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(items)))) as executor:
        future_to_item = {executor.submit(worker, item): item for item in items}
        for future in as_completed(future_to_item):
            try:
                result = future.result()
            except Exception as e:
                video_id = video_id_of(future_to_item[future])
                results.append({
                    "video_id": video_id,
                    "success": False,
                    "message": "Thread execution error",
                    "status_code": 500
                })
                error_count += 1
                logger.error(f"Thread execution error for video {video_id}: {str(e)}")
                continue
            results.append(result)
            if result["success"]:
                success_count += 1
            else:
                error_count += 1

    results.sort(key=lambda x: x.get('video_id') or '')
    return results, success_count, error_count
