"""HTTP layer for visit counts on the service namespace. The logic lives in service.py."""
import logging

from flask import request
from flask_jwt_extended import jwt_required
from flask_restx import Resource

from content.namespace import ns
from core.auth_helpers import admin_required
from visits import service

logger = logging.getLogger(__name__)


@ns.route('/visit')
class Visit(Resource):
    @ns.doc(responses={204: 'Counted'})
    def post(self):
        """Count a visit: {source, known}. Keeps no address, browser or identifier"""
        data = request.get_json(silent=True)
        try:
            service.record(data if isinstance(data, dict) else {})
        except Exception as e:
            # Nothing the visitor should notice
            logger.error(f"Visit not counted: {type(e).__name__}")
        return '', 204


@ns.route('/admin/analytics/funnel')
class Funnel(Resource):
    @jwt_required()
    @admin_required()
    @ns.doc(responses={200: 'Success', 401: 'Unauthorized Access', 500: 'Server Error'})
    def get(self):
        """Get visits and how far new accounts get, by week and by source. Totals only"""
        try:
            return service.funnel(), 200
        except Exception as e:
            logger.error(f"Error retrieving the funnel: {type(e).__name__}")
            return {"error": "Error retrieving analytics data"}, 500
