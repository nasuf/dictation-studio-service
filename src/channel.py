"""Channel and video routes on the service namespace: channels, video lists, visibility, random video."""
import json
import logging
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

from flask import request
from flask_restx import Resource, fields
from flask_jwt_extended import jwt_required

from config import CHANNEL_PREFIX, LANGUAGE_ALL, USER_PREFIX, VIDEO_PREFIX, VISIBILITY_ALL
from redis_manager import RedisManager
from service_ns import ns
from auth_helpers import admin_required
from transcript_utils import get_video_id, parse_srt_file

logger = logging.getLogger(__name__)

redis_manager = RedisManager()
redis_resource_client = redis_manager.get_resource_client()
redis_user_client = redis_manager.get_user_client()

# Thread lock for file operations
file_operation_lock = threading.Lock()

channel_info_model = ns.model('ChannelInfo', {
    'channels': fields.List(fields.Nested(ns.model('Channel', {
        'name': fields.String(required=True, description='YouTube channel name'),
        'id': fields.String(required=True, description='YouTube channel ID'),
        'image_url': fields.String(required=True, description='YouTube channel image URL')
    })))
})

video_list_model = ns.model('VideoList', {
    'channel_id': fields.String(required=True, description='YouTube channel ID'),
    'video_links': fields.List(fields.String, required=True, description='List of YouTube video links'),
    'titles': fields.List(fields.String, required=True, description='List of video titles')
})

@ns.route('/channel')
class YouTubeChannel(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(channel_info_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 500: 'Server Error'})
    def post(self):
        """Save YouTube channel information to Redis"""
        data = request.json
        channels = data.get('channels', [])
        
        if not channels:
            logger.warning("Invalid input: 'channels' list is empty")
            return {"error": "Invalid input. 'channels' list is required."}, 400

        try:
            for channel in channels:
                channel_name = channel.get('name')
                channel_id = channel.get('id')
                channel_image_url = channel.get('image_url')
                channel_visibility = channel.get('visibility', 'public')  # Default to 'public' if not provided
                channel_link = channel.get('link')
                channel_language = channel.get('language', 'en')
                
                if not channel_name or not channel_image_url or not channel_id:
                    logger.warning(f"Invalid input for channel {channel_id}")
                    return {"error": f"Invalid input for channel {channel_id}. Name, id, and image_url are required."}, 400

                channel_key = f"{CHANNEL_PREFIX}{channel_id}"
                channel_info = {
                    'id': channel_id,
                    'name': channel_name,
                    'image_url': channel_image_url,
                    'visibility': channel_visibility,
                    'link': channel_link,
                    'language': channel_language
                }
                redis_resource_client.hset(channel_key, mapping=channel_info)
                logger.info(f"Saved/updated channel: {channel_id}")
            
            logger.info(f"Successfully saved/updated {len(channels)} channel(s)")
            return {"message": f"{len(channels)} channel(s) information saved or updated successfully"}, 200
        except Exception as e:
            logger.error(f"Error saving channel information: {str(e)}")
            return {"error": f"Error saving channel information: {str(e)}"}, 500

    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 500: 'Server Error'})
    def get(self):
        """Get all YouTube channel information from Redis"""
        try:
            visibility = request.args.get('visibility', VISIBILITY_ALL)
            language = request.args.get('language', LANGUAGE_ALL)
            all_channels = []
            for key in redis_resource_client.scan_iter(f"{CHANNEL_PREFIX}*"):
                channel_info = redis_resource_client.hgetall(key)
                channel_data = {k: v for k, v in channel_info.items()}
                # if visibility is not public, skip
                if visibility != VISIBILITY_ALL and channel_data.get('visibility') != visibility:
                    continue
                if language != LANGUAGE_ALL and channel_data.get('language') != language:
                    continue
                if 'videos' in channel_data:
                    try:
                        channel_data['videos'] = json.loads(channel_data['videos'])
                    except Exception:
                        channel_data['videos'] = []
                all_channels.append(channel_data)
            
            logger.info(f"Retrieved {len(all_channels)} channels from Redis")
            return all_channels, 200
        except Exception as e:
            logger.error(f"Error retrieving channel information: {str(e)}")
            return {"error": f"Error retrieving channel information: {str(e)}"}, 500

@ns.route('/channel/<string:channel_id>')
class YouTubeChannelOperations(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(ns.model('ChannelUpdate', {
        'name': fields.String(required=False, description='Updated channel name'),
        'image_url': fields.String(required=False, description='Updated channel image URL'),
        'visibility': fields.String(required=False, description='Channel visibility (public, hidden, or user:user_id)')
    }))
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def put(self, channel_id):
        """Update specific fields of a YouTube channel"""
        try:
            data = request.json
            if not data:
                logger.warning("No update data provided")
                return {"error": "No update data provided"}, 400

            channel_key = f"{CHANNEL_PREFIX}{channel_id}"
            
            # Check if channel exists
            if not redis_resource_client.exists(channel_key):
                logger.warning(f"Channel not found: {channel_id}")
                return {"error": "Channel not found"}, 404
            
            # Get current channel info
            channel_info = redis_resource_client.hgetall(channel_key)
            decoded_info = {k: v for k, v in channel_info.items()}
            
            # Update only the fields that are provided in the request
            decoded_info.update({k: v for k, v in data.items() if v is not None})
            
            # Save updated channel info
            redis_resource_client.hmset(channel_key, decoded_info)
            logger.info(f"Successfully updated channel: {channel_id}")
            return {"message": f"Channel {channel_id} updated successfully"}, 200
        
        except Exception as e:
            logger.error(f"Error updating channel {channel_id}: {str(e)}")
            return {"error": f"Error updating channel: {str(e)}"}, 500

    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 404: 'Not Found', 500: 'Server Error'})
    def get(self, channel_id):
        """Get a specific YouTube channel information from Redis"""
        try:
            channel_key = f"{CHANNEL_PREFIX}{channel_id}"
            
            if not redis_resource_client.exists(channel_key):
                logger.warning(f"Channel not found: {channel_id}")
                return {"error": "Channel not found"}, 404
            
            channel_info = redis_resource_client.hgetall(channel_key)
            channel_data = {k: v for k, v in channel_info.items()}
            
            logger.info(f"Retrieved channel information for: {channel_id}")
            return channel_data, 200
        
        except Exception as e:
            logger.error(f"Error retrieving channel information: {str(e)}")
            return {"error": f"Error retrieving channel information: {str(e)}"}, 500

SRT_VIDEO_ID_PATTERN = re.compile(r'^[a-zA-Z0-9_-]+$')
VIDEO_UPLOAD_MAX_WORKERS = 5
VIDEO_UPLOAD_BATCH_TIMEOUT_SECONDS = 300
REDIS_SAVE_MAX_RETRIES = 3


def _update_channel_video_list(channel_key, update):
    """Atomically read-modify-write the channel's 'videos' JSON list.

    Uses WATCH/MULTI so concurrent uploads (threads or gunicorn workers) can't overwrite each other.
    `update` gets the current list and returns the new one, or None to leave it unchanged.
    """
    def txn(pipe):
        videos_json = pipe.hget(channel_key, 'videos')
        try:
            videos_list = json.loads(videos_json) if videos_json else []
        except Exception:
            videos_list = []
        new_list = update(videos_list)
        if new_list is not None:
            pipe.multi()
            pipe.hset(channel_key, 'videos', json.dumps(new_list))
    redis_resource_client.transaction(txn, channel_key)


def add_video_to_channel_list(channel_key, video_id):
    _update_channel_video_list(channel_key, lambda videos: None if video_id in videos else videos + [video_id])


def remove_video_from_channel_list(channel_key, video_id):
    _update_channel_video_list(channel_key, lambda videos: [v for v in videos if v != video_id] if video_id in videos else None)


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
        return None, _upload_failure(video_id, f"Error processing SRT file for video {video_id}: {str(e)}")
    if not transcript:
        logger.error(f"Failed to parse uploaded SRT file for video {video_id}")
        return None, _upload_failure(video_id, f"Failed to parse SRT file for video {video_id}")
    logger.info(f"Successfully parsed uploaded SRT file for video {video_id}")
    return transcript, None


def _save_video(channel_key, video_key, video_id, video_info):
    """Save the video hash and add it to the channel list, retrying transient Redis errors."""
    for attempt in range(REDIS_SAVE_MAX_RETRIES):
        try:
            redis_resource_client.hset(video_key, mapping=video_info)
            add_video_to_channel_list(channel_key, video_id)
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

        channel_key = f"{CHANNEL_PREFIX}{channel_id}"
        if not redis_resource_client.exists(channel_key):
            logger.warning(f"Channel with id {channel_id} does not exist")
            return _upload_failure(None, f"Channel with id {channel_id} does not exist.")

        video_id = get_video_id(video_link)
        logger.info(f"Extracted video_id: '{video_id}' from URL: {video_link}")
        if not video_id:
            logger.warning(f"Invalid YouTube URL: {video_link}")
            return _upload_failure(None, f"Invalid YouTube URL: {video_link}")

        video_key = f"{VIDEO_PREFIX}{channel_id}:{video_id}"
        if redis_resource_client.exists(video_key):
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
            "created_at": int(datetime.now(timezone.utc).timestamp() * 1000)
        }
        error = _save_video(channel_key, video_key, video_id, video_info)
        if error:
            return error

        logger.info(f"Successfully saved video {video_id} for channel {channel_id} with transcript source: {transcript_source}")
        return {
            "video_id": video_id,
            "success": True,
            "message": f"Video {video_id} saved successfully for channel {channel_id}",
            "transcript_source": transcript_source,
            "transcript_count": len(transcript)
        }
    except Exception as e:
        logger.error(f"Error processing video {video_link}: {str(e)}")
        return _upload_failure(video_id, f"Error processing video: {str(e)}")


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
                    results.append(_upload_failure(video_id, f"Thread execution error: {str(e)}"))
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


@ns.route('/video-list')
class YouTubeVideoList(Resource):
    @jwt_required()
    @admin_required()
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 500: 'Server Error'})
    @ns.param('data', 'JSON array of video data', type='string', required=True)
    @ns.param('transcript_files', 'Transcript files (optional)', type='file', required=False)
    def post(self):
        try:
            data = json.loads(request.form.get('data', '[]'))
            transcript_files = request.files.getlist('transcript_files')
            uploads_dir = os.getenv('UPLOADS_DIR', './uploads')
            os.makedirs(uploads_dir, exist_ok=True)

            if not data:
                logger.warning("Invalid input: data is required")
                return {"error": "Invalid input. Data is required."}, 400

            file_mapping = map_transcript_files(transcript_files)
            results, success_count, error_count, duplicate_video_ids = process_video_uploads(data, file_mapping, uploads_dir)

            response = {
                "results": results,
                "total_videos": len(data),
                "success_count": success_count,
                "error_count": error_count
            }
            if duplicate_video_ids:
                response["message"] = "partially success"
                response["duplicate_video_ids"] = duplicate_video_ids
            else:
                response["message"] = "success" if error_count == 0 else "partially success"

            logger.info(f"Video upload completed: {success_count} success, {error_count} errors, {len(duplicate_video_ids)} duplicates")
            return response, 200
        except Exception as e:
            logger.error(f"Error saving video list: {str(e)}")
            return {"error": f"Error saving video list with transcripts: {str(e)}"}, 500

    @jwt_required()
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 500: 'Server Error'})
    def get(self):
        """Get all YouTube video lists with transcripts from Redis"""
        try:
            video_lists = {}
            pattern = f"{VIDEO_PREFIX}*"
            for key in redis_resource_client.scan_iter(pattern):
                key_str = key
                channel_id = key_str.split(':')[1]  # video:channel_id:video_id
                video_data = redis_resource_client.hgetall(key)
                
                if not video_data:
                    continue

                video_info = {
                    'link': video_data['link'],
                    'video_id': video_data['video_id'],
                    'title': video_data['title'],
                    'transcript': json.loads(video_data['transcript']),
                    'created_at': video_data['created_at']
                }

                if channel_id not in video_lists:
                    video_lists[channel_id] = []
                video_lists[channel_id].append(video_info)

            result = []
            for channel_id, videos in video_lists.items():
                result.append({
                    "channel_id": channel_id,
                    "videos": videos
                })

            logger.info(f"Retrieved video lists for {len(result)} channels")
            return result, 200
        except Exception as e:
            logger.error(f"Error retrieving video lists: {str(e)}")
            return {"error": f"Error retrieving video lists with transcripts: {str(e)}"}, 500


@ns.route('/video-list/<string:channel_id>')
class YouTubeVideoListByChannel(Resource):
    @jwt_required()
    @ns.doc(params={'visibility': 'Visibility of the videos to retrieve'})
    def get(self, channel_id):
        """Get video IDs and links for a specific channel"""
        visibility = request.args.get('visibility', VISIBILITY_ALL)
        pattern = f"{VIDEO_PREFIX}{channel_id}:*"
        videos = []
        
        for video_key in redis_resource_client.scan_iter(pattern):
            video_data = redis_resource_client.hgetall(video_key)
            
            if video_data:
                if visibility != VISIBILITY_ALL and video_data['visibility'] != visibility:
                    continue
                
                # Parse JSON fields
                if 'transcript' in video_data:
                    video_data['transcript'] = json.loads(video_data['transcript'])
                if 'original_transcript' in video_data:
                    video_data['original_transcript'] = json.loads(video_data['original_transcript'])
                if 'created_at' in video_data:
                    video_data['created_at'] = int(video_data['created_at'])
                if 'updated_at' in video_data:
                    video_data['updated_at'] = int(video_data['updated_at'])
                if 'is_refined' in video_data:
                    video_data['is_refined'] = video_data.get('is_refined', 'false').lower() == 'true'
                else:
                    video_data['is_refined'] = False
                if 'refined_at' in video_data:
                    video_data['refined_at'] = int(video_data['refined_at'])
                videos.append(video_data)

        logger.info(f"Retrieved {len(videos)} videos for channel: {channel_id}")
        return {"channel_id": channel_id, "videos": videos}, 200

@ns.route('/video-list/<string:channel_id>/<string:video_id>')
class YouTubeVideoDelete(Resource):
    @jwt_required()
    @admin_required()
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def delete(self, channel_id, video_id):
        """Delete a specific video from a channel and remove related user progress"""
        try:
            video_key = f"{VIDEO_PREFIX}{channel_id}:{video_id}"
            if not redis_resource_client.exists(video_key):
                logger.warning(f"Video {video_id} not found in channel {channel_id}")
                return {"error": "Video not found"}, 404

            redis_resource_client.delete(video_key)

            # Remove video_id from channel's 'videos' field (JSON array in hash)
            remove_video_from_channel_list(f"{CHANNEL_PREFIX}{channel_id}", video_id)

            for user_key in redis_user_client.scan_iter(f"{USER_PREFIX}*"):
                user_data = redis_user_client.hgetall(user_key)
                if 'dictation_progress' in user_data:
                    dictation_progress = json.loads(user_data['dictation_progress'])
                    video_key = f"{channel_id}:{video_id}"
                    if video_key in dictation_progress:
                        del dictation_progress[video_key]
                        redis_user_client.hset(user_key, 'dictation_progress', json.dumps(dictation_progress))
                        logger.info(f"Removed dictation progress for video {video_id} from user {user_key}")

            logger.info(f"Successfully deleted video {video_id} from channel {channel_id}")
            return {"message": f"Video {video_id} deleted successfully from channel {channel_id}"}, 200

        except Exception as e:
            logger.error(f"Error deleting video {video_id} from channel {channel_id}: {str(e)}")
            return {"error": f"Error deleting video: {str(e)}"}, 500

@ns.route('/video-list/<string:channel_id>/<string:video_id>')
class YouTubeVideoUpdate(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(ns.model('VideoUpdate', {
        'title': fields.String(required=False, description='Updated video title'),
        'visibility': fields.String(required=False, description='Updated video visibility'),
        'link': fields.String(required=False, description='Updated video link'),
    }))
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def put(self, channel_id, video_id):
        """Update a specific video's attributes in a channel (title, visibility, and link, keep all other fields unchanged)"""
        old_video_key = f"{VIDEO_PREFIX}{channel_id}:{video_id}"
        video_info = redis_resource_client.hgetall(old_video_key)
        if not video_info:
            logger.warning(f"Video {video_id} not found in channel {channel_id}")
            return {"error": "Video not found"}, 404

        data = request.json
        if not data:
            logger.warning("No update data provided")
            return {"error": "No update data provided"}, 400

        # Update title, visibility, and link if provided
        if 'title' in data and data['title'] is not None:
            video_info['title'] = data['title']
        if 'visibility' in data and data['visibility'] is not None:
            video_info['visibility'] = data['visibility']
        if 'link' in data and data['link'] is not None:
            video_info['link'] = data['link']
        video_info['updated_at'] = int(datetime.now(timezone.utc).timestamp() * 1000)

        # Save to Redis, do not touch any other fields (e.g., transcript, original_transcript)
        video_key = f"{VIDEO_PREFIX}{channel_id}:{video_id}"
        redis_resource_client.hmset(video_key, video_info)
        logger.info(f"Successfully updated video {video_id} in channel {channel_id}")
        return {"message": f"Video {video_id} updated successfully"}, 200

# Common function to update visibility for a single video
def update_video_visibility(channel_id, video_id, visibility):
    """
    Common function to update visibility for a single video
    Returns (success, message, status_code)
    """
    try:
        video_key = f"{VIDEO_PREFIX}{channel_id}:{video_id}"
        video_info = redis_resource_client.hgetall(video_key)
        
        if not video_info:
            return False, f"Video {video_id} not found in channel {channel_id}", 404

        # Update visibility and timestamp
        video_info['visibility'] = visibility
        video_info['updated_at'] = int(datetime.now(timezone.utc).timestamp() * 1000)

        # Save to Redis
        redis_resource_client.hmset(video_key, video_info)
        logger.info(f"Successfully updated visibility for video {video_id} in channel {channel_id} to {visibility}")
        return True, f"Video {video_id} visibility updated successfully", 200

    except Exception as e:
        logger.error(f"Error updating visibility for video {video_id}: {str(e)}")
        return False, f"Error updating visibility for video {video_id}: {str(e)}", 500

def process_single_video_visibility_update(channel_id, video_id, visibility):
    """Process a single video visibility update in a thread"""
    success, message, status_code = update_video_visibility(channel_id, video_id, visibility)
    
    return {
        "video_id": video_id,
        "success": success,
        "message": message,
        "status_code": status_code
    }

# Model for batch visibility update
batch_visibility_update_model = ns.model('BatchVisibilityUpdate', {
    'visibility': fields.String(required=True, description='New visibility setting for all videos (public, hidden, or user:user_id)')
})

@ns.route('/<string:channel_id>/batch-visibility-update')
class BatchVideoVisibilityUpdate(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(batch_visibility_update_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def put(self, channel_id):
        """Update visibility for all videos in a channel using multithreading"""
        try:
            data = request.json
            new_visibility = data.get('visibility')
            
            if not new_visibility:
                logger.warning("Visibility parameter is required")
                return {"error": "Visibility parameter is required"}, 400

            # Get all videos in the channel
            pattern = f"{VIDEO_PREFIX}{channel_id}:*"
            video_keys = list(redis_resource_client.scan_iter(pattern))
            
            if not video_keys:
                logger.warning(f"No videos found in channel {channel_id}")
                return {"error": f"No videos found in channel {channel_id}"}, 404

            # Extract video IDs from keys
            video_ids = []
            for video_key in video_keys:
                # Extract video_id from key format: "video:channel_id:video_id"
                video_id = video_key.split(':')[-1]
                video_ids.append(video_id)

            results = []
            success_count = 0
            error_count = 0
            
            # Use ThreadPoolExecutor for concurrent processing
            max_workers = min(10, len(video_ids))  # Limit to 10 concurrent threads
            
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                # Submit all tasks
                future_to_video = {
                    executor.submit(process_single_video_visibility_update, channel_id, video_id, new_visibility): video_id
                    for video_id in video_ids
                }
                
                # Collect results as they complete
                for future in as_completed(future_to_video):
                    try:
                        result = future.result()
                        results.append(result)
                        
                        if result["success"]:
                            success_count += 1
                        else:
                            error_count += 1
                            
                    except Exception as e:
                        video_id = future_to_video[future]
                        error_result = {
                            "video_id": video_id,
                            "success": False,
                            "message": f"Thread execution error: {str(e)}",
                            "status_code": 500
                        }
                        results.append(error_result)
                        error_count += 1
                        logger.error(f"Thread execution error for video {video_id}: {str(e)}")

            # Sort results by video_id for consistent ordering
            results.sort(key=lambda x: x.get('video_id', ''))

            logger.info(f"Batch visibility update completed for channel {channel_id}: {success_count} success, {error_count} errors")
            
            return {
                "message": f"Batch visibility update completed: {success_count} successful, {error_count} failed",
                "channel_id": channel_id,
                "new_visibility": new_visibility,
                "total_videos": len(video_ids),
                "success_count": success_count,
                "error_count": error_count,
                "results": results
            }, 200

        except Exception as e:
            logger.error(f"Error in batch visibility update: {str(e)}")
            return {"error": f"Error in batch visibility update: {str(e)}"}, 500

@ns.route('/random-video')
class RandomVideo(Resource):
    @jwt_required()
    @ns.doc(responses={200: 'Success', 404: 'No videos found', 500: 'Server Error'})
    def get(self):
        """Get a random video from all public channels using efficient two-step random selection"""
        try:
            # Step 1: Get all public channels
            public_channels = []
            channel_pattern = f"{CHANNEL_PREFIX}*"
            
            for channel_key in redis_resource_client.scan_iter(channel_pattern):
                channel_data = redis_resource_client.hgetall(channel_key)
                
                if channel_data and channel_data.get('visibility', '').lower() == 'public':
                    channel_id = channel_key.replace(CHANNEL_PREFIX, '')
                    
                    # Count public videos in this channel
                    video_pattern = f"{VIDEO_PREFIX}{channel_id}:*"
                    public_video_count = 0
                    channel_videos = []
                    
                    for video_key in redis_resource_client.scan_iter(video_pattern):
                        video_data = redis_resource_client.hgetall(video_key)
                        if video_data and video_data.get('visibility', '').lower() == 'public':
                            public_video_count += 1
                            # Store video info for later use
                            video_id = video_key.split(':')[-1]  # Get video_id from key
                            channel_videos.append({
                                'video_id': video_id,
                                'video_data': video_data
                            })
                    
                    if public_video_count > 0:
                        public_channels.append({
                            'channel_id': channel_id,
                            'channel_data': channel_data,
                            'video_count': public_video_count,
                            'videos': channel_videos
                        })
            
            if not public_channels:
                logger.warning("No public channels with videos found for random selection")
                return {"error": "No public videos available for random selection"}, 404
            
            # Step 2: Randomly select a channel weighted by video count
            total_videos = sum(ch['video_count'] for ch in public_channels)
            
            # Create weighted selection based on number of videos in each channel
            weights = [ch['video_count'] for ch in public_channels]
            selected_channel = random.choices(public_channels, weights=weights, k=1)[0]
            
            # Step 3: Randomly select a video from the chosen channel
            selected_video_info = random.choice(selected_channel['videos'])
            
            # Build response
            random_video = {
                'channel_id': selected_channel['channel_id'],
                'video_id': selected_video_info['video_id'],
                'video_title': selected_video_info['video_data'].get('title', 'Unknown Title'),
                'video_link': selected_video_info['video_data'].get('link', ''),
                'channel_name': selected_channel['channel_data'].get('name', 'Unknown Channel'),
                'channel_image_url': selected_channel['channel_data'].get('image_url', ''),
                'language': selected_channel['channel_data'].get('language', 'en')
            }
            
            logger.info(f"Selected random video: {random_video['video_id']} from channel {random_video['channel_id']} (total available: {total_videos})")
            return {
                "video": random_video,
                "total_available_videos": total_videos
            }, 200
            
        except Exception as e:
            logger.error(f"Error selecting random video: {str(e)}")
            return {"error": f"Error selecting random video: {str(e)}"}, 500
