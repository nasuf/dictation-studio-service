"""HTTP layer for /payment/waffo. The order logic lives in payments/waffo_service.py."""
import logging

from flask import make_response, request
from flask_jwt_extended import get_jwt_identity, jwt_required
from flask_restx import Namespace, Resource, fields

from payments import subscriptions, waffo_service
from payments.errors import PaymentError

logger = logging.getLogger(__name__)

payment_waffo_ns = Namespace('payment/waffo', description='Waffo payment operations (USD)')

waffo_order_model = payment_waffo_ns.model('WaffoOrder', {
    'plan': fields.String(required=True, description='Plan name, AI for the AI pack', enum=['Premium', 'AI']),
    'duration': fields.Integer(required=True, description='Duration in days', enum=[30, 365, 36500]),
    'language': fields.String(description='Interface language, for the checkout page'),
})


@payment_waffo_ns.route('/products')
class WaffoProducts(Resource):
    @jwt_required()
    @payment_waffo_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """What this user can buy in USD, before tax, and their subscriptions. enabled is false when Waffo is off for them"""
        try:
            return waffo_service.products_for(get_jwt_identity()), 200
        except Exception as e:
            logger.error(f"Error listing Waffo products: {type(e).__name__}")
            return {"error": "An error occurred while listing plans"}, 500


@payment_waffo_ns.route('/create-order')
class CreateWaffoOrder(Resource):
    @jwt_required()
    @payment_waffo_ns.expect(waffo_order_model)
    @payment_waffo_ns.doc(responses={200: 'Success - Returns order ID and payment URL', 400: 'Invalid Input',
                                     401: 'Unauthorized', 409: 'Already subscribed', 503: 'Unavailable'})
    def post(self):
        """Create an order and its checkout page"""
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return {"error": "Plan and duration are required"}, 400
        try:
            order = waffo_service.create_order(get_jwt_identity(), data.get('plan'), data.get('duration'),
                                               data.get('language'))
            return {"orderId": order['order_id'], "paymentUrl": order['payment_url'], "amount": order['amount'],
                    "currency": order['currency']}, 200
        except PaymentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error creating a Waffo order: {type(e).__name__}")
            return {"error": "An error occurred while creating payment order"}, 500


@payment_waffo_ns.route('/order-status/<string:order_id>')
class WaffoOrderStatus(Resource):
    @jwt_required()
    @payment_waffo_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 404: 'Order not found'})
    def get(self, order_id):
        """The user's order, granted if Waffo reports it paid"""
        try:
            return waffo_service.get_order_status(get_jwt_identity(), order_id), 200
        except PaymentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error getting a Waffo order: {type(e).__name__}")
            return {"error": "An error occurred while getting order status"}, 500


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
