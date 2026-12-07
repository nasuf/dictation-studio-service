"""HTTP layer for /payment/zpay. The order logic lives in payments/zpay_service.py."""
import logging

from flask import make_response, request
from flask_jwt_extended import get_jwt_identity, jwt_required
from flask_restx import Namespace, Resource, fields

from payments import entitlements, repository, zpay_service
from payments.errors import PaymentError

# Configure logging
logger = logging.getLogger(__name__)

# Create namespace
payment_zpay_ns = Namespace('payment/zpay', description='ZPAY payment operations')

# Define models
zpay_order_model = payment_zpay_ns.model('ZPayOrder', {
    'plan': fields.String(required=True, description='Plan name, AI for the AI pack (see /products)',
                          enum=['Basic', 'Premium', 'AI']),
    'duration': fields.Integer(required=True, description='Duration in days', enum=[30, 90, 365, 36500]),
    'payType': fields.String(required=True, description='Payment type', enum=['alipay', 'wxpay'])
})

@payment_zpay_ns.route('/products')
class ZPayProducts(Resource):
    @jwt_required()
    @payment_zpay_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """Plans this user can buy, with prices (lifetime members: the AI pack; others: memberships)"""
        try:
            email = get_jwt_identity()
            return {"products": zpay_service.products_for(email), "currency": "CNY",
                    "lifetime": entitlements.is_lifetime(repository.get_plan(email))}, 200
        except Exception as e:
            logger.error(f"Error listing ZPAY products: {str(e)}")
            return {"error": "An error occurred while listing plans"}, 500

@payment_zpay_ns.route('/create-order')
class CreateZPayOrder(Resource):
    @jwt_required()
    @payment_zpay_ns.expect(zpay_order_model)
    @payment_zpay_ns.doc(
        responses={
            200: 'Success - Returns order ID and payment URL',
            400: 'Invalid Input',
            401: 'Unauthorized',
            500: 'Server Error'
        },
        description='Create a ZPAY payment order'
    )
    def post(self):
        """Create ZPAY payment order"""
        try:
            data = request.json
            order = zpay_service.create_order(
                get_jwt_identity(), data.get('plan'), data.get('duration'), data.get('payType'))
            return {
                "orderId": order['order_id'],
                "paymentUrl": order['payment_url'],
                "amount": order['amount'],
                "currency": "CNY"
            }, 200
        except PaymentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error creating ZPAY order: {str(e)}")
            return {"error": "An error occurred while creating payment order"}, 500

@payment_zpay_ns.route('/notify')
class ZPayNotify(Resource):
    @payment_zpay_ns.doc(
        responses={
            200: 'Success',
            400: 'Invalid signature or data',
            500: 'Server Error'
        },
        description='Handle ZPAY payment notification callback'
    )
    def get(self):
        """Handle ZPAY payment notification callback"""
        callback_data = request.args.to_dict()
        logger.info(f"Received ZPAY callback for order {callback_data.get('out_trade_no')}, status {callback_data.get('trade_status')}")
        try:
            body, status = zpay_service.handle_notify(callback_data)
            return make_response(body, status)
        except Exception as e:
            logger.error(f"Error processing ZPAY callback: {str(e)}")
            return make_response("fail", 500)

@payment_zpay_ns.route('/order-status/<string:order_id>')
class ZPayOrderStatus(Resource):
    @jwt_required()
    @payment_zpay_ns.doc(
        responses={
            200: 'Success - Returns order status',
            401: 'Unauthorized',
            404: 'Order not found',
            500: 'Server Error'
        },
        description='Get ZPAY order status'
    )
    def get(self, order_id):
        """Get ZPAY order status"""
        try:
            return zpay_service.get_order_status(get_jwt_identity(), order_id), 200
        except PaymentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error getting order status: {str(e)}")
            return {"error": "An error occurred while getting order status"}, 500

@payment_zpay_ns.route('/orders')
class ZPayUserOrders(Resource):
    @jwt_required()
    @payment_zpay_ns.doc(
        responses={
            200: 'Success - Returns user orders',
            401: 'Unauthorized',
            500: 'Server Error'
        },
        description='Get user ZPAY orders'
    )
    def get(self):
        """Get user ZPAY orders"""
        try:
            orders = zpay_service.list_user_orders(get_jwt_identity())
            return {"orders": orders, "count": len(orders)}, 200
        except Exception as e:
            logger.error(f"Error getting user orders: {str(e)}")
            return {"error": "An error occurred while getting orders"}, 500

@payment_zpay_ns.route('/history')
class ZPayPaymentHistory(Resource):
    @jwt_required()
    @payment_zpay_ns.doc(
        responses={
            200: 'Success - Returns all user payment history',
            401: 'Unauthorized',
            500: 'Server Error'
        },
        description='Get all ZPAY payment history for the current user'
    )
    def get(self):
        """Get all ZPAY payment history for the current user"""
        try:
            orders = zpay_service.list_user_orders(get_jwt_identity())
            return {"orders": orders, "count": len(orders)}, 200
        except Exception as e:
            logger.error(f"Error getting user payment history: {str(e)}")
            return {"error": "An error occurred while getting payment history"}, 500
