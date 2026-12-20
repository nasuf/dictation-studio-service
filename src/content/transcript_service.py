"""Transcripts: edit, full update and restore (keeping original_transcript), summary,
word filters and the refined flag."""
import json
import logging
import os
import re
from datetime import datetime, timezone

from content import repository, transcript_versions
from content.errors import ContentError
from content.difficulty import transcript_hash
from content.transcript_utils import parse_srt_file
from core.batch import run_video_batch

logger = logging.getLogger(__name__)


def _now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def get_transcript(channel_id, video_id, *, email=None, include_version=False):
    """Returns {channel_id, video_id, title, transcript}."""
    video_data = repository.get_video(channel_id, video_id)
    if not video_data:
        logger.warning(f"Video {video_id} not found in channel {channel_id}")
        raise ContentError("Video not found", 404)

    if email:
        video_data = transcript_versions.for_learner(email, channel_id, video_id, video_data)
    logger.info(f"Retrieved transcript for video {video_id} in channel {channel_id}")
    return {
        "channel_id": channel_id,
        "video_id": video_id,
        "title": video_data['title'],
        **({"transcriptVersion": transcript_hash(video_data["transcript"])} if include_version else {}),
        "transcript": json.loads(video_data['transcript'])
    }


def update_transcript_item(channel_id, video_id, index, transcript_item):
    video_data = repository.get_video(channel_id, video_id)
    if not video_data:
        logger.warning(f"Video {video_id} not found in channel {channel_id}")
        raise ContentError("Video not found", 404)

    transcript = json.loads(video_data['transcript'])
    if not 0 <= index < len(transcript):
        logger.warning(f"Invalid transcript index: {index}")
        raise ContentError("Invalid transcript index", 400)

    transcript[index] = transcript_item
    transcript_versions.publish(channel_id, video_id, json.dumps(transcript),
                                previous=video_data['transcript'], source='item')
    logger.info(f"Updated transcript item {index} for video {video_id} in channel {channel_id}")


# Restore and full update

def restore_video_transcript(channel_id, video_id):
    """Restore from original_transcript, falling back to the uploaded SRT file.
    Returns (success, message, status_code)"""
    try:
        video_data = repository.get_video(channel_id, video_id)
        if not video_data:
            return False, f"Video {video_id} not found in channel {channel_id}", 404

        restored = False
        if 'original_transcript' in video_data:
            try:
                transcript_versions.publish(channel_id, video_id, video_data['original_transcript'],
                                            previous=video_data['transcript'], source='original', restore=True)
                restored = True
                logger.info(f"Successfully restored transcript from original_transcript for video {video_id}")
            except ContentError:
                raise
            except Exception as e:
                logger.error(f"Failed to restore from original_transcript: {str(e)}")

        if not restored:
            uploads_dir = os.getenv('UPLOADS_DIR', './uploads')
            file_path = os.path.join(uploads_dir, f"{video_id}.srt")

            if not os.path.exists(file_path):
                return False, f"SRT file not found and no original transcript available for video {video_id}", 404

            transcript = parse_srt_file(file_path)
            if transcript is None:
                return False, f"Unable to parse SRT file for video: {video_id}", 500

            transcript_versions.publish(channel_id, video_id, json.dumps(transcript),
                                        previous=video_data['transcript'], source='srt', restore=True)
            logger.info(f"Successfully restored transcript from SRT file for video {video_id}")

        return True, f"Transcript restored successfully for video {video_id}", 200

    except Exception as e:
        logger.error(f"Error restoring transcript for video {video_id}: {str(e)}")
        return False, f"Error restoring transcript for video {video_id}", 500


def restored_transcript(channel_id, video_id, include_version=False):
    """The transcript to return after a successful restore."""
    return get_transcript(channel_id, video_id, include_version=include_version)


def update_video_transcript(channel_id, video_id, new_transcript, expected=None):
    """Replace the transcript, keeping the first version in original_transcript.
    Returns (success, message, status_code)"""
    try:
        if not new_transcript:
            return False, "Transcript data is required", 400

        video_data = repository.get_video(channel_id, video_id)
        if not video_data:
            return False, f"Video {video_id} not found in channel {channel_id}", 404

        if expected is not None and transcript_hash(video_data['transcript']) != expected:
            raise ContentError("Transcript changed. Reload before editing.", 409)
        transcript_versions.publish(channel_id, video_id, json.dumps(new_transcript),
                                    previous=video_data['transcript'], source='admin', keep_original=True)
        logger.info(f"Updated transcript for video {video_id} in channel {channel_id}")
        return True, f"Transcript updated successfully for video {video_id}", 200

    except ContentError as e:
        return False, e.message, e.status
    except Exception as e:
        logger.error(f"Error updating transcript for video {video_id}: {str(e)}")
        return False, f"Error updating transcript for video {video_id}", 500


def process_single_video_transcript(channel_id, video_data):
    """Process a single video transcript update in a thread"""
    video_id = video_data.get('video_id')
    transcript = video_data.get('transcript')

    if not video_id or not transcript:
        error_msg = f"Invalid data for video {video_id}: video_id and transcript are required"
        return {"video_id": video_id, "success": False, "message": error_msg, "status_code": 400}

    success, message, status_code = update_video_transcript(channel_id, video_id, transcript)
    return {"video_id": video_id, "success": success, "message": message, "status_code": status_code}


def process_single_video_restore(channel_id, video_data):
    """Process a single video transcript restore in a thread"""
    video_id = video_data.get('video_id')

    if not video_id:
        return {"video_id": video_id, "success": False, "message": "Invalid data: video_id is required", "status_code": 400}

    success, message, status_code = restore_video_transcript(channel_id, video_id)
    return {"video_id": video_id, "success": success, "message": message, "status_code": status_code}


def batch_update_transcripts(channel_id, videos):
    """Returns (results, success_count, error_count)."""
    if not videos:
        logger.warning("No video data provided")
        raise ContentError("Videos data is required", 400)

    results, success_count, error_count = run_video_batch(
        videos, lambda video_data: process_single_video_transcript(channel_id, video_data),
        max_workers=10, video_id_of=lambda video_data: video_data.get('video_id', 'unknown'))
    logger.info(f"Batch transcript update completed for channel {channel_id}: {success_count} success, {error_count} errors")
    return results, success_count, error_count


def batch_restore_transcripts(channel_id, videos):
    """Returns (results, success_count, error_count)."""
    if not videos:
        logger.warning("No video data provided")
        raise ContentError("Videos data is required", 400)

    results, success_count, error_count = run_video_batch(
        videos, lambda video_data: process_single_video_restore(channel_id, video_data),
        max_workers=10, video_id_of=lambda video_data: video_data.get('video_id', 'unknown'))
    logger.info(f"Batch transcript restore completed for channel {channel_id}: {success_count} success, {error_count} errors")
    return results, success_count, error_count


# Summary

def transcript_summary(channel_id):
    """Per-video transcript counts and flags, sorted by video_id."""
    transcript_summaries = []
    for _, video_data in repository.iter_channel_videos(channel_id):
        if not video_data:
            continue

        transcript_count = 0
        if 'transcript' in video_data:
            try:
                transcript = json.loads(video_data['transcript'])
                transcript_count = len(transcript) if transcript else 0
            except Exception:
                transcript_count = 0

        last_updated = None
        if 'updated_at' in video_data:
            try:
                last_updated = int(video_data['updated_at'])
            except Exception:
                last_updated = None

        transcript_summaries.append({
            'video_id': video_data.get('video_id'),
            'title': video_data.get('title', ''),
            'transcript_count': transcript_count,
            'has_original': 'original_transcript' in video_data,
            'last_updated': last_updated,
            'is_refined': video_data.get('is_refined', 'false').lower() == 'true',
            'refined_at': int(video_data['refined_at']) if 'refined_at' in video_data else None
        })

    transcript_summaries.sort(key=lambda x: x.get('video_id', ''))
    logger.info(f"Retrieved transcript summary for {len(transcript_summaries)} videos in channel {channel_id}")
    return transcript_summaries


# Filters

def save_filters(channel_id, filters):
    if not filters:
        logger.warning("No filters provided")
        raise ContentError("Filters list is required", 400)
    repository.save_filters(channel_id, filters)
    logger.info(f"Saved {len(filters)} transcript filters for channel {channel_id}")


def get_filters(channel_id):
    filters = repository.get_filters(channel_id)
    if filters:
        logger.info(f"Retrieved {len(filters)} transcript filters for channel {channel_id}")
        return filters
    logger.info(f"No transcript filters found for channel {channel_id}")
    return []


def apply_filters_to_transcript(transcript, filters):
    """Apply filters to a transcript and return the filtered transcript with filter statistics"""
    filtered_transcript = []
    filter_stats = {filter_text: 0 for filter_text in filters}

    # First pass: apply filters and identify empty items
    for item in transcript:
        filtered_text = item.get('transcript', '')

        # Remove each filter (case-insensitive) and count occurrences
        for filter_text in filters:
            regex = re.compile(re.escape(filter_text), re.IGNORECASE)
            filter_stats[filter_text] += len(regex.findall(filtered_text))
            filtered_text = regex.sub('', filtered_text).strip()
            filtered_text = re.sub(r'\s+', ' ', filtered_text).strip()

        filtered_transcript.append({
            'start': item.get('start', 0),
            'end': item.get('end', 0),
            'transcript': filtered_text,
            'is_empty': len(filtered_text) == 0
        })

    # Second pass: give the time of each empty item to its neighbour
    for i, item in enumerate(filtered_transcript):
        if item.get('is_empty', False):
            current_start = item['start']
            current_end = item['end']

            prev_index = i - 1
            while prev_index >= 0 and filtered_transcript[prev_index].get('is_empty', False):
                prev_index -= 1

            next_index = i + 1
            while next_index < len(filtered_transcript) and filtered_transcript[next_index].get('is_empty', False):
                next_index += 1

            # Extend the previous sentence if there is one, otherwise move the next one's start back
            if prev_index >= 0:
                filtered_transcript[prev_index]['end'] = current_end
            elif next_index < len(filtered_transcript):
                filtered_transcript[next_index]['start'] = current_start

    # Third pass: drop empty items and the is_empty flag
    final_transcript = [
        {'start': item['start'], 'end': item['end'], 'transcript': item['transcript']}
        for item in filtered_transcript if not item.get('is_empty', False)
    ]
    return final_transcript, filter_stats


def process_single_video_filter_application(channel_id, video_id, filters):
    """Process filter application for a single video in a thread"""
    try:
        video_data = repository.get_video(channel_id, video_id)
        if not video_data:
            return {
                "video_id": video_id,
                "success": False,
                "message": f"Video {video_id} not found in channel {channel_id}",
                "status_code": 404
            }

        try:
            current_transcript = json.loads(video_data.get('transcript', '[]'))
        except Exception as e:
            logger.error(f"Failed to parse transcript for video {video_id}: {str(e)}")
            return {
                "video_id": video_id,
                "success": False,
                "message": f"Failed to parse transcript for video {video_id}",
                "status_code": 500
            }

        if not current_transcript:
            return {
                "video_id": video_id,
                "success": False,
                "message": f"No transcript found for video {video_id}",
                "status_code": 404
            }

        filtered_transcript, filter_stats = apply_filters_to_transcript(current_transcript, filters)
        version = transcript_versions.publish(channel_id, video_id, json.dumps(filtered_transcript),
                                              previous=video_data['transcript'], source='filter', keep_original=True)

        total_changes = sum(filter_stats.values())
        filter_details = [f"'{filter_text}': {count} times" for filter_text, count in filter_stats.items() if count > 0]
        if filter_details:
            details_message = f"Filters applied: {', '.join(filter_details)} (Total: {total_changes} changes)"
        else:
            details_message = "No filter matches found in this transcript"

        logger.info(f"Applied {len(filters)} filters to video {video_id}: {total_changes} total changes")
        return {
            "video_id": video_id,
            "success": True,
            "message": details_message,
            "status_code": 200,
            "total_changes": total_changes,
            "filter_stats": filter_stats,
            "filters_applied": len(filters),
            "transcriptVersion": version,
            "transcript": filtered_transcript
        }

    except Exception as e:
        logger.error(f"Error applying filters to video {video_id}: {str(e)}")
        return {
            "video_id": video_id,
            "success": False,
            "message": f"Error applying filters to video {video_id}",
            "status_code": 500
        }


def batch_apply_filters(channel_id, video_ids, filters):
    """Returns (results, success_count, error_count)."""
    if not video_ids:
        logger.warning("No video IDs provided")
        raise ContentError("Video IDs list is required", 400)
    if not filters:
        logger.warning("No filters provided")
        raise ContentError("Filters list is required", 400)

    results, success_count, error_count = run_video_batch(
        video_ids, lambda video_id: process_single_video_filter_application(channel_id, video_id, filters),
        max_workers=5)
    logger.info(f"Batch filter application completed for channel {channel_id}: {success_count} success, {error_count} errors")
    return results, success_count, error_count


# Refined flag

def mark_refined(channel_id, video_id, is_refined, by=None):
    """by: the admin marking it, to log the review marks it clears (scripts pass none)."""
    video_data = repository.get_video(channel_id, video_id)
    if not video_data:
        logger.warning(f"Video {video_id} not found in channel {channel_id}")
        raise ContentError(f"Video {video_id} not found in channel {channel_id}", 404)

    repository.set_video_field(channel_id, video_id, 'is_refined', str(is_refined).lower())
    if is_refined:
        repository.set_video_field(channel_id, video_id, 'refined_at', _now_ms())
        # Refined means reviewed: the places left to check are done
        if by:
            _log_review(channel_id, video_id, video_data, json.loads(video_data.get('review_marks') or '[]'),
                        'refined', by)
        repository.delete_video_field(channel_id, video_id, 'review_marks')
    else:
        repository.delete_video_field(channel_id, video_id, 'refined_at')
    repository.set_video_field(channel_id, video_id, 'updated_at', _now_ms())

    status_text = "refined" if is_refined else "unrefined"
    logger.info(f"Successfully marked video {video_id} in channel {channel_id} as {status_text}")
    return status_text


def get_refined_status(channel_id, video_id):
    """Returns (is_refined, refined_at or None)."""
    video_data = repository.get_video(channel_id, video_id)
    if not video_data:
        logger.warning(f"Video {video_id} not found in channel {channel_id}")
        raise ContentError(f"Video {video_id} not found in channel {channel_id}", 404)

    refined_at = video_data.get('refined_at')
    return video_data.get('is_refined', 'false').lower() == 'true', int(refined_at) if refined_at else None


# Review marks: the places auto-refine wasn't sure of, for an admin to check by hand.
# Each is {start, end, kinds, detail}: anchored by time, so they still point at the right row after
# rows are merged or split.

REVIEW_KINDS = ('text', 'time', 'added', 'changed', 'dropped', 'missing')


def get_review_marks(channel_id, video_id):
    video_data = repository.get_video(channel_id, video_id)
    if not video_data:
        raise ContentError(f"Video {video_id} not found in channel {channel_id}", 404)
    return json.loads(video_data.get('review_marks') or '[]')


def _log_review(channel_id, video_id, video_data, marks, resolution, by):
    """Append the marks an admin cleared to the video's review_log, which nothing clears: with
    auto_transcript (what auto-refine wrote) and the transcript, it shows what the review changed at
    each mark. resolution: 'checked' (that row) or 'refined' (the whole video)."""
    if not marks:
        return
    log = json.loads(video_data.get('review_log') or '[]')
    at = _now_ms()
    log += [{**m, 'resolution': resolution, 'at': at, 'by': by} for m in marks]
    repository.set_video_field(channel_id, video_id, 'review_log', json.dumps(log, ensure_ascii=False))


def save_review_marks(channel_id, video_id, marks, by=None):
    """Replace the video's marks (an empty list removes them). Returns the marks saved.
    by: the admin saving them; the marks they removed go to review_log."""
    video_data = repository.get_video(channel_id, video_id)
    if not video_data:
        raise ContentError(f"Video {video_id} not found in channel {channel_id}", 404)
    if not isinstance(marks, list):
        raise ContentError("marks must be a list", 400)
    clean = []
    for m in marks:
        try:
            start, end = float(m['start']), float(m['end'])
        except (KeyError, TypeError, ValueError):
            raise ContentError("Each mark needs a numeric start and end", 400)
        kinds = [k for k in m.get('kinds') or [] if k in REVIEW_KINDS]
        if not kinds or end < start:
            raise ContentError(f"Invalid mark at {start}", 400)
        clean.append({'start': start, 'end': end, 'kinds': kinds, 'detail': str(m.get('detail') or '')[:500]})
    clean.sort(key=lambda m: m['start'])
    if by:
        kept = {json.dumps(m, sort_keys=True) for m in clean}
        _log_review(channel_id, video_id, video_data,
                    [m for m in json.loads(video_data.get('review_marks') or '[]')
                     if json.dumps(m, sort_keys=True) not in kept], 'checked', by)
    if clean:
        repository.set_video_field(channel_id, video_id, 'review_marks', json.dumps(clean, ensure_ascii=False))
    else:
        repository.delete_video_field(channel_id, video_id, 'review_marks')
    return clean
