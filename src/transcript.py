"""Transcript routes on the service namespace: fetch, edit, restore, summary, filters, refined flag."""
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

from flask import request, jsonify
from flask_restx import Resource, fields
from flask_jwt_extended import jwt_required

from config import TRANSCRIPT_FILTERS_PREFIX, VIDEO_PREFIX
from redis_manager import RedisManager
from service_ns import ns
from auth_helpers import admin_required
from transcript_utils import download_transcript_from_youtube_transcript_api, get_video_id, parse_srt_file

logger = logging.getLogger(__name__)

redis_manager = RedisManager()
redis_resource_client = redis_manager.get_resource_client()
redis_user_client = redis_manager.get_user_client()

youtube_url_model = ns.model('YouTubeURL', {
    'url': fields.String(required=True, description='YouTube video URL')
})

transcript_update_model = ns.model('TranscriptUpdate', {
    'index': fields.Integer(required=True, description='Index of the transcript item to update'),
    'start': fields.Float(required=True, description='Start time of the transcript item'),
    'end': fields.Float(required=True, description='End time of the transcript item'),
    'transcript': fields.String(required=True, description='Updated transcript text')
})

full_transcript_update_model = ns.model('FullTranscriptUpdate', {
    'transcript': fields.List(fields.Nested(ns.model('TranscriptItem', {
        'start': fields.Float(required=True, description='Start time of the transcript item'),
        'end': fields.Float(required=True, description='End time of the transcript item'),
        'transcript': fields.String(required=True, description='Transcript text')
    })))
})

# New model for batch transcript updates
batch_transcript_update_model = ns.model('BatchTranscriptUpdate', {
    'videos': fields.List(fields.Nested(ns.model('VideoTranscriptUpdate', {
        'video_id': fields.String(required=True, description='Video ID'),
        'transcript': fields.List(fields.Nested(ns.model('TranscriptItem', {
            'start': fields.Float(required=True, description='Start time of the transcript item'),
            'end': fields.Float(required=True, description='End time of the transcript item'),
            'transcript': fields.String(required=True, description='Transcript text')
        })))
    })))
})

# Common function to restore transcript for a single video
def restore_video_transcript(channel_id, video_id):
    """
    Common function to restore transcript for a single video
    Returns (success, message, status_code)
    """
    try:
        video_key = f"{VIDEO_PREFIX}{channel_id}:{video_id}"
        video_data = redis_resource_client.hgetall(video_key)
        
        if not video_data:
            return False, f"Video {video_id} not found in channel {channel_id}", 404

        restored = False
        # Firstly, try to restore from original_transcript
        if 'original_transcript' in video_data:
            try:
                original_transcript = json.loads(video_data['original_transcript'])
                # update transcript
                redis_resource_client.hset(video_key, 'transcript', json.dumps(original_transcript))
                # delete original_transcript field
                redis_resource_client.hdel(video_key, 'original_transcript')
                restored = True
                logger.info(f"Successfully restored transcript from original_transcript for video {video_id}")
            except Exception as e:
                logger.error(f"Failed to restore from original_transcript: {str(e)}")
                # try to restore from SRT file

        # if failed to restore from original_transcript, try to restore from SRT file
        if not restored:
            uploads_dir = os.getenv('UPLOADS_DIR', './uploads')
            filename = f"{video_id}.srt"
            file_path = os.path.join(uploads_dir, filename)

            if not os.path.exists(file_path):
                return False, f"SRT file not found and no original transcript available for video {video_id}", 404

            transcript = parse_srt_file(file_path)
            if transcript is None:
                return False, f"Unable to parse SRT file for video: {video_id}", 500

            redis_resource_client.hset(video_key, 'transcript', json.dumps(transcript))
            # delete original_transcript field
            redis_resource_client.hdel(video_key, 'original_transcript')
            logger.info(f"Successfully restored transcript from SRT file for video {video_id}")

        return True, f"Transcript restored successfully for video {video_id}", 200

    except Exception as e:
        logger.error(f"Error restoring transcript for video {video_id}: {str(e)}")
        return False, f"Error restoring transcript for video {video_id}: {str(e)}", 500

# Common function to update transcript for a single video
def update_video_transcript(channel_id, video_id, new_transcript):
    """
    Common function to update transcript for a single video
    Returns (success, message, status_code)
    """
    try:
        if not new_transcript:
            return False, "Transcript data is required", 400

        video_key = f"{VIDEO_PREFIX}{channel_id}:{video_id}"
        video_data = redis_resource_client.hgetall(video_key)
        
        if not video_data:
            return False, f"Video {video_id} not found in channel {channel_id}", 404

        # copy original transcript to original_transcript
        # if original_transcript field is not existing, get current transcript from redis then copy to original_transcript
        if 'original_transcript' not in video_data:
            original_transcript = json.loads(video_data['transcript'])
            redis_resource_client.hset(video_key, 'original_transcript', json.dumps(original_transcript))   

        # update updated_at
        redis_resource_client.hset(video_key, 'updated_at', int(datetime.now(timezone.utc).timestamp() * 1000))
        redis_resource_client.hset(video_key, 'transcript', json.dumps(new_transcript))
        
        logger.info(f"Updated transcript for video {video_id} in channel {channel_id}")
        return True, f"Transcript updated successfully for video {video_id}", 200

    except Exception as e:
        logger.error(f"Error updating transcript for video {video_id}: {str(e)}")
        return False, f"Error updating transcript for video {video_id}: {str(e)}", 500

@ns.route('/transcript')
class YouTubeTranscript(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(youtube_url_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 500: 'Server Error'})
    def post(self):
        """Get the transcript for a YouTube video"""
        data = request.json
        youtube_url = data.get('url')
        
        video_id = get_video_id(youtube_url)
        if not video_id:
            logger.warning(f"Invalid YouTube URL: {youtube_url}")
            return {"error": "Invalid YouTube URL"}, 400

        transcript = download_transcript_from_youtube_transcript_api(video_id)
        if transcript is None:
            logger.error(f"Unable to download transcript for video: {video_id}")
            return {"error": "Unable to download transcript"}, 500

        logger.info(f"Successfully retrieved transcript for video: {video_id}")
        return jsonify(transcript)

@ns.route('/video-transcript/<string:channel_id>/<string:video_id>')
class VideoTranscript(Resource):
    @jwt_required()
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 500: 'Server Error'})
    def get(self, channel_id, video_id):
        """Get transcript for a specific video in a channel"""
        try:
            video_key = f"{VIDEO_PREFIX}{channel_id}:{video_id}"
            video_data = redis_resource_client.hgetall(video_key)
            
            if not video_data:
                logger.warning(f"Video {video_id} not found in channel {channel_id}")
                return {"error": "Video not found"}, 404
            
            logger.info(f"Retrieved transcript for video {video_id} in channel {channel_id}")
            return {
                "channel_id": channel_id,
                "video_id": video_id,
                "title": video_data['title'],
                "transcript": json.loads(video_data['transcript'])
            }, 200

        except Exception as e:
            logger.error(f"Error retrieving transcript for video {video_id} in channel {channel_id}: {str(e)}")
            return {"error": f"Error retrieving video transcript: {str(e)}"}, 500

@ns.route('/<string:channel_id>/<string:video_id>/transcript')
class VideoTranscriptUpdate(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(transcript_update_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def put(self, channel_id, video_id):
        """Update a specific transcript item for a video"""
        try:
            data = request.json
            index = data.get('index')
            transcript_item = {
                'start': data.get('start'),
                'end': data.get('end'),
                'transcript': data.get('transcript')
            }

            video_key = f"{VIDEO_PREFIX}{channel_id}:{video_id}"
            video_data = redis_resource_client.hgetall(video_key)
            
            if not video_data:
                logger.warning(f"Video {video_id} not found in channel {channel_id}")
                return {"error": "Video not found"}, 404

            transcript = json.loads(video_data['transcript'])
            if 0 <= index < len(transcript):
                transcript[index] = transcript_item
                redis_resource_client.hset(video_key, 'transcript', json.dumps(transcript))
                logger.info(f"Updated transcript item {index} for video {video_id} in channel {channel_id}")
                return {"message": "Transcript item updated successfully"}, 200
            else:
                logger.warning(f"Invalid transcript index: {index}")
                return {"error": "Invalid transcript index"}, 400

        except Exception as e:
            logger.error(f"Error updating transcript: {str(e)}")
            return {"error": f"Error updating transcript: {str(e)}"}, 500

@ns.route('/<string:channel_id>/<string:video_id>/full-transcript')
class FullVideoTranscriptUpdate(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(full_transcript_update_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def put(self, channel_id, video_id):
        """Update the entire transcript for a video, meanwhile copy original transcript to original_transcript"""
        data = request.json
        new_transcript = data.get('transcript')
        
        success, message, status_code = update_video_transcript(channel_id, video_id, new_transcript)
        
        if success:
            return {"message": message}, status_code
        else:
            return {"error": message}, status_code

def process_single_video_transcript(channel_id, video_data):
    """Process a single video transcript update in a thread"""
    video_id = video_data.get('video_id')
    transcript = video_data.get('transcript')
    
    if not video_id or not transcript:
        error_msg = f"Invalid data for video {video_id}: video_id and transcript are required"
        return {"video_id": video_id, "success": False, "message": error_msg, "status_code": 400}
    
    success, message, status_code = update_video_transcript(channel_id, video_id, transcript)
    
    return {
        "video_id": video_id,
        "success": success,
        "message": message,
        "status_code": status_code
    }

@ns.route('/<string:channel_id>/batch-transcript-update')
class BatchTranscriptUpdate(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(batch_transcript_update_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def put(self, channel_id):
        """Update transcripts for multiple videos in a channel using multithreading"""
        try:
            data = request.json
            videos = data.get('videos', [])
            
            if not videos:
                logger.warning("No video data provided")
                return {"error": "Videos data is required"}, 400

            results = []
            success_count = 0
            error_count = 0
            
            # Use ThreadPoolExecutor for concurrent processing
            max_workers = min(10, len(videos))  # Limit to 10 concurrent threads
            
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                # Submit all tasks
                future_to_video = {
                    executor.submit(process_single_video_transcript, channel_id, video_data): video_data
                    for video_data in videos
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
                        video_data = future_to_video[future]
                        video_id = video_data.get('video_id', 'unknown')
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

            logger.info(f"Batch transcript update completed for channel {channel_id}: {success_count} success, {error_count} errors")
            
            return {
                "message": f"Batch update completed: {success_count} successful, {error_count} failed",
                "success_count": success_count,
                "error_count": error_count,
                "results": results
            }, 200

        except Exception as e:
            logger.error(f"Error in batch transcript update: {str(e)}")
            return {"error": f"Error in batch transcript update: {str(e)}"}, 500

def process_single_video_restore(channel_id, video_data):
    """Process a single video transcript restore in a thread"""
    video_id = video_data.get('video_id')
    
    if not video_id:
        error_msg = f"Invalid data: video_id is required"
        return {"video_id": video_id, "success": False, "message": error_msg, "status_code": 400}
    
    success, message, status_code = restore_video_transcript(channel_id, video_id)
    
    return {
        "video_id": video_id,
        "success": success,
        "message": message,
        "status_code": status_code
    }

# New model for batch restore
batch_restore_model = ns.model('BatchRestore', {
    'videos': fields.List(fields.Nested(ns.model('VideoRestore', {
        'video_id': fields.String(required=True, description='Video ID')
    })))
})

@ns.route('/<string:channel_id>/batch-restore-transcripts')
class BatchRestoreTranscripts(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(batch_restore_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def put(self, channel_id):
        """Restore transcripts for multiple videos in a channel using multithreading"""
        try:
            data = request.json
            videos = data.get('videos', [])
            
            if not videos:
                logger.warning("No video data provided")
                return {"error": "Videos data is required"}, 400

            results = []
            success_count = 0
            error_count = 0
            
            # Use ThreadPoolExecutor for concurrent processing
            max_workers = min(10, len(videos))  # Limit to 10 concurrent threads
            
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                # Submit all tasks
                future_to_video = {
                    executor.submit(process_single_video_restore, channel_id, video_data): video_data
                    for video_data in videos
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
                        video_data = future_to_video[future]
                        video_id = video_data.get('video_id', 'unknown')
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

            logger.info(f"Batch transcript restore completed for channel {channel_id}: {success_count} success, {error_count} errors")
            
            return {
                "message": f"Batch restore completed: {success_count} successful, {error_count} failed",
                "success_count": success_count,
                "error_count": error_count,
                "results": results
            }, 200

        except Exception as e:
            logger.error(f"Error in batch transcript restore: {str(e)}")
            return {"error": f"Error in batch transcript restore: {str(e)}"}, 500

@ns.route('/<string:channel_id>/<string:video_id>/restore-transcript')
class RestoreVideoTranscript(Resource):
    @jwt_required()
    @admin_required()
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 404: 'Not Found', 500: 'Server Error'})
    def post(self, channel_id, video_id):
        """Restore transcript for a specific video from original_transcript or SRT file"""
        success, message, status_code = restore_video_transcript(channel_id, video_id)
        
        if success:
            # Get the restored transcript to return
            video_key = f"{VIDEO_PREFIX}{channel_id}:{video_id}"
            video_data = redis_resource_client.hgetall(video_key)
            
            return {
                "channel_id": channel_id,
                "video_id": video_id,
                "title": video_data['title'],
                "transcript": json.loads(redis_resource_client.hget(video_key, 'transcript'))
            }, status_code
        else:
            return {"error": message}, status_code

@ns.route('/<string:channel_id>/transcript-summary')
class ChannelTranscriptSummary(Resource):
    @jwt_required()
    @admin_required()
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def get(self, channel_id):
        """Get transcript summary for all videos in a channel"""
        try:
            pattern = f"{VIDEO_PREFIX}{channel_id}:*"
            transcript_summaries = []
            
            for video_key in redis_resource_client.scan_iter(pattern):
                video_data = redis_resource_client.hgetall(video_key)
                
                if video_data:
                    video_id = video_data.get('video_id')
                    title = video_data.get('title', '')
                    
                    # Parse transcript to get count
                    transcript_count = 0
                    if 'transcript' in video_data:
                        try:
                            transcript = json.loads(video_data['transcript'])
                            transcript_count = len(transcript) if transcript else 0
                        except Exception:
                            transcript_count = 0
                    
                    # Check if original transcript exists
                    has_original = 'original_transcript' in video_data
                    
                    # Get last updated timestamp
                    last_updated = None
                    if 'updated_at' in video_data:
                        try:
                            last_updated = int(video_data['updated_at'])
                        except Exception:
                            last_updated = None
                    if 'is_refined' in video_data:
                        is_refined = video_data.get('is_refined', 'false').lower() == 'true'
                    else:
                        is_refined = False
                    if 'refined_at' in video_data:
                        refined_at = int(video_data['refined_at'])
                    else:
                        refined_at = None
                    
                    transcript_summaries.append({
                        'video_id': video_id,
                        'title': title,
                        'transcript_count': transcript_count,
                        'has_original': has_original,
                        'last_updated': last_updated,
                        'is_refined': is_refined,
                        'refined_at': refined_at
                    })
            
            # Sort by video_id for consistent ordering
            transcript_summaries.sort(key=lambda x: x.get('video_id', ''))
            
            logger.info(f"Retrieved transcript summary for {len(transcript_summaries)} videos in channel {channel_id}")
            return {
                "channel_id": channel_id,
                "total_videos": len(transcript_summaries),
                "summaries": transcript_summaries
            }, 200

        except Exception as e:
            logger.error(f"Error retrieving transcript summary for channel {channel_id}: {str(e)}")
            return {"error": f"Error retrieving transcript summary: {str(e)}"}, 500

def apply_filters_to_transcript(transcript, filters):
    """Apply filters to a transcript and return the filtered transcript with filter statistics"""
    import re
    
    filtered_transcript = []
    filter_stats = {filter_text: 0 for filter_text in filters}
    
    # First pass: apply filters and identify empty items
    for item in transcript:
        original_text = item.get('transcript', '')
        filtered_text = original_text
        
        # Apply each filter to remove matching text and count occurrences
        for filter_text in filters:
            # Create a case-insensitive regex to match the filter text
            regex = re.compile(re.escape(filter_text), re.IGNORECASE)
            
            # Count matches before removing them
            matches = regex.findall(filtered_text)
            filter_stats[filter_text] += len(matches)
            
            # Remove the matched text
            filtered_text = regex.sub('', filtered_text).strip()
            
            # Clean up extra spaces
            filtered_text = re.sub(r'\s+', ' ', filtered_text).strip()
        
        # Add item with filtered text and mark if it's empty
        filtered_transcript.append({
            'start': item.get('start', 0),
            'end': item.get('end', 0),
            'transcript': filtered_text,
            'is_empty': len(filtered_text) == 0
        })
    
    # Second pass: adjust timestamps for empty items
    for i, item in enumerate(filtered_transcript):
        if item.get('is_empty', False):
            current_start = item['start']
            current_end = item['end']
            
            # Find previous non-empty item
            prev_index = i - 1
            while prev_index >= 0 and filtered_transcript[prev_index].get('is_empty', False):
                prev_index -= 1
            
            # Find next non-empty item
            next_index = i + 1
            while next_index < len(filtered_transcript) and filtered_transcript[next_index].get('is_empty', False):
                next_index += 1
            
            # Apply the corrected logic:
            # 1. If previous sentence exists, extend its end time to current item's end time, then stop processing
            if prev_index >= 0:
                filtered_transcript[prev_index]['end'] = current_end
            # 2. Otherwise (no previous sentence), if next sentence exists, move next sentence's start time to current item's start time
            elif next_index < len(filtered_transcript):
                filtered_transcript[next_index]['start'] = current_start
    
    # Third pass: remove empty items and clean up the is_empty flag
    final_transcript = []
    for item in filtered_transcript:
        if not item.get('is_empty', False):
            # Remove the is_empty flag before adding to final result
            final_item = {
                'start': item['start'],
                'end': item['end'],
                'transcript': item['transcript']
            }
            final_transcript.append(final_item)
    
    return final_transcript, filter_stats

def process_single_video_filter_application(channel_id, video_id, filters):
    """Process filter application for a single video in a thread"""
    try:
        video_key = f"{VIDEO_PREFIX}{channel_id}:{video_id}"
        video_data = redis_resource_client.hgetall(video_key)
        
        if not video_data:
            return {
                "video_id": video_id,
                "success": False,
                "message": f"Video {video_id} not found in channel {channel_id}",
                "status_code": 404
            }

        # Get current transcript
        try:
            current_transcript = json.loads(video_data.get('transcript', '[]'))
        except Exception as e:
            return {
                "video_id": video_id,
                "success": False,
                "message": f"Failed to parse transcript for video {video_id}: {str(e)}",
                "status_code": 500
            }

        if not current_transcript:
            return {
                "video_id": video_id,
                "success": False,
                "message": f"No transcript found for video {video_id}",
                "status_code": 404
            }

        # Save original transcript if not already saved
        if 'original_transcript' not in video_data:
            redis_resource_client.hset(video_key, 'original_transcript', json.dumps(current_transcript))

        # Apply filters to transcript
        filtered_transcript, filter_stats = apply_filters_to_transcript(current_transcript, filters)
        
        # Update transcript in Redis
        redis_resource_client.hset(video_key, 'transcript', json.dumps(filtered_transcript))
        redis_resource_client.hset(video_key, 'updated_at', int(datetime.now(timezone.utc).timestamp() * 1000))
        
        # Calculate total changes made
        total_changes = sum(filter_stats.values())
        
        # Create detailed filter statistics message
        filter_details = []
        for filter_text, count in filter_stats.items():
            if count > 0:
                filter_details.append(f"'{filter_text}': {count} times")
        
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
            "transcript": filtered_transcript
        }

    except Exception as e:
        logger.error(f"Error applying filters to video {video_id}: {str(e)}")
        return {
            "video_id": video_id,
            "success": False,
            "message": f"Error applying filters to video {video_id}: {str(e)}",
            "status_code": 500
        }

# Model for transcript filters
transcript_filters_model = ns.model('TranscriptFilters', {
    'filters': fields.List(fields.String, required=True, description='List of filter strings to save')
})

# Model for batch apply filters
batch_apply_filters_model = ns.model('BatchApplyFilters', {
    'video_ids': fields.List(fields.String, required=True, description='List of video IDs to apply filters to'),
    'filters': fields.List(fields.String, required=True, description='List of filter strings to apply')
})

# Model for single video apply filters
single_video_apply_filters_model = ns.model('SingleVideoApplyFilters', {
    'filters': fields.List(fields.String, required=True, description='List of filter strings to apply')
})

# Model for marking video as refined
mark_video_refined_model = ns.model('MarkVideoRefined', {
    'is_refined': fields.Boolean(required=True, description='Whether the video transcript is marked as refined')
})

@ns.route('/<string:channel_id>/transcript-filters')
class TranscriptFilters(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(transcript_filters_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 500: 'Server Error'})
    def post(self, channel_id):
        """Save transcript filters for a channel"""
        try:
            data = request.json
            filters = data.get('filters', [])
            
            if not filters:
                logger.warning("No filters provided")
                return {"error": "Filters list is required"}, 400

            # Save filters to Redis using channel-specific key
            filters_key = f"{TRANSCRIPT_FILTERS_PREFIX}{channel_id}"
            redis_resource_client.set(filters_key, json.dumps(filters))
            
            logger.info(f"Saved {len(filters)} transcript filters for channel {channel_id}")
            return {
                "message": f"Successfully saved {len(filters)} filters for channel {channel_id}",
                "filters": filters
            }, 200

        except Exception as e:
            logger.error(f"Error saving transcript filters for channel {channel_id}: {str(e)}")
            return {"error": f"Error saving transcript filters: {str(e)}"}, 500

    @jwt_required()
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def get(self, channel_id):
        """Get transcript filters for a channel"""
        try:
            filters_key = f"{TRANSCRIPT_FILTERS_PREFIX}{channel_id}"
            filters_json = redis_resource_client.get(filters_key)
            
            if filters_json:
                filters = json.loads(filters_json)
                logger.info(f"Retrieved {len(filters)} transcript filters for channel {channel_id}")
                return {
                    "channel_id": channel_id,
                    "filters": filters
                }, 200
            else:
                logger.info(f"No transcript filters found for channel {channel_id}")
                return {
                    "channel_id": channel_id,
                    "filters": []
                }, 200

        except Exception as e:
            logger.error(f"Error retrieving transcript filters for channel {channel_id}: {str(e)}")
            return {"error": f"Error retrieving transcript filters: {str(e)}"}, 500

@ns.route('/<string:channel_id>/<string:video_id>/apply-filters')
class SingleVideoApplyFilters(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(single_video_apply_filters_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def post(self, channel_id, video_id):
        """Apply filters to a single video transcript"""
        try:
            data = request.json
            filters = data.get('filters', [])
            
            if not filters:
                logger.warning("No filters provided")
                return {"error": "Filters list is required"}, 400

            # Use the existing function to process single video filter application
            result = process_single_video_filter_application(channel_id, video_id, filters)
            
            if result["success"]:
                logger.info(f"Successfully applied {len(filters)} filters to video {video_id} in channel {channel_id}")
                return {
                    "message": f"Successfully applied {len(filters)} filters to video transcript",
                    "channel_id": channel_id,
                    "video_id": video_id,
                    "filters_applied": len(filters),
                    "total_changes": result.get("total_changes", 0),
                    "filter_stats": result.get("filter_stats", {}),
                    "transcript": result.get("transcript", [])
                }, 200
            else:
                logger.error(f"Failed to apply filters to video {video_id} in channel {channel_id}: {result.get('message', 'Unknown error')}")
                return {
                    "error": result.get("message", "Failed to apply filters"),
                    "channel_id": channel_id,
                    "video_id": video_id
                }, result.get("status_code", 500)

        except Exception as e:
            logger.error(f"Error applying filters to video {video_id} in channel {channel_id}: {str(e)}")
            return {"error": f"Error applying filters: {str(e)}"}, 500

@ns.route('/<string:channel_id>/batch-apply-filters')
class BatchApplyFilters(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(batch_apply_filters_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def post(self, channel_id):
        """Apply filters to multiple videos in a channel using multithreading"""
        try:
            data = request.json
            video_ids = data.get('video_ids', [])
            filters = data.get('filters', [])
            
            if not video_ids:
                logger.warning("No video IDs provided")
                return {"error": "Video IDs list is required"}, 400
                
            if not filters:
                logger.warning("No filters provided")
                return {"error": "Filters list is required"}, 400

            results = []
            success_count = 0
            error_count = 0
            
            # Use ThreadPoolExecutor for concurrent processing
            max_workers = min(5, len(video_ids))  # Limit to 5 concurrent threads as requested
            
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                # Submit all tasks
                future_to_video = {
                    executor.submit(process_single_video_filter_application, channel_id, video_id, filters): video_id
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

            logger.info(f"Batch filter application completed for channel {channel_id}: {success_count} success, {error_count} errors")
            
            return {
                "message": f"Batch filter application completed: {success_count} successful, {error_count} failed",
                "channel_id": channel_id,
                "total_videos": len(video_ids),
                "success_count": success_count,
                "error_count": error_count,
                "filters_applied": len(filters),
                "results": results
            }, 200

        except Exception as e:
            logger.error(f"Error in batch filter application: {str(e)}")
            return {"error": f"Error in batch filter application: {str(e)}"}, 500

@ns.route('/<string:channel_id>/<string:video_id>/mark-refined')
class MarkVideoRefined(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(mark_video_refined_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def post(self, channel_id, video_id):
        """Mark or unmark a video transcript as refined"""
        try:
            data = request.json
            is_refined = data.get('is_refined', False)
            
            video_key = f"{VIDEO_PREFIX}{channel_id}:{video_id}"
            video_data = redis_resource_client.hgetall(video_key)
            
            if not video_data:
                logger.warning(f"Video {video_id} not found in channel {channel_id}")
                return {"error": f"Video {video_id} not found in channel {channel_id}"}, 404

            # Update the refined status in Redis
            redis_resource_client.hset(video_key, 'is_refined', str(is_refined).lower())
            # If is_refined is True, set refined_at to current timestamp otherwise remove the refined_at field
            if is_refined:
                redis_resource_client.hset(video_key, 'refined_at', int(datetime.now(timezone.utc).timestamp() * 1000))
            else:
                redis_resource_client.hdel(video_key, 'refined_at')
            # Update updated_at
            redis_resource_client.hset(video_key, 'updated_at', int(datetime.now(timezone.utc).timestamp() * 1000))
            
            status_text = "refined" if is_refined else "unrefined"
            logger.info(f"Successfully marked video {video_id} in channel {channel_id} as {status_text}")
            
            return {
                "message": f"Video {video_id} marked as {status_text} successfully",
                "channel_id": channel_id,
                "video_id": video_id,
                "is_refined": is_refined,
                "refined_at": int(datetime.now(timezone.utc).timestamp() * 1000)
            }, 200

        except Exception as e:
            logger.error(f"Error marking video {video_id} as refined: {str(e)}")
            return {"error": f"Error marking video as refined: {str(e)}"}, 500

    @jwt_required()
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def get(self, channel_id, video_id):
        """Get the refined status of a video"""
        try:
            video_key = f"{VIDEO_PREFIX}{channel_id}:{video_id}"
            video_data = redis_resource_client.hgetall(video_key)
            
            if not video_data:
                logger.warning(f"Video {video_id} not found in channel {channel_id}")
                return {"error": f"Video {video_id} not found in channel {channel_id}"}, 404

            is_refined = video_data.get('is_refined', 'false').lower() == 'true'
            refined_at = video_data.get('refined_at')
            
            return {
                "channel_id": channel_id,
                "video_id": video_id,
                "is_refined": is_refined,
                "refined_at": int(refined_at) if refined_at else None
            }, 200

        except Exception as e:
            logger.error(f"Error getting refined status for video {video_id}: {str(e)}")
            return {"error": f"Error getting refined status: {str(e)}"}, 500
