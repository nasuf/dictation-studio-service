"""HTTP layer for /user/feedback. The logic lives in community_service.py."""
from flask import request
from flask_restx import Resource, fields
from flask_jwt_extended import get_jwt_identity, jwt_required
import logging
from core.auth_helpers import admin_required, require_admin_role
from users import community_service
from users.errors import UserError
from users.namespace import user_ns

# Configure logging
logger = logging.getLogger(__name__)

# Add feedback message model
feedback_message_model = user_ns.model('FeedbackMessage', {
    'message': fields.String(required=True, description='Feedback message content'),
    'type': fields.String(required=True, description='Feedback type (bug, feature, other)'),
    'email': fields.String(required=False, description='Contact email for follow-up')
})

@user_ns.route('/feedback')
class UserFeedback(Resource):
    @jwt_required()
    @user_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 404: 'Not Found', 500: 'Server Error'})
    def post(self):
        """Submit user feedback message"""
        try:
            user_email = get_jwt_identity()
            message = request.form.get('message')
            if not message:
                return {"error": "Feedback message is required"}, 400

            feedback = community_service.add_feedback(
                user_email, message, request.files.getlist('images'), sender=None, sender_type='user')
            logger.info(f"Feedback message submitted by user: {user_email}")
            return {"message": "Feedback message submitted successfully", "feedback": feedback}, 200
        except UserError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error submitting feedback message: {str(e)}")
            return {"error": "An error occurred while submitting feedback message"}, 500

    @jwt_required()
    @user_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 404: 'Not Found', 500: 'Server Error'})
    def get(self):
        """Get user's feedback messages"""
        try:
            current_user_email = get_jwt_identity()
            user_email = request.args.get('userEmail') or current_user_email
            # Only admins may read another user's messages
            if user_email != current_user_email:
                admin_check_result = require_admin_role(current_user_email)
                if admin_check_result:
                    return admin_check_result
            return community_service.get_feedback(user_email), 200
        except UserError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error retrieving feedback messages: {str(e)}")
            return {"error": "An error occurred while retrieving feedback messages"}, 500

@user_ns.route('/feedback/admin/list')
class AdminFeedback(Resource):
    @jwt_required()
    @admin_required()
    @user_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 403: 'Forbidden', 500: 'Server Error'})
    def get(self):
        """Get all feedback messages from all users (Admin only)"""
        try:
            return community_service.list_feedback_users(), 200
        except Exception as e:
            logger.error(f"Error retrieving all feedback messages: {str(e)}")
            return {"error": "An error occurred while retrieving all feedback messages"}, 500

@user_ns.route('/feedback/admin')
class AdminSendFeedback(Resource):
    @jwt_required()
    @admin_required(include_user_data=True)
    @user_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 403: 'Forbidden', 404: 'Not Found', 500: 'Server Error'})
    def post(self, admin_data):
        """Admin sends a feedback message to a user (as a new message in feedback_messages)"""
        try:
            # Accept both JSON and multipart/form-data
            if request.content_type and request.content_type.startswith('multipart/form-data'):
                message = request.form.get('response')
                user_email = request.form.get('email')
            else:
                data = request.json or {}
                message = data.get('response')
                user_email = data.get('email')
            if not message or not message.strip():
                return {"error": "Feedback message is required"}, 400

            feedback = community_service.add_feedback(
                user_email, message, request.files.getlist('images'),
                sender=admin_data.get('username', 'Admin'), sender_type='admin')
            logger.info(f"Admin {admin_data.get('email', 'Unknown')} sent feedback message to user: {user_email}")
            return {"message": "Feedback message sent successfully", "feedback": feedback}, 200
        except UserError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error sending admin feedback message: {str(e)}")
            return {"error": "An error occurred while sending feedback message"}, 500
