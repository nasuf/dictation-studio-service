"""HTTP layer for /payment/waffo: cancelling a subscription, and Waffo's messages. Orders are in routes.py."""
import logging

from flask import make_response, request
from flask_jwt_extended import get_jwt_identity, jwt_required
from flask_restx import Namespace, Resource

from payments import subscriptions, waffo_service
from payments.errors import PaymentError

logger = logging.getLogger(__name__)

payment_waffo_ns = Namespace('payment/waffo', description='Waffo payment operations (USD)')

@payment_waffo_ns.route('/subscriptions/<string:subscription_id>/cancel')
class CancelWaffoSubscription(Resource):
    @jwt_required()
    @payment_waffo_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 404: 'Subscription not found', 503: 'Unavailable'})
    def post(self, subscription_id):
        """Stop renewing. What is paid for stays. Returns the user's subscriptions"""
        try:
            return {'subscriptions': subscriptions.cancel(get_jwt_identity(), subscription_id)}, 200
        except PaymentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error cancelling a Waffo subscription: {type(e).__name__}")
            return {"error": "An error occurred while cancelling the subscription"}, 500


@payment_waffo_ns.route('/webhook')
class WaffoWebhook(Resource):
    @payment_waffo_ns.doc(responses={200: 'Success', 401: 'Invalid signature', 503: 'Try again'})
    def post(self):
        """Waffo's events, signed with the store environment's key"""
        try:
            # The signature covers the exact bytes
            body, status = waffo_service.handle_webhook(request.get_data(), request.headers.get('X-Waffo-Signature'))
        except Exception as e:
            logger.error(f"Error processing a Waffo webhook: {type(e).__name__}")
            body, status = 'error', 500
        return make_response(body, status)
