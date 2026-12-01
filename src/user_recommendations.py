from flask import request
from flask_restx import Resource, fields
from flask_jwt_extended import get_jwt_identity, jwt_required
import json
import logging
from config import CHANNEL_PREFIX, USER_PREFIX
from datetime import datetime, timezone
import time
from auth_helpers import admin_required
from redis_manager import RedisManager
from user_namespace import user_ns

redis_manager = RedisManager()
redis_resource_client = redis_manager.get_resource_client()
redis_user_client = redis_manager.get_user_client()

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
            user_email = get_jwt_identity()
            user_key = f"{USER_PREFIX}{user_email}"
            user_data = redis_user_client.hgetall(user_key)

            if not user_data:
                return {"error": "User not found"}, 404

            # Get existing channel recommendations or initialize empty array
            recommendations_json = user_data.get('channel_recommendations', '[]')
            try:
                recommendations = json.loads(recommendations_json)
            except json.JSONDecodeError:
                recommendations = []
            
            logger.info(f"Retrieved channel recommendations for user: {user_email}")
            return recommendations, 200
            
        except Exception as e:
            logger.error(f"Error retrieving channel recommendations: {str(e)}")
            return {"error": f"An error occurred while retrieving channel recommendations: {str(e)}"}, 500
    
    @jwt_required()
    @user_ns.expect(channel_recommendation_model)
    @user_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 404: 'Not Found', 500: 'Server Error'})
    def post(self):
        """Submit a new channel recommendation"""
        try:
            user_email = get_jwt_identity()
            recommendation_data = request.json

            if 'link' not in recommendation_data:
                return {"error": "Channel link is required"}, 400
                
            if 'language' not in recommendation_data:
                return {"error": "Channel language is required"}, 400

            user_key = f"{USER_PREFIX}{user_email}"
            user_data = redis_user_client.hgetall(user_key)

            if not user_data:
                return {"error": "User not found"}, 404

            # Get existing channel recommendations or initialize empty array
            recommendations_json = user_data.get('channel_recommendations', '[]')
            try:
                recommendations = json.loads(recommendations_json)
            except json.JSONDecodeError:
                recommendations = []
            
            # Create a new recommendation
            new_recommendation = {
                'id': f"REC_{str(int(time.time()*1000))}",
                'name': recommendation_data['name'],
                'link': recommendation_data['link'],
                'submittedAt': int(datetime.now(timezone.utc).timestamp() * 1000),
                'status': 'pending',
                'language': recommendation_data['language']
            }
            
            # Add to recommendations
            recommendations.append(new_recommendation)
            
            # Save updated recommendations
            redis_user_client.hset(user_key, 'channel_recommendations', json.dumps(recommendations))
            
            logger.info(f"Channel recommendation submitted by user: {user_email}")
            return {"message": "Channel recommendation submitted successfully", "recommendation": new_recommendation}, 200
            
        except Exception as e:
            logger.error(f"Error submitting channel recommendation: {str(e)}")
            return {"error": f"An error occurred while submitting channel recommendation: {str(e)}"}, 500


@user_ns.route('/channel-recommendations/admin')
class AdminChannelRecommendations(Resource):
    @jwt_required()
    @admin_required()
    @user_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 403: 'Forbidden', 500: 'Server Error'})
    def get(self):
        """Get all channel recommendations from all users (Admin only)"""
        try:
            
            # Get all user keys
            user_keys = redis_user_client.keys(f"{USER_PREFIX}*")
            all_recommendations = []
            
            for user_key in user_keys:
                try:
                    user_email = user_key.replace(USER_PREFIX, '')
                    user_data = redis_user_client.hgetall(user_key)
                    
                    if 'channel_recommendations' in user_data:
                        recommendations_json = user_data['channel_recommendations']
                        recommendations = json.loads(recommendations_json)
                        
                        # Add user email to each recommendation
                        for recommendation in recommendations:
                            recommendation['userEmail'] = user_email
                        
                        all_recommendations.extend(recommendations)
                except Exception as e:
                    logger.error(f"Error processing recommendations for user {user_key}: {str(e)}")
                    continue
            
            # Sort by submission date (newest first)
            all_recommendations.sort(key=lambda x: x.get('submittedAt', ''), reverse=True)
            
            logger.info("Admin retrieved all channel recommendations")
            return all_recommendations, 200
            
        except Exception as e:
            logger.error(f"Error retrieving all channel recommendations: {str(e)}")
            return {"error": f"An error occurred while retrieving all channel recommendations: {str(e)}"}, 500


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
            # Get admin email from admin_data
            admin_email = admin_data.get('email', 'Unknown Admin')
            
            # Get update data
            update_data = request.json
            
            # Find the recommendation in all users
            user_keys = redis_user_client.keys(f"{USER_PREFIX}*")
            target_user_key = None
            updated_recommendation = None
            
            for user_key in user_keys:
                user_data = redis_user_client.hgetall(user_key)
                
                if 'channel_recommendations' in user_data:
                    recommendations_json = user_data['channel_recommendations']
                    recommendations = json.loads(recommendations_json)
                    
                    for i, recommendation in enumerate(recommendations):
                        if recommendation.get('id') == recommendation_id:
                            # Found the recommendation to update
                            target_user_key = user_key
                            
                            # Update the recommendation with new data
                            if 'status' in update_data:
                                recommendations[i]['status'] = update_data['status']
                            
                            updated_recommendation = recommendations[i]

                            # Save channel info into redis if the recommendation is approved
                            if update_data['status'] == 'approved':
                                channel_key = f"{CHANNEL_PREFIX}{update_data['channelId']}"
                                if redis_resource_client.exists(channel_key):
                                    logger.error(f"Channel {update_data['channelId']} already exists in redis")
                                    recommendations[i]['status'] = 'rejected'
                                    recommendations[i]['reason'] = 'Channel already exists'
                                    redis_user_client.hset(target_user_key, 'channel_recommendations', json.dumps(recommendations))
                                    return {"message": "Recommendation rejected successfully", "recommendation": recommendations[i]}, 200
                                else:
                                    recommendations[i]['status'] = 'approved'
                                    redis_user_client.hset(target_user_key, 'channel_recommendations', json.dumps(recommendations))

                                    channel_info = {
                                        'id': update_data['channelId'],
                                        'name': update_data['name'],
                                        'image_url': update_data['imageUrl'],
                                        'visibility': update_data['visibility'],
                                        'link': update_data['link'],
                                        'language': update_data['language']
                                    }
                                    redis_resource_client.hset(channel_key, mapping=channel_info)
                                    logger.info(f"Admin {admin_email} saved channel info for channel {update_data['channelId']} according to recommendation {recommendation_id} by user {target_user_key}")
                            else:
                                recommendations[i]['status'] = 'rejected'
                                if 'reason' in update_data: 
                                    recommendations[i]['reason'] = update_data['reason']
                                else:
                                    recommendations[i]['reason'] = 'No reason provided'
                                redis_user_client.hset(target_user_key, 'channel_recommendations', json.dumps(recommendations))
                                return {"message": "Recommendation rejected successfully", "recommendation": recommendations[i]}, 200
                            break
                
                if target_user_key:
                    break
            
            if not target_user_key:
                return {"error": "Recommendation not found"}, 404
            
            return {"message": "Recommendation approved successfully", "recommendation": updated_recommendation}, 200
            
        except Exception as e:
            logger.error(f"Error updating channel recommendation: {str(e)}")
            return {"error": f"An error occurred while updating channel recommendation: {str(e)}"}, 500
