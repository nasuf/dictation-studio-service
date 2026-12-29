"""HTTP layer for channels, video lists, visibility and random video. The logic lives in video_service.py."""
import json
import logging
import os

from flask import request
from flask_restx import Resource, fields
from flask_jwt_extended import get_jwt_identity, jwt_required

from config import LANGUAGE_ALL, VISIBILITY_ALL, VISIBILITY_PUBLIC
from content import repository, video_service
from content.errors import ContentError
from content.namespace import ns
from payments import plans
from users import repository as user_repository
from core.auth_helpers import admin_required, is_admin

logger = logging.getLogger(__name__)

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
        channels = request.json.get('channels', [])
        try:
            count = video_service.save_channels(channels)
            return {"message": f"{count} channel(s) information saved or updated successfully"}, 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error saving channel information: {str(e)}")
            return {"error": "Error saving channel information"}, 500

    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 500: 'Server Error'})
    def get(self):
        """Get all YouTube channel information from Redis"""
        try:
            return video_service.list_channels(request.args.get('visibility', VISIBILITY_ALL),
                                               request.args.get('language', LANGUAGE_ALL)), 200
        except Exception as e:
            logger.error(f"Error retrieving channel information: {str(e)}")
            return {"error": "Error retrieving channel information"}, 500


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
            video_service.update_channel(channel_id, request.json)
            return {"message": f"Channel {channel_id} updated successfully"}, 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error updating channel {channel_id}: {str(e)}")
            return {"error": "Error updating channel"}, 500

    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 404: 'Not Found', 500: 'Server Error'})
    def get(self, channel_id):
        """Get a specific YouTube channel information from Redis"""
        try:
            return video_service.get_channel(channel_id), 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error retrieving channel information: {str(e)}")
            return {"error": "Error retrieving channel information"}, 500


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

            file_mapping = video_service.map_transcript_files(transcript_files)
            results, success_count, error_count, duplicate_video_ids = video_service.process_video_uploads(
                data, file_mapping, uploads_dir)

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
            return {"error": "Error saving video list with transcripts"}, 500

    @jwt_required()
    @admin_required()
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 403: 'Admin only',
                       500: 'Server Error'})
    def get(self):
        """Get all YouTube video lists with transcripts from Redis"""
        try:
            return video_service.list_all_videos(), 200
        except Exception as e:
            logger.error(f"Error retrieving video lists: {str(e)}")
            return {"error": "Error retrieving video lists with transcripts"}, 500


@ns.route('/video-list/<string:channel_id>')
class YouTubeVideoListByChannel(Resource):
    @jwt_required(optional=True)
    @ns.doc(params={'visibility': 'Visibility of the videos to retrieve'})
    def get(self, channel_id):
        """Get video IDs and links for a specific channel. Signed-out visitors may browse the public ones."""
        email = get_jwt_identity()
        visibility = request.args.get('visibility', VISIBILITY_ALL) if email else VISIBILITY_PUBLIC
        # Transcripts are for the admin pages; users get each one through the quota-checked transcript route
        videos = video_service.list_channel_videos(channel_id, visibility, transcripts=bool(email and is_admin(email)))
        return {"channel_id": channel_id, "videos": videos}, 200


@ns.route('/video-list/by-id/<string:video_id>')
class YouTubeVideoById(Resource):
    @jwt_required()
    @admin_required()
    def get(self, video_id):
        """Find an admin video by ID across all channels."""
        try:
            return video_service.find_video_by_id(video_id), 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error("Error finding video %s: %s", video_id, type(e).__name__)
            return {"error": "Error finding video"}, 500

def _user_progress(email):
    """{"<channel_id>:<video_id>": completion} for the user."""
    raw = user_repository.get_user_data(email).get('dictation_progress') or '{}'
    return {key: value.get('overallCompletion', 0) for key, value in json.loads(raw).items()
            if isinstance(value, dict)}


@ns.route('/videos')
class LibraryVideos(Resource):
    @jwt_required(optional=True)
    @ns.doc(params={'language': 'Channel language, or all', 'sort': 'recent | channel | difficulty | progress',
                    'offset': 'Start of the page', 'limit': 'Page size (at most 60)',
                    'tags': 'Comma-separated topic tags: only videos with any of them'})
    def get(self):
        """A page of the public videos of every public channel, for the all-videos view. Open to signed-out visitors."""
        email = get_jwt_identity()
        try:
            return video_service.list_library_videos(
                _user_progress(email) if email else {},
                opened=plans.opened_videos(email) if email else None,
                language=request.args.get('language', LANGUAGE_ALL),
                sort=request.args.get('sort', 'recent'),
                offset=request.args.get('offset', 0, type=int),
                limit=request.args.get('limit', 24, type=int),
                tag_filter=[t for t in request.args.get('tags', '').split(',') if t],
            ), 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error listing library videos: {str(e)}")
            return {"error": "Error listing videos"}, 500

@ns.route('/recommendations/<string:channel_id>/<string:video_id>')
class VideoRecommendations(Resource):
    @jwt_required()
    @ns.doc(responses={200: 'Success', 401: 'Unauthorized', 404: 'Video not found', 500: 'Server Error'})
    def get(self, channel_id, video_id):
        """Videos to dictate next: easier, same and harder than this one (or similar ones when it isn't graded)"""
        try:
            from payments import entitlements
            email = get_jwt_identity()
            focus = request.args.get('skill')
            if focus and not entitlements.has_ai(email):
                focus = None
            return video_service.recommend_videos(_user_progress(email), channel_id, video_id, focus=focus), 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error recommending videos for {channel_id}/{video_id}: {str(e)}")
            return {"error": "Error recommending videos"}, 500

@ns.route('/video-list/<string:channel_id>/<string:video_id>')
class YouTubeVideoDelete(Resource):
    @jwt_required()
    @admin_required()
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def delete(self, channel_id, video_id):
        """Delete a specific video from a channel and remove related user progress"""
        try:
            video_service.delete_video(channel_id, video_id)
            return {"message": f"Video {video_id} deleted successfully from channel {channel_id}"}, 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error deleting video {video_id} from channel {channel_id}: {str(e)}")
            return {"error": "Error deleting video"}, 500

@ns.route('/video-list/<string:channel_id>/<string:video_id>')
class YouTubeVideoUpdate(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(ns.model('VideoUpdate', {
        'title': fields.String(required=False, description='Updated video title'),
        'visibility': fields.String(required=False, description='Updated video visibility'),
        'link': fields.String(required=False, description='Updated video link'),
        'tags': fields.List(fields.String, required=False, description='Topic tags (content/tags.py)'),
    }))
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def put(self, channel_id, video_id):
        """Update a specific video's attributes in a channel (title, visibility, link and tags, keep all other fields unchanged)"""
        try:
            video_service.update_video(channel_id, video_id, request.json)
        except ContentError as e:
            return {"error": e.message}, e.status
        return {"message": f"Video {video_id} updated successfully",
                "visibility": repository.get_video_field(channel_id, video_id, 'visibility'),
                "channel_visibility": repository.get_channel(channel_id).get('visibility')}, 200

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
            new_visibility = request.json.get('visibility')
            video_ids, results, success_count, error_count = video_service.batch_update_visibility(channel_id, new_visibility)
            return {
                "message": f"Batch visibility update completed: {success_count} successful, {error_count} failed",
                "channel_id": channel_id,
                "new_visibility": new_visibility,
                "channel_visibility": repository.get_channel(channel_id).get('visibility'),
                "total_videos": len(video_ids),
                "success_count": success_count,
                "error_count": error_count,
                "results": results
            }, 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error in batch visibility update: {str(e)}")
            return {"error": "Error in batch visibility update"}, 500

@ns.route('/random-video')
class RandomVideo(Resource):
    @jwt_required()
    @ns.doc(responses={200: 'Success', 404: 'No videos found', 500: 'Server Error'})
    def get(self):
        """Get a random video from all public channels using efficient two-step random selection"""
        try:
            random_video, total_videos = video_service.pick_random_video()
            return {"video": random_video, "total_available_videos": total_videos}, 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error selecting random video: {str(e)}")
            return {"error": "Error selecting random video"}, 500
