"""Channels and videos: saving, listing, SRT batch uploads, visibility and random picks."""
import json
import logging
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

from config import LANGUAGE_ALL, VISIBILITY_ALL, VISIBILITY_PUBLIC
from content import difficulty, refinement, repository, tags
from content.errors import ContentError
from content.transcript_utils import get_video_id, parse_srt_file
from core.batch import run_video_batch

logger = logging.getLogger(__name__)

# Thread lock for file operations
file_operation_lock = threading.Lock()

SRT_VIDEO_ID_PATTERN = re.compile(r'^[a-zA-Z0-9_-]+$')
VIDEO_UPLOAD_MAX_WORKERS = 5
VIDEO_UPLOAD_BATCH_TIMEOUT_SECONDS = 300
REDIS_SAVE_MAX_RETRIES = 3


def _now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


# Channels

def save_channels(channels):
    """Create or overwrite each channel. Stops at the first invalid one (earlier ones stay saved)."""
    if not channels:
        logger.warning("Invalid input: 'channels' list is empty")
        raise ContentError("Invalid input. 'channels' list is required.", 400)

    for channel in channels:
        channel_id = channel.get('id')
        channel_name = channel.get('name')
        channel_image_url = channel.get('image_url')
        if not channel_name or not channel_image_url or not channel_id:
            logger.warning(f"Invalid input for channel {channel_id}")
            raise ContentError(f"Invalid input for channel {channel_id}. Name, id, and image_url are required.", 400)

        repository.save_channel(channel_id, {
            'id': channel_id,
            'name': channel_name,
            'image_url': channel_image_url,
            'visibility': channel.get('visibility', 'public'),  # Default to 'public' if not provided
            'link': channel.get('link'),
            'language': channel.get('language', 'en')
        })
        logger.info(f"Saved/updated channel: {channel_id}")

    logger.info(f"Successfully saved/updated {len(channels)} channel(s)")
    return len(channels)


# Channel avatars are stored at s800; a card shows one at up to ~300px, so it asks for the 2400px one.
# Resizing works only when the browser asks (the same address without a browser's User-Agent gets s800
# back), which it does for a page, so the address is rewritten here.
CHANNEL_AVATAR = '=s800-'
CHANNEL_AVATAR_BIG = '=s2400-'


def avatar_url(url):
    """The channel avatar at 2400px (1500KB JPEG at most), or the stored address unchanged."""
    return url.replace(CHANNEL_AVATAR, CHANNEL_AVATAR_BIG, 1) if CHANNEL_AVATAR in url else url


def list_channels(visibility=VISIBILITY_ALL, language=LANGUAGE_ALL):
    all_channels = []
    for _, channel_data in repository.iter_channels():
        if visibility != VISIBILITY_ALL and channel_data.get('visibility') != visibility:
            continue
        if language != LANGUAGE_ALL and channel_data.get('language') != language:
            continue
        if 'videos' in channel_data:
            try:
                channel_data['videos'] = json.loads(channel_data['videos'])
            except Exception:
                channel_data['videos'] = []
        all_channels.append({**channel_data, 'image_url': avatar_url(channel_data.get('image_url') or ''),
                             'image_url_small': channel_data.get('image_url') or ''})
    # (image_url: for the large pictures; image_url_small: the stored s800, for the small ones)

    logger.info(f"Retrieved {len(all_channels)} channels from Redis")
    return all_channels


def get_channel(channel_id):
    if not repository.channel_exists(channel_id):
        logger.warning(f"Channel not found: {channel_id}")
        raise ContentError("Channel not found", 404)
    channel_data = repository.get_channel(channel_id)
    logger.info(f"Retrieved channel information for: {channel_id}")
    return channel_data


def update_channel(channel_id, data):
    """Overwrite only the fields given with a non-null value."""
    if not data:
        logger.warning("No update data provided")
        raise ContentError("No update data provided", 400)
    if not repository.channel_exists(channel_id):
        logger.warning(f"Channel not found: {channel_id}")
        raise ContentError("Channel not found", 404)

    channel_info = repository.get_channel(channel_id)
    channel_info.update({k: v for k, v in data.items() if v is not None})
    repository.save_channel(channel_id, channel_info)
    logger.info(f"Successfully updated channel: {channel_id}")


# SRT batch uploads

def map_transcript_files(transcript_files):
    """Map uploaded '<video_id>.srt' files to their video ID, skipping invalid names."""
    file_mapping = {}
    logger.info(f"Processing {len(transcript_files)} transcript files")
    for file in transcript_files:
        if not (file and file.filename):
            logger.warning(f"Invalid file: {file}")
            continue
        original_filename = file.filename
        if not original_filename.endswith('.srt'):
            logger.warning(f"Invalid file type: {original_filename}")
            continue
        video_id_from_file = original_filename.replace('.srt', '')
        if not SRT_VIDEO_ID_PATTERN.match(video_id_from_file):
            logger.warning(f"Invalid video ID format: {video_id_from_file}")
            continue
        file_mapping[video_id_from_file] = file
        logger.info(f"Mapped file: {original_filename} -> video_id: {video_id_from_file}")
    logger.info(f"File mapping created: {list(file_mapping.keys())}")
    return file_mapping


def _upload_failure(video_id, message, **extra):
    return {"video_id": video_id, "success": False, "message": message, **extra}


def _video_id_for_log(video_data):
    video_link = video_data.get('video_link', 'unknown')
    return video_link, (get_video_id(video_link) if video_link != 'unknown' else 'unknown')


def _parse_uploaded_srt(video_id, file, uploads_dir):
    """Save the uploaded SRT and parse it. Returns (transcript, error_result)."""
    try:
        file_path = os.path.join(uploads_dir, f"{video_id}.srt")
        with file_operation_lock:
            file.save(file_path)
            logger.info(f"File saved successfully: {file_path}")
            transcript = parse_srt_file(file_path)
    except Exception as e:
        logger.error(f"Error processing uploaded SRT file for video {video_id}: {str(e)}")
        return None, _upload_failure(video_id, f"Error processing SRT file for video {video_id}")
    if not transcript:
        logger.error(f"Failed to parse uploaded SRT file for video {video_id}")
        return None, _upload_failure(video_id, f"Failed to parse SRT file for video {video_id}")
    logger.info(f"Successfully parsed uploaded SRT file for video {video_id}")
    return transcript, None


def _save_video(channel_id, video_id, video_info):
    """Save the video hash and add it to the channel list, retrying transient Redis errors."""
    for attempt in range(REDIS_SAVE_MAX_RETRIES):
        try:
            repository.save_video(channel_id, video_id, video_info, create=True)
            return None
        except Exception as redis_error:
            if attempt == REDIS_SAVE_MAX_RETRIES - 1:
                logger.error(f"Redis operation failed after {REDIS_SAVE_MAX_RETRIES} attempts for video {video_id}: {str(redis_error)}")
                return _upload_failure(video_id, f"Database operation failed: {str(redis_error)}")
            logger.warning(f"Redis operation attempt {attempt + 1} failed for video {video_id}: {str(redis_error)}, retrying...")
            time.sleep(1)


def save_uploaded_video(video_data, file_mapping, uploads_dir):
    """Validate one uploaded video, parse its SRT and save it. Returns a per-video result dict."""
    channel_id = video_data.get('channel_id')
    video_link = video_data.get('video_link')
    title = video_data.get('title')
    visibility = video_data.get('visibility', 'hidden')

    video_id = None
    try:
        if not channel_id or not video_link:
            logger.warning(f"Invalid input for video: {video_link}")
            return _upload_failure(None, f"Invalid input for video: {video_link}. channel_id and video_link are required.")

        if not repository.channel_exists(channel_id):
            logger.warning(f"Channel with id {channel_id} does not exist")
            return _upload_failure(None, f"Channel with id {channel_id} does not exist.")

        video_id = get_video_id(video_link)
        logger.info(f"Extracted video_id: '{video_id}' from URL: {video_link}")
        if not video_id:
            logger.warning(f"Invalid YouTube URL: {video_link}")
            return _upload_failure(None, f"Invalid YouTube URL: {video_link}")

        if repository.video_exists(channel_id, video_id):
            logger.info(f"Duplicate video: {video_id} in channel {channel_id}, skipping update.")
            return _upload_failure(video_id, f"Video {video_id} already exists in channel {channel_id}", duplicate=True)

        if video_id not in file_mapping:
            logger.error(f"No SRT file provided for video {video_id}")
            return _upload_failure(video_id, f"SRT file is required for video {video_id}")

        if not title:
            logger.error(f"Title is required for video {video_id}")
            return _upload_failure(video_id, f"Title is required for video {video_id}")

        transcript, error = _parse_uploaded_srt(video_id, file_mapping[video_id], uploads_dir)
        if error:
            return error

        transcript_source = "uploaded_srt"
        video_info = {
            "link": video_link,
            "video_id": video_id,
            "title": title,
            "visibility": visibility,
            "transcript": json.dumps(transcript),
            "transcript_source": transcript_source,
            "is_refined": "false",
            **refinement.origin(None, None),
            "created_at": _now_ms()
        }
        error = _save_video(channel_id, video_id, video_info)
        if error:
            return error

        logger.info(f"Successfully saved video {video_id} for channel {channel_id} with transcript source: {transcript_source}")
        return {
            "video_id": video_id,
            "success": True,
            "message": f"Video {video_id} saved successfully for channel {channel_id}",
            "transcript_source": transcript_source,
            "is_refined": "false",
            **refinement.origin(None, None),
            "transcript_count": len(transcript)
        }
    except Exception as e:
        logger.error(f"Error processing video {video_link}: {str(e)}")
        return _upload_failure(video_id, "Error processing video")


def process_video_uploads(data, file_mapping, uploads_dir):
    """Save all videos concurrently. Returns (results sorted by video_id, success_count, error_count, duplicate_ids)."""
    results = []
    duplicate_video_ids = []
    success_count = 0
    error_count = 0
    total = len(data)

    max_workers = min(VIDEO_UPLOAD_MAX_WORKERS, total)
    logger.info(f"Starting concurrent processing with {max_workers} workers for {total} videos")
    start_time = datetime.now()

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_video = {
            executor.submit(save_uploaded_video, video_data, file_mapping, uploads_dir): video_data
            for video_data in data
        }
        logger.info(f"Submitted {len(future_to_video)} tasks to thread pool")

        completed_count = 0
        try:
            for future in as_completed(future_to_video, timeout=VIDEO_UPLOAD_BATCH_TIMEOUT_SECONDS):
                completed_count += 1
                try:
                    result = future.result()
                except Exception as e:
                    video_link, video_id = _video_id_for_log(future_to_video[future])
                    results.append(_upload_failure(video_id, "Thread execution error"))
                    error_count += 1
                    logger.error(f"[{completed_count}/{total}] Thread execution error for video {video_link}: {str(e)}")
                    continue

                results.append(result)
                video_id = result.get("video_id", "unknown")
                if result.get("duplicate"):
                    duplicate_video_ids.append(result["video_id"])
                    logger.info(f"[{completed_count}/{total}] Duplicate video: {video_id}")
                elif result.get("success"):
                    success_count += 1
                    logger.info(f"[{completed_count}/{total}] Successfully processed video: {video_id}")
                else:
                    error_count += 1
                    logger.warning(f"[{completed_count}/{total}] Failed to process video: {video_id} - {result.get('message', 'Unknown error')}")
        except TimeoutError:
            logger.error(f"Batch processing timeout after {VIDEO_UPLOAD_BATCH_TIMEOUT_SECONDS} seconds. Completed {completed_count}/{total} videos")
            for future, video_data in future_to_video.items():
                if not future.done():
                    future.cancel()
                    _, video_id = _video_id_for_log(video_data)
                    results.append(_upload_failure(video_id, "Processing timeout - operation cancelled"))
                    error_count += 1
                    logger.warning(f"Cancelled video processing due to timeout: {video_id}")

    processing_time = (datetime.now() - start_time).total_seconds()
    logger.info(f"Concurrent processing completed in {processing_time:.2f} seconds. Success: {success_count}, Errors: {error_count}, Duplicates: {len(duplicate_video_ids)}")
    results.sort(key=lambda x: x.get('video_id') or '')
    return results, success_count, error_count, duplicate_video_ids


# Video lists

def list_all_videos():
    """[{channel_id, videos: [...]}] with the transcript of every video."""
    video_lists = {}
    for channel_id, video_data in repository.iter_all_videos():
        if not video_data:
            continue
        video_lists.setdefault(channel_id, []).append({
            'link': video_data['link'],
            'video_id': video_data['video_id'],
            'title': video_data['title'],
            'transcript': json.loads(video_data['transcript']),
            'created_at': video_data['created_at'],
            **refinement.status(video_data),
        })

    result = [{"channel_id": channel_id, "videos": videos} for channel_id, videos in video_lists.items()]
    logger.info(f"Retrieved video lists for {len(result)} channels")
    return result


def _decode_video(video_data):
    """Parse the JSON, timestamp and flag fields stored as strings in the video hash."""
    if 'transcript' in video_data:
        video_data['transcript'] = json.loads(video_data['transcript'])
    if 'original_transcript' in video_data:
        video_data['original_transcript'] = json.loads(video_data['original_transcript'])
    if 'created_at' in video_data:
        video_data['created_at'] = int(video_data['created_at'])
    if 'updated_at' in video_data:
        video_data['updated_at'] = int(video_data['updated_at'])
    video_data.update(refinement.status(video_data))
    video_data['tags'] = tags.stored(video_data)
    # The admin video table shows how many places are left to check; the marks come from their own route
    if 'review_marks' in video_data:
        video_data['review_count'] = len(json.loads(video_data.pop('review_marks')))
    # For evaluating auto-refine offline (transcript_service._log_review), not for any page
    video_data.pop('auto_transcript', None)
    video_data.pop('review_log', None)
    return video_data


def list_channel_videos(channel_id, visibility=VISIBILITY_ALL, *, transcripts=True):
    language = repository.get_channel(channel_id).get('language')
    if not transcripts:
        return [_listed(channel_id, video_id, video, language)
                for _, video_id, video in repository.iter_video_fields((channel_id,), LIST_FIELDS)
                if visibility in (VISIBILITY_ALL, video.get('visibility'))]
    videos = []
    for video_id, video_data in repository.iter_channel_videos(channel_id):
        if not video_data:
            continue
        if visibility != VISIBILITY_ALL and video_data['visibility'] != visibility:
            continue
        # Graded once per transcript version, then read from the video hash
        grade, new_value = difficulty.cached_grade(video_data, language)
        if new_value:
            repository.set_video_field(channel_id, video_id, 'difficulty', new_value)
        video_data = _decode_video(video_data)
        video_data['difficulty'] = grade
        videos.append(video_data)

    logger.info(f"Retrieved {len(videos)} videos for channel: {channel_id}")
    return videos


def find_video_by_id(video_id):
    """Find one admin video across all channels without requiring a channel or language filter."""
    wanted = str(video_id).strip()
    if not wanted:
        raise ContentError('Video ID is required', 400)
    for channel_id, channel in repository.iter_channels():
        if not repository.video_exists(channel_id, wanted):
            continue
        videos = list_channel_videos(channel_id, VISIBILITY_ALL, transcripts=False)
        video = next((item for item in videos if item.get('video_id') == wanted), None)
        if video:
            return {'channel_id': channel_id, 'channel': channel, 'video': video}
    raise ContentError(f'Video {wanted} not found', 404)


# What the lists across channels need of a video: everything but its transcripts
LIST_FIELDS = ('video_id', 'title', 'link', 'visibility', 'created_at', 'updated_at', 'transcript_source',
               'is_refined', 'refined_at', 'refine_version', 'refine_method', 'tags', 'difficulty', 'audio_metrics')


def _grade(channel_id, video_id, video_data, language):
    """The difficulty grade, from the video hash when it holds one, else graded from the transcript and stored."""
    grade, usable = difficulty.stored_grade(video_data, language)
    if usable:
        return grade
    grade, new_value = difficulty.cached_grade(repository.get_video(channel_id, video_id), language)
    if new_value:
        repository.set_video_field(channel_id, video_id, 'difficulty', new_value)
    return grade


def _listed(channel_id, video_id, video, language):
    """A video as the lists show it, from its LIST_FIELDS."""
    grade = _grade(channel_id, video_id, video, language)
    video = _decode_video(video)
    video.update(video_id=video_id, difficulty=grade)
    return video


def _public_videos(channels, extra=()):
    """Yield (channel, video) for every public video of the channels, graded, without transcripts
    (unless 'transcript' is in `extra`)."""
    by_id = {channel['id']: channel for channel in channels if channel.get('id')}
    for channel_id, video_id, video in repository.iter_video_fields(by_id, LIST_FIELDS + tuple(extra)):
        if video.get('visibility') != VISIBILITY_PUBLIC:
            continue
        yield by_id[channel_id], _listed(channel_id, video_id, video, by_id[channel_id].get('language'))


LIBRARY_SORTS = ('recent', 'channel', 'difficulty', 'progress')
LIBRARY_PAGE_MAX = 60


def list_library_videos(progress, language=LANGUAGE_ALL, sort='recent', offset=0, limit=24, opened=None,
                        tag_filter=()):
    """One page of the public videos of every public channel, without transcripts.

    `progress` is the user's {"<channel_id>:<video_id>": completion}, with an entry for every started
    video (opened on the quota counts, at 0%). `opened`: the keys of the videos a Free user has opened on
    the quota, the others being locked to them; None when every video is open. Sorts: recent (newest
    first), channel (by channel name, newest first within it), difficulty (easiest first, ungraded
    last), progress (furthest along first; at 0% the ones already opened on the quota first, newest first).
    `tag_filter`: topic tags; when given, only videos with at least one of them. Returns {videos, total,
    next_offset, tags}, tags being {tag: number of videos} in the language before the tag filter.
    """
    if sort not in LIBRARY_SORTS:
        raise ContentError(f"Invalid sort. Use one of: {', '.join(LIBRARY_SORTS)}", 400)
    limit = max(1, min(int(limit), LIBRARY_PAGE_MAX))
    offset = max(0, int(offset))

    videos = []
    for channel, video in _public_videos(list_channels(VISIBILITY_PUBLIC, language)):
        channel_id = channel['id']
        video['channel_id'] = channel_id
        video['channel_name'] = channel.get('name', channel_id)
        video['channel_image_url'] = avatar_url(channel.get('image_url') or '')
        key = f"{channel_id}:{video['video_id']}"
        video['progress'] = progress.get(key, 0)
        video['started'] = key in progress
        video['locked'] = opened is not None and key not in opened
        videos.append(video)

    tag_counts = {}
    for video in videos:
        for tag in video['tags']:
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
    wanted = set(tag_filter or ())
    if wanted:
        videos = [v for v in videos if wanted.intersection(v['tags'])]

    def added(video):
        return video.get('updated_at') or video.get('created_at') or 0

    # Python's sort is stable: order by recency first, then by the chosen key
    videos.sort(key=added, reverse=True)
    if sort == 'channel':
        videos.sort(key=lambda v: v['channel_name'].lower())
    elif sort == 'difficulty':
        videos.sort(key=lambda v: (v['difficulty'] or {}).get('level') or 99)
    elif sort == 'progress':
        videos.sort(key=lambda v: (-v['progress'], v['locked']))

    page = videos[offset:offset + limit]
    next_offset = offset + len(page) if offset + len(page) < len(videos) else None
    return {"videos": page, "total": len(videos), "next_offset": next_offset, "tags": tag_counts}


RECOMMENDATIONS_PER_GROUP = 4


def recommend_videos(progress, channel_id, video_id, per_group=RECOMMENDATIONS_PER_GROUP, *, focus=None):
    """Public videos to dictate next, in the language of the given video's channel, without transcripts.

    For a graded video: {level, groups: {easier, same, harder}} by difficulty level (one level down,
    the same, one up). Ungraded videos (non-English for now) get {level: None, groups: {similar}}.
    Videos the user finished are left out; untouched ones come first, then the same channel, then the newest.
    """
    channel = repository.get_channel(channel_id)
    if not channel or not repository.video_exists(channel_id, video_id):
        raise ContentError("Video not found", 404)
    from insights.coach import SKILLS, matches
    focus = focus if focus in SKILLS else None
    language = channel.get('language') or LANGUAGE_ALL

    level = None
    if channel.get('visibility') == VISIBILITY_PUBLIC:
        stored = {'difficulty': repository.get_video_field(channel_id, video_id, 'difficulty')}
        level = (_grade(channel_id, video_id, stored, channel.get('language')) or {}).get('level')
    candidates = []
    for other, video in _public_videos(list_channels(VISIBILITY_PUBLIC, language), ('transcript',) if focus else ()):
        other_id = other['id']
        if other_id == channel_id and video['video_id'] == video_id:
            continue
        done = progress.get(f"{other_id}:{video['video_id']}", 0)
        if done >= 100:
            continue
        feature = {}
        if focus:
            # Rank by share, with a small sample discount for very short videos.
            sample = (video.get('transcript') or [])[:80]
            hits = sum(matches(row, focus, language) for row in sample if isinstance(row, dict))
            if hits:
                feature = {'focus': focus, '_priority': hits / (len(sample) + 8)}
        candidates.append({
            **feature,
            'video_id': video['video_id'], 'title': video.get('title', ''), 'link': video.get('link', ''),
            'channel_id': other_id, 'channel_name': other.get('name', other_id),
            'channel_image_url': other.get('image_url', ''), 'difficulty': video.get('difficulty'),
            'progress': done,
            '_added': video.get('updated_at') or video.get('created_at') or 0,
        })

    candidates.sort(key=lambda v: v['_added'], reverse=True)
    candidates.sort(key=lambda v: (v['progress'] > 0, v['channel_id'] != channel_id))
    if focus:
        candidates.sort(key=lambda v: v.get('_priority', 0), reverse=True)
    for video in candidates:
        video.pop('_priority', None)
        del video['_added']

    if level is None:
        return {'level': None, 'groups': {'similar': candidates[:per_group]}}

    def at(target):
        return [v for v in candidates if (v['difficulty'] or {}).get('level') == target][:per_group]

    return {'level': level, 'groups': {'easier': at(level - 1), 'same': at(level), 'harder': at(level + 1)}}


def delete_video(channel_id, video_id):
    """Delete the video, drop it from the channel list and from every user's progress."""
    if not repository.video_exists(channel_id, video_id):
        logger.warning(f"Video {video_id} not found in channel {channel_id}")
        raise ContentError("Video not found", 404)

    repository.delete_video(channel_id, video_id)
    repository.remove_video_from_channel_list(channel_id, video_id)
    for user_key in repository.remove_progress_for_video(channel_id, video_id):
        logger.info(f"Removed dictation progress for video {video_id} from user {user_key}")

    logger.info(f"Successfully deleted video {video_id} from channel {channel_id}")


def update_video(channel_id, video_id, data):
    """Update title, visibility, link and topic tags if given; every other field is kept."""
    video_info = repository.get_video(channel_id, video_id)
    if not video_info:
        logger.warning(f"Video {video_id} not found in channel {channel_id}")
        raise ContentError("Video not found", 404)
    if not data:
        logger.warning("No update data provided")
        raise ContentError("No update data provided", 400)

    video_info = {}  # Patch only requested attributes. Never replay a stale transcript.
    for field in ('title', 'visibility', 'link'):
        if data.get(field) is not None:
            video_info[field] = data[field]
    if data.get('tags') is not None:
        if not isinstance(data['tags'], list) or len(tags.clean(data['tags'], len(tags.TAGS))) != len(data['tags']):
            raise ContentError(f"Unknown tags. Use: {', '.join(tags.TAGS)}", 400)
        video_info['tags'] = json.dumps(tags.clean(data['tags'], len(tags.TAGS)))
    video_info['updated_at'] = _now_ms()

    repository.save_video(channel_id, video_id, video_info)
    logger.info(f"Successfully updated video {video_id} in channel {channel_id}")


# Visibility

def update_video_visibility(channel_id, video_id, visibility):
    """Returns (success, message, status_code)"""
    try:
        video_info = repository.get_video(channel_id, video_id)
        if not video_info:
            return False, f"Video {video_id} not found in channel {channel_id}", 404

        repository.save_video(channel_id, video_id, {'visibility': visibility, 'updated_at': _now_ms()})
        logger.info(f"Successfully updated visibility for video {video_id} in channel {channel_id} to {visibility}")
        return True, f"Video {video_id} visibility updated successfully", 200

    except ContentError as e:
        return False, e.message, e.status
    except Exception as e:
        logger.error(f"Error updating visibility for video {video_id}: {str(e)}")
        return False, f"Error updating visibility for video {video_id}", 500


def process_single_video_visibility_update(channel_id, video_id, visibility):
    """Process a single video visibility update in a thread"""
    success, message, status_code = update_video_visibility(channel_id, video_id, visibility)
    return {"video_id": video_id, "success": success, "message": message, "status_code": status_code}


def batch_update_visibility(channel_id, new_visibility):
    """Returns (video_ids, results, success_count, error_count)."""
    if not new_visibility:
        logger.warning("Visibility parameter is required")
        raise ContentError("Visibility parameter is required", 400)

    video_ids = [video_id for video_id, _ in repository.iter_channel_videos(channel_id)]
    if not video_ids:
        logger.warning(f"No videos found in channel {channel_id}")
        raise ContentError(f"No videos found in channel {channel_id}", 404)

    results, success_count, error_count = run_video_batch(
        video_ids, lambda video_id: process_single_video_visibility_update(channel_id, video_id, new_visibility),
        max_workers=10)
    logger.info(f"Batch visibility update completed for channel {channel_id}: {success_count} success, {error_count} errors")
    return video_ids, results, success_count, error_count


# Random video

def pick_random_video():
    """Pick a channel weighted by its number of public videos, then a public video from it: every public
    video is as likely as any other. Returns (video, total public videos)."""
    found = list(_public_videos(list_channels(VISIBILITY_PUBLIC)))
    if not found:
        logger.warning("No public channels with videos found for random selection")
        raise ContentError("No public videos available for random selection", 404)
    total_videos = len(found)
    channel, video = random.choice(found)

    random_video = {
        'channel_id': channel['id'],
        'video_id': video['video_id'],
        'video_title': video.get('title', 'Unknown Title'),
        'video_link': video.get('link', ''),
        'channel_name': channel.get('name', 'Unknown Channel'),
        'channel_image_url': channel['image_url'],
        'language': channel.get('language', 'en'),
        'difficulty': video['difficulty'],
    }
    logger.info(f"Selected random video: {random_video['video_id']} from channel {random_video['channel_id']} (total available: {total_videos})")
    return random_video, total_videos
