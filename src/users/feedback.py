from flask import request
from flask_restx import Resource, fields
from flask_jwt_extended import get_jwt_identity, jwt_required
import json
import logging
from config import ATTACHMENT_PREFIX, USER_PREFIX
import time
from core.auth_helpers import admin_required, require_admin_role
import base64
import uuid
from core.redis_manager import RedisManager
from users.namespace import user_ns

redis_manager = RedisManager()
redis_resource_client = redis_manager.get_resource_client()
redis_user_client = redis_manager.get_user_client()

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
            
            # Get form data
            message = request.form.get('message')
            
            if not message:
                return {"error": "Feedback message is required"}, 400
                
            user_key = f"{USER_PREFIX}{user_email}"
            user_data = redis_user_client.hgetall(user_key)

            if not user_data:
                return {"error": "User not found"}, 404
            
            # Get user name
            user_name = None
            if 'username' in user_data:
                user_name = user_data['username']

            # Get existing feedback messages or initialize empty array
            feedback_json = user_data.get('feedback_messages', '[]')
            try:
                feedback_messages = json.loads(feedback_json)
            except json.JSONDecodeError:
                feedback_messages = []
            
            # Process uploaded files, store in db1 as attachment:<id>
            image_ids = []
            if 'images' in request.files:
                files = request.files.getlist('images')
                for file in files:
                    if file and file.filename:
                        file_content = file.read()
                        base64_content = base64.b64encode(file_content).decode('utf-8')  # 确保解码为字符串
                        mime_type = file.content_type or 'application/octet-stream'
                        data_url = f"data:{mime_type};base64,{base64_content}"
                        # Generate a unique id for the image
                        img_id = str(uuid.uuid4())
                        # Store using dedicated attachment client (no need to switch databases)
                        redis_resource_client.set(f'{ATTACHMENT_PREFIX}{img_id}', data_url)
                        image_ids.append(img_id)
            
            # Use epoch UTC milliseconds for timestamp
            timestamp = int(time.time() * 1000)
            
            # Create a new feedback message, store only image ids
            new_feedback = {
                'id': f"FB_{timestamp}",
                'sender': user_name,
                'senderType': "user",
                'message': message,
                'email': user_email,
                'timestamp': timestamp,
                'images': image_ids
            }
            
            # Add to feedback messages
            feedback_messages.append(new_feedback)
            
            # Save updated feedback messages
            redis_user_client.hset(user_key, 'feedback_messages', json.dumps(feedback_messages))
            
            logger.info(f"Feedback message submitted by user: {user_email}")
            return {"message": "Feedback message submitted successfully", "feedback": new_feedback}, 200
            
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
            user_key = f"{USER_PREFIX}{user_email}"
            user_data = redis_user_client.hgetall(user_key)

            if not user_data:
                return {"error": "User not found"}, 404

            # Get existing feedback messages or initialize empty array
            feedback_json = user_data.get('feedback_messages', '[]')
            try:
                # Handle both string and bytes types
                feedback_messages = json.loads(feedback_json)
            except json.JSONDecodeError:
                feedback_messages = []
            
            # For each feedback, if images is a list of ids, fetch from db1
            for fb in feedback_messages:
                if 'images' in fb and isinstance(fb['images'], list):
                    image_urls = []
                    for img_id in fb['images']:
                        try:
                            data_url = redis_resource_client.get(f'{ATTACHMENT_PREFIX}{img_id}')
                            if data_url:
                                image_urls.append(data_url)
                        except Exception as e:
                            logger.error(f"Error fetching image {img_id}: {str(e)}")
                    fb['images'] = image_urls
            
            logger.info(f"Retrieved feedback messages for user: {user_email}")
            return feedback_messages, 200
            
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
            
            # Get all user keys
            user_keys = redis_user_client.scan_iter(f"{USER_PREFIX}*")
            feedback_user_list = []
            
            for user_key in user_keys:
                try:
                    user_email = user_key.replace(USER_PREFIX, '')
                    user_data = redis_user_client.hgetall(user_key)
                    
                    if 'feedback_messages' in user_data:
                        feedback_json = user_data['feedback_messages']
                        feedback_messages = json.loads(feedback_json)
                        feedback_messages.sort(key=lambda x: x.get('timestamp', 0), reverse=True)
                        # then get the latest timestamp
                        latest_timestamp = feedback_messages[0].get('timestamp', 0)
                        feedback_user_list.append({
                            'email': user_email,
                            'timestamp': latest_timestamp
                        })
                except Exception as e:
                    logger.error(f"Error processing feedback for user {user_key}: {str(e)}")
                    continue
            
            logger.info("Admin retrieved all feedback messages")
            return feedback_user_list, 200
            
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
            admin_name = admin_data.get('username', 'Admin')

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

            user_key = f"{USER_PREFIX}{user_email}"
            user_data = redis_user_client.hgetall(user_key)
            if not user_data:
                return {"error": "User not found"}, 404

            # Get existing feedback messages or initialize empty array
            feedback_json = user_data.get('feedback_messages', '[]')
            try:
                feedback_messages = json.loads(feedback_json)
            except json.JSONDecodeError:
                feedback_messages = []

            # Process uploaded images if present
            image_ids = []
            if 'images' in request.files:
                files = request.files.getlist('images')
                for file in files:
                    if file and file.filename:
                        file_content = file.read()
                        base64_content = base64.b64encode(file_content).decode('utf-8')  # 确保解码为字符串
                        mime_type = file.content_type or 'application/octet-stream'
                        data_url = f"data:{mime_type};base64,{base64_content}"
                        img_id = str(uuid.uuid4())
                        redis_resource_client.set(f'{ATTACHMENT_PREFIX}{img_id}', data_url)
                        image_ids.append(img_id)

            # Use epoch UTC milliseconds for timestamp
            timestamp = int(time.time() * 1000)

            # Create a new feedback message, sender is admin
            new_feedback = {
                'id': f"FB_{timestamp}",
                'sender': admin_name,
                'senderType': "admin",
                'message': message,
                'email': user_email,
                'timestamp': timestamp,
                'images': image_ids
            }

            # Add to feedback messages
            feedback_messages.append(new_feedback)

            # Save updated feedback messages
            redis_user_client.hset(user_key, 'feedback_messages', json.dumps(feedback_messages))

            logger.info(f"Admin {admin_data.get('email', 'Unknown')} sent feedback message to user: {user_email}")
            return {"message": "Feedback message sent successfully", "feedback": new_feedback}, 200

        except Exception as e:
            logger.error(f"Error sending admin feedback message: {str(e)}")
            return {"error": "An error occurred while sending feedback message"}, 500
