"""HTTP layer for /user/video-error-reports. The logic lives in community_service.py."""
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

# Add video error report model
video_error_report_model = user_ns.model('VideoErrorReport', {
    'channelId': fields.String(required=True, description='Channel ID'),
    'videoId': fields.String(required=True, description='Video ID'),
    'videoTitle': fields.String(required=True, description='Video title'),
    'errorType': fields.String(required=True, description='Type of error (transcript_error, timing_error, missing_content, other)'),
    'description': fields.String(required=True, description='Detailed description of the error')
})

@user_ns.route('/video-error-reports')
class VideoErrorReport(Resource):
    @jwt_required()
    @user_ns.expect(video_error_report_model)
    @user_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 404: 'Not Found', 500: 'Server Error'})
    def post(self):
        """Submit a video error report"""
        try:
            report_id = community_service.submit_error_report(get_jwt_identity(), request.json)
            return {"message": "Video error report submitted successfully", "reportId": report_id}, 200
        except UserError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error submitting video error report: {str(e)}")
            return {"error": "An error occurred while submitting video error report"}, 500

    @jwt_required()
    @user_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """Get user's video error reports"""
        try:
            reports = community_service.get_error_reports(
                get_jwt_identity(), request.args.get('channelId'), request.args.get('videoId'))
            return reports, 200
        except UserError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error retrieving video error reports: {str(e)}")
            return {"error": "An error occurred while retrieving video error reports"}, 500

@user_ns.route('/video-error-reports/admin')
class AdminVideoErrorReports(Resource):
    @jwt_required()
    @admin_required()
    @user_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 403: 'Forbidden', 500: 'Server Error'})
    def get(self):
        """Get all video error reports (Admin only)"""
        try:
            return community_service.list_all_error_reports(), 200
        except Exception as e:
            logger.error(f"Error retrieving all video error reports: {str(e)}")
            return {"error": "An error occurred while retrieving all video error reports"}, 500


@user_ns.route('/video-error-reports/<string:report_id>')
class VideoErrorReportUpdate(Resource):
    @jwt_required()
    @admin_required()
    @user_ns.expect(user_ns.model('VideoErrorReportUpdate', {
        'status': fields.String(required=True, description='New status (pending, resolved, rejected)'),
        'adminResponse': fields.String(required=False, description='Admin response message')
    }))
    @user_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 403: 'Forbidden', 404: 'Not Found', 500: 'Server Error'})
    def put(self, report_id):
        """Update video error report status (Admin only)"""
        try:
            data = request.json
            new_status = data.get('status')
            community_service.update_error_report(report_id, new_status, data.get('adminResponse'))
            return {"message": f"Video error report updated successfully to {new_status}"}, 200
        except UserError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error updating video error report: {str(e)}")
            return {"error": "An error occurred while updating video error report"}, 500
