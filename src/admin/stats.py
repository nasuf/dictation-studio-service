"""HTTP layer for admin statistics on the service namespace. The logic lives in stats_service.py."""
import logging
from datetime import datetime, timezone

from flask_restx import Resource
from flask_jwt_extended import jwt_required

from admin import stats_service
from content.namespace import ns
from core.auth_helpers import admin_required

logger = logging.getLogger(__name__)


def _now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


@ns.route('/admin/stats')
class AdminStats(Resource):
    @jwt_required()
    @admin_required()
    @ns.doc(responses={200: 'Success', 401: 'Unauthorized Access', 500: 'Server Error'})
    def get(self):
        """Get admin statistics: total channels and total videos across all channels"""
        try:
            channel_count, video_count = stats_service.totals()
            return {"total_channels": channel_count, "total_videos": video_count, "timestamp": _now_ms()}, 200
        except Exception as e:
            logger.error(f"Error retrieving admin statistics: {str(e)}")
            return {"error": "Error retrieving admin statistics"}, 500

@ns.route('/admin/analytics/videos')
class AdminAnalytics(Resource):
    @jwt_required()
    @admin_required()
    @ns.doc(responses={200: 'Success', 401: 'Unauthorized Access', 500: 'Server Error'})
    def get(self):
        """Get detailed analytics: video counts by visibility, refined status, and per channel breakdown"""
        try:
            summary, channels = stats_service.video_analytics()
            return {"summary": summary, "channels": channels, "timestamp": _now_ms()}, 200
        except Exception as e:
            logger.error(f"Error retrieving analytics data: {str(e)}")
            return {"error": "Error retrieving analytics data"}, 500


@ns.route('/admin/analytics/listening')
class ListeningAnalytics(Resource):
    @jwt_required()
    @admin_required()
    @ns.doc(responses={200: 'Success', 401: 'Unauthorized Access', 500: 'Server Error'})
    def get(self):
        """Get totals on dictation practice: the second listen, drills and listening reports. No personal data"""
        try:
            return {**stats_service.listening_analytics(), "timestamp": _now_ms()}, 200
        except Exception as e:
            logger.error(f"Error retrieving listening analytics: {type(e).__name__}")
            return {"error": "Error retrieving analytics data"}, 500
