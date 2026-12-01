"""HTTP layer for /user/channel-recommendations. The logic lives in community_service.py."""
from flask import request
from flask_restx import Resource, fields
from flask_jwt_extended import get_jwt_identity, jwt_required
import logging
from core.auth_helpers import admin_required
from users import community_service
from users.errors import UserError
from users.namespace import user_ns

# Configure logging
logger = logging.getLogger(__name__)

# Add channel recommendation model
channel_recommendation_model = user_ns.model('ChannelRecommendation', {
    'link': fields.String(required=True, description='YouTube channel link'),
    'language': fields.String(required=True, description='Channel language')
})

# Add response model for channel recommendations
channel_recommendation_response_model = user_ns.model('ChannelRecommendationResponse', {
    'id': fields.String(description='Recommendation ID'),
    'name': fields.String(description='Channel name'),
    'link': fields.String(description='Channel link'),
    'imageUrl': fields.String(description='Channel image URL'),
    'submittedAt': fields.String(description='Submission timestamp'),
    'status': fields.String(description='Recommendation status (pending, approved, rejected)'),
    'language': fields.String(description='Channel language')
})

@user_ns.route('/channel-recommendations')
class ChannelRecommendations(Resource):
    @jwt_required()
    @user_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 404: 'Not Found', 500: 'Server Error'})
    def get(self):
        """Get user's channel recommendations"""
        try:
            return community_service.get_recommendations(get_jwt_identity()), 200
        except UserError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error retrieving channel recommendations: {str(e)}")
            return {"error": "An error occurred while retrieving channel recommendations"}, 500

    @jwt_required()
    @user_ns.expect(channel_recommendation_model)
    @user_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 404: 'Not Found', 500: 'Server Error'})
    def post(self):
        """Submit a new channel recommendation"""
        try:
            recommendation = community_service.submit_recommendation(get_jwt_identity(), request.json)
            return {"message": "Channel recommendation submitted successfully", "recommendation": recommendation}, 200
        except UserError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error submitting channel recommendation: {str(e)}")
            return {"error": "An error occurred while submitting channel recommendation"}, 500


@user_ns.route('/channel-recommendations/admin')
class AdminChannelRecommendations(Resource):
    @jwt_required()
    @admin_required()
    @user_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 403: 'Forbidden', 500: 'Server Error'})
    def get(self):
        """Get all channel recommendations from all users (Admin only)"""
        try:
            return community_service.list_all_recommendations(), 200
        except Exception as e:
            logger.error(f"Error retrieving all channel recommendations: {str(e)}")
            return {"error": "An error occurred while retrieving all channel recommendations"}, 500


@user_ns.route('/channel-recommendations/<string:recommendation_id>')
class ManageChannelRecommendation(Resource):
    @jwt_required()
    @admin_required(include_user_data=True)
    @user_ns.expect(user_ns.model('UpdateRecommendation', {
        'status': fields.String(required=True, description='Recommendation status (pending, approved, rejected)'),
        'name': fields.String(required=False, description='Channel name'),
        'imageUrl': fields.String(required=False, description='Channel image URL'),
        'channelId': fields.String(required=False, description='Channel ID'),
        'visibility': fields.String(required=False, description='Channel visibility'),
        'link': fields.String(required=False, description='Channel link'),
        'language': fields.String(required=False, description='Channel language'),
        'reason': fields.String(required=False, description='Rejected reason')
    }))
    @user_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 403: 'Forbidden', 404: 'Not Found', 500: 'Server Error'})
    def put(self, recommendation_id, admin_data):
        """Update a channel recommendation (Admin only)"""
        try:
            message, recommendation = community_service.review_recommendation(
                recommendation_id, request.json, admin_data.get('email', 'Unknown Admin'))
            return {"message": message, "recommendation": recommendation}, 200
        except UserError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error updating channel recommendation: {str(e)}")
            return {"error": "An error occurred while updating channel recommendation"}, 500
