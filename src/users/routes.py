"""HTTP layer for /user: progress, duration, config, missed words, quota and usage stats.
The logic lives in progress_service.py and settings_service.py."""
from flask import request
from flask_restx import Resource, fields
from flask_jwt_extended import get_jwt_identity, jwt_required
import json
import logging
from core.auth_helpers import require_admin_role, admin_required
from payments import audit
from payments.plans import get_plan_name_by_duration, init_quota, update_user_plan, check_dictation_quota, register_dictation_video, opened_videos
from users import progress_service, repository, settings_service
from users.errors import UserError
from users.namespace import user_ns

# Configure logging
logger = logging.getLogger(__name__)

# Define model for dictation progress
dictation_progress_model = user_ns.model('DictationProgress', {
    'channelId': fields.String(required=True, description='Channel ID'),
    'videoId': fields.String(required=True, description='Video ID'),
    'transcriptVersion': fields.String(required=False, description='Edition loaded by this exercise'),
    'userInput': fields.Raw(required=True, description='User input for dictation'),
    'currentTime': fields.Integer(required=True, description='Current timestamp'),
    'overallCompletion': fields.Integer(required=True, description='Overall completion percentage'),
    'duration': fields.Integer(required=True, description='Duration in seconds')
})

# Add new model definition
video_duration_model = user_ns.model('VideoDuration', {
    'channelId': fields.String(required=True, description='Channel ID'),
    'videoId': fields.String(required=True, description='Video ID'),
    'duration': fields.Integer(required=True, description='Duration in seconds')
})

# Add new model definition for user configuration
user_config_model = user_ns.model('UserConfig', {
    'playback_speed': fields.Float(description='Playback speed'),
    'auto_repeat': fields.Boolean(description='Auto-repeat setting'),
    'language_preference': fields.String(description='Language preference'),
    'theme_preference': fields.String(description='Theme preference'),
    'shortcuts': fields.Raw(description='Custom shortcuts')
})

# Add new model definition for missed words
missed_words_model = user_ns.model('MissedWords', {
    'words': fields.List(fields.String, required=True, description='Array of missed words')
})

# Add new structured missed words model
structured_missed_words_model = user_ns.model('StructuredMissedWords', {
    'words': fields.Raw(required=True, description='Object of missed words grouped by language')
})


def _error(e):
    return {"error": e.message}, e.status


@user_ns.route('/progress')
class DictationProgress(Resource):
    @jwt_required()
    @user_ns.expect(dictation_progress_model)
    @user_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 500: 'Server Error'})
    def post(self):
        """Update user's dictation progress and video duration"""
        try:
            progress_data = request.json
            required_fields = ['channelId', 'videoId', 'userInput', 'currentTime', 'overallCompletion', 'duration']
            if not all(field in progress_data for field in required_fields):
                return {"error": "Missing required fields"}, 400

            durations = progress_service.save_progress(get_jwt_identity(), progress_data)
            return {"message": "Dictation progress and video duration updated successfully", **durations}, 200
        except UserError as e:
            return _error(e)
        except Exception as e:
            logger.error(f"Error updating progress and duration: {str(e)}")
            return {"error": "An error occurred while updating progress and duration"}, 500

    @jwt_required()
    @user_ns.doc(params={'channelId': 'Channel ID', 'videoId': 'Video ID'},
        responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 404: 'Not Found', 500: 'Server Error'})
    def get(self):
        """Get user's dictation progress for a specific video"""
        try:
            channel_id = request.args.get('channelId')
            video_id = request.args.get('videoId')
            if not channel_id or not video_id:
                return {"error": "channelId and videoId are required"}, 400
            return progress_service.get_video_progress(get_jwt_identity(), channel_id, video_id), 200
        except UserError as e:
            return _error(e)
        except Exception as e:
            logger.error(f"Error retrieving dictation progress: {str(e)}")
            return {"error": "An error occurred while retrieving dictation progress"}, 500

@user_ns.route('/progress/channel')
class ChannelDictationProgress(Resource):
    @jwt_required()
    @user_ns.doc(params={'channelId': 'Channel ID'},
            responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 404: 'Not Found', 500: 'Server Error'})
    def get(self):
        """Get user's dictation progress for all videos in a specific channel"""
        try:
            channel_id = request.args.get('channelId')
            if not channel_id:
                return {"error": "channelId is required"}, 400
            email = get_jwt_identity()
            progress, started = progress_service.get_channel_completion(email, channel_id)
            # The videos a Free user hasn't opened on the quota
            opened = opened_videos(email)
            locked = [] if opened is None else [v for v in progress if f"{channel_id}:{v}" not in opened]
            return {"channelId": channel_id, "progress": progress, "started": started, "locked": locked}, 200
        except UserError as e:
            return _error(e)
        except Exception as e:
            logger.error(f"Error retrieving dictation progress: {str(e)}")
            return {"error": "An error occurred while retrieving dictation progress"}, 500

@user_ns.route('/progress/<string:channel_id>')
class ChannelDictationProgressById(Resource):
    @jwt_required()
    @user_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 404: 'Not Found', 500: 'Server Error'})
    def get(self, channel_id):
        """Get all dictation progress for a specific channel"""
        try:
            progress = progress_service.get_started_channel_progress(get_jwt_identity(), channel_id)
            return {"channelId": channel_id, "progress": progress}, 200
        except UserError as e:
            return _error(e)
        except Exception as e:
            logger.error(f"Error retrieving channel dictation progress: {str(e)}")
            return {"error": "An error occurred while retrieving channel dictation progress"}, 500

@user_ns.route('/all')
class AllUsers(Resource):
    @jwt_required()
    @admin_required()
    @user_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """Get all users' information"""
        try:
            return {"users": settings_service.list_all_users()}, 200
        except Exception as e:
            logger.error(f"Error retrieving all users' information: {str(e)}")
            return {"error": "An error occurred while retrieving users' information"}, 500

@user_ns.route('/all-progress')
class AllDictationProgress(Resource):
    @jwt_required()
    @user_ns.doc(params={'userEmail': 'Target user email (admin only, optional)'},
        responses={200: 'Success', 401: 'Unauthorized', 403: 'Forbidden', 404: 'Not Found', 500: 'Server Error'})
    def get(self):
        """Get all dictation progress for the user with channel and video details"""
        try:
            current_user_email = get_jwt_identity()
            target_user_email = request.args.get('userEmail')

            # Only admins can view other users' progress
            if target_user_email:
                admin_check_result = require_admin_role(current_user_email)
                if admin_check_result:
                    return admin_check_result
                user_email = target_user_email
            else:
                user_email = current_user_email

            all_progress = progress_service.get_all_progress(user_email)
            if target_user_email:
                logger.info(f"Admin {current_user_email} retrieved dictation progress for user: {user_email}")
            else:
                logger.info(f"Retrieved all dictation progress for user: {user_email}")
            return {"progress": all_progress}, 200
        except UserError as e:
            return _error(e)
        except Exception as e:
            logger.error(f"Error retrieving all dictation progress: {str(e)}")
            return {"error": "An error occurred while retrieving all dictation progress"}, 500


@user_ns.route('/duration')
class UserDuration(Resource):
    @jwt_required()
    @user_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 404: 'Not Found', 500: 'Server Error'})
    def get(self):
        """Get user's total duration and daily durations"""
        try:
            return progress_service.get_durations(get_jwt_identity()), 200
        except UserError as e:
            return _error(e)
        except Exception as e:
            logger.error(f"Error retrieving total and daily durations: {str(e)}")
            return {"error": "An error occurred while retrieving durations"}, 500

@user_ns.route('/config')
class UserConfig(Resource):
    @jwt_required()
    @user_ns.expect(user_config_model)
    @user_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 404: 'Not Found', 500: 'Server Error'})
    def post(self):
        """Update user's configuration"""
        try:
            config = settings_service.update_config(get_jwt_identity(), request.json)
            return {"message": "User configuration updated successfully", "config": config}, 200
        except UserError as e:
            return _error(e)
        except json.JSONDecodeError as e:
            logger.error(f"JSON Decode Error: {str(e)}")
            return {"error": "Invalid JSON format in configuration"}, 400
        except Exception as e:
            logger.error(f"Error updating user configuration: {str(e)}")
            return {"error": "An error occurred while updating user configuration"}, 500

    @jwt_required()
    @user_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 404: 'Not Found', 500: 'Server Error'})
    def get(self):
        """Get user's configuration"""
        try:
            return {"config": settings_service.get_config(get_jwt_identity())}, 200
        except UserError as e:
            return _error(e)
        except Exception as e:
            logger.error(f"Error retrieving user configuration: {str(e)}")
            return {"error": "An error occurred while retrieving user configuration"}, 500

@user_ns.route('/missed-words')
class MissedWords(Resource):
    @jwt_required()
    @user_ns.expect(missed_words_model)
    @user_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 404: 'Not Found', 500: 'Server Error'})
    def post(self):
        """Add new missed words to user's missed words list"""
        try:
            words_data = request.json
            if 'words' not in words_data or not isinstance(words_data['words'], list):
                return {"error": "Invalid input format. Expected 'words' array"}, 400
            flat, structured = settings_service.add_missed_words(
                get_jwt_identity(), words_data['words'], context=words_data.get('context'))
            return {
                "message": "Missed words updated successfully",
                "missed_words": flat,
                "structured_missed_words": structured
            }, 200
        except UserError as e:
            return _error(e)
        except Exception as e:
            logger.error(f"Error updating missed words: {str(e)}")
            return {"error": "An error occurred while updating missed words"}, 500

    @jwt_required()
    @user_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 404: 'Not Found', 500: 'Server Error'})
    def get(self):
        """Get user's missed words list"""
        try:
            flat, structured = settings_service.get_missed_words(get_jwt_identity())
            return {"missed_words": flat, "structured_missed_words": structured}, 200
        except UserError as e:
            return _error(e)
        except Exception as e:
            logger.error(f"Error retrieving missed words: {str(e)}")
            return {"error": "An error occurred while retrieving missed words"}, 500

    @jwt_required()
    @user_ns.expect(missed_words_model)
    @user_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 404: 'Not Found', 500: 'Server Error'})
    def delete(self):
        """Delete specified words from user's missed words list"""
        try:
            words_data = request.json
            if 'words' not in words_data or not isinstance(words_data['words'], list):
                return {"error": "Invalid input format. Expected 'words' array"}, 400
            flat, structured = settings_service.delete_missed_words(get_jwt_identity(), words_data['words'])
            return {
                "message": "Words deleted successfully",
                "missed_words": flat,
                "structured_missed_words": structured
            }, 200
        except UserError as e:
            return _error(e)
        except Exception as e:
            logger.error(f"Error deleting words: {str(e)}")
            return {"error": "An error occurred while deleting words"}, 500

@user_ns.route('/update-duration')
class UpdateUserDuration(Resource):
    @jwt_required()
    @admin_required()
    @user_ns.expect(user_ns.model('UpdateDuration', {
        'emails': fields.List(fields.String, required=True, description='List of user emails to update'),
        'duration': fields.Integer(required=True, description='Membership duration in days')
    }))
    def post(self):
        """Update user membership duration (Admin only)"""
        try:
            data = request.json
            emails = data.get('emails', [])
            days_duration = data.get('duration')

            logger.info(f"Admin updating duration for users: {emails} to {days_duration} days")

            if not emails:
                return {"error": "No emails provided"}, 400
            if days_duration is None:
                return {"error": "Duration is required"}, 400

            plan_name = get_plan_name_by_duration(days_duration)
            results = []
            for email in emails:
                try:
                    plan_data = update_user_plan(email, plan_name, days_duration, False)
                    audit.record('admin.add_days', 'admin', actor=get_jwt_identity(), email=email, plan=plan_name,
                                 days=days_duration)
                    results.append({"email": email, "success": True, "plan": plan_data})
                except Exception as e:
                    logger.error(f"Error updating plan for user {email}: {str(e)}")
                    results.append({"email": email, "success": False, "error": "Failed to update plan"})

            return {
                "message": f"Updated {sum(1 for r in results if r['success'])} of {len(results)} users",
                "results": results
            }, 200
        except Exception as e:
            logger.error(f"Error updating user durations: {str(e)}")
            return {"error": "An error occurred while updating user durations"}, 500

@user_ns.route('/init-quota')
class InitQuota(Resource):
    @jwt_required()
    def post(self):
        """Initialize user's dictation quota"""
        try:
            return init_quota(get_jwt_identity()), 200
        except Exception as e:
            logger.error(f"Error initializing user's dictation quota: {str(e)}")
            return {"error": "An error occurred while initializing user's dictation quota"}, 500

@user_ns.route('/dictation_quota')
class DictationQuota(Resource):
    @jwt_required()
    @user_ns.doc(params={'channelId': 'Channel ID', 'videoId': 'Video ID'},
        responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """Check user's dictation quota"""
        try:
            channel_id = request.args.get('channelId')
            video_id = request.args.get('videoId')
            if not channel_id or not video_id:
                return {"error": "Missing channelId or videoId"}, 400
            return check_dictation_quota(get_jwt_identity(), channel_id, video_id), 200
        except Exception as e:
            logger.error(f"Error checking dictation quota: {str(e)}")
            return {"error": "An error occurred"}, 500

@user_ns.route('/register_dictation')
class RegisterDictation(Resource):
    @jwt_required()
    @user_ns.expect(user_ns.model('RegisterDictation', {
        'channelId': fields.String(required=True, description='Channel ID'),
        'videoId': fields.String(required=True, description='Video ID')
    }))
    @user_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 403: 'Quota Exceeded', 500: 'Server Error'})
    def post(self):
        """Register a video to user's dictation quota and initialize empty progress"""
        try:
            user_email = get_jwt_identity()
            data = request.json
            channel_id = data.get('channelId')
            video_id = data.get('videoId')

            if not channel_id or not video_id:
                return {"error": "Missing channelId or videoId"}, 400
            if not repository.video_exists(channel_id, video_id):
                return {"error": "Video not found"}, 404

            if not register_dictation_video(user_email, channel_id, video_id):
                return {"error": "Failed to register video, quota exceeded"}, 403

            progress_service.init_video_progress(user_email, channel_id, video_id)
            return {"status": "success", "message": "Video registered and progress initialized"}, 200
        except UserError as e:
            return _error(e)
        except Exception as e:
            logger.error(f"Error registering dictation video: {str(e)}")
            return {"error": "An error occurred"}, 500


@user_ns.route('/usage-stats')
class UserUsageStats(Resource):
    @jwt_required()
    @admin_required()
    @user_ns.doc(params={'days': 'Number of days to get statistics for (1, 7, 30, 60 or any positive integer)'},
        responses={200: 'Success', 401: 'Unauthorized', 403: 'Forbidden', 500: 'Server Error'})
    def get(self):
        """Get user usage statistics for the specified number of days (Admin only)"""
        try:
            days = request.args.get('days', 1, type=int)
            result = progress_service.get_usage_stats(days)
            logger.info(f"Admin retrieved usage statistics for {days} days")
            return result, 200
        except Exception as e:
            logger.error(f"Error retrieving usage statistics: {str(e)}")
            return {"error": "An error occurred while retrieving usage statistics"}, 500
