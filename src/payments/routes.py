"""HTTP layer for /payment: Stripe checkout, membership verification codes, invite codes and the admin
billing views."""
import logging

import stripe
from flask import request
from flask_jwt_extended import get_jwt_identity, jwt_required
from flask_restx import Namespace, Resource, fields

from config import VERIFICATION_CODE_EXPIRE_SECONDS
from core.auth_helpers import admin_required
from payments import admin_billing, checkout, codes, methods, orders, prices, referrals, stripe_service, waffo_service
from payments.codes import DURATION_MAPPING
from payments.errors import PaymentError

# Configure logging
logger = logging.getLogger(__name__)

# Create namespace
payment_ns = Namespace('payment', description='Payment operations')

# Define models
payment_model = payment_ns.model('Payment', {
    'plan': fields.String(required=True, description='Plan name (Premium/Pro)', enum=['Premium', 'Pro']),
    'duration': fields.Integer(required=True, description='Duration in days'),
    'isRecurring': fields.Boolean(required=True, description='Whether the subscription is recurring')
})

verification_code_model = payment_ns.model('VerificationCode', {
    'duration': fields.String(required=True, description='Membership duration (30days, 60days, 90days)',
        enum=['30days', '60days', '90days'])
})

verification_model = payment_ns.model('Verification', {
    'code': fields.String(required=True, description='Verification code to validate')
})


def _stripe_error(e):
    return {"error": getattr(e, "user_message", None) or "Payment provider error"}, 400


@payment_ns.route('/create-session')
class CreateCheckoutSession(Resource):
    @jwt_required()
    @payment_ns.expect(payment_model)
    @payment_ns.doc(
        responses={
            200: 'Success - Returns session ID and checkout URL',
            400: 'Invalid Input',
            401: 'Unauthorized',
            500: 'Server Error'
        },
        description='Create a Stripe checkout session for plan subscription'
    )
    def post(self):
        """Create Stripe checkout session for plan subscription"""
        try:
            data = request.json
            session = stripe_service.create_checkout_session(
                get_jwt_identity(), data.get('plan'), data.get('duration'), data.get('isRecurring'))
            return {
                "sessionId": session.id,
                "url": session.url # redirect url to stripe checkout page
            }, 200
        except PaymentError as e:
            return {"error": e.message}, e.status
        except stripe.error.StripeError as e:
            logger.error(f"Stripe error: {str(e)}")
            return _stripe_error(e)
        except Exception as e:
            logger.error(f"Error creating payment session: {str(e)}")
            return {"error": "An error occurred while creating payment session"}, 500

@payment_ns.route('/webhook')
class StripeWebhook(Resource):
    @payment_ns.doc(
        responses={
            200: 'Success',
            400: 'Invalid signature or payload',
            500: 'Server Error'
        },
        description='Handle Stripe webhook events for checkout session completion'
    )
    def post(self):
        """Handle Stripe webhook events for checkout session completion"""
        try:
            stripe_service.handle_webhook(request.get_data(), request.headers.get('Stripe-Signature'))
            return {"success": True}, 200
        except PaymentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error processing webhook: {str(e)}")
            return {"error": "An error occurred while processing webhook"}, 500

@payment_ns.route('/verify-session/<string:session_id>')
class VerifyPayment(Resource):
    @jwt_required()
    @payment_ns.doc(
        responses={
            200: 'Success - Returns payment status',
            400: 'Invalid session ID',
            401: 'Unauthorized',
            500: 'Server Error'
        },
        description='Verify payment session status'
    )
    def post(self, session_id):
        """Verify payment session status"""
        try:
            status, user_info = stripe_service.verify_session(session_id)
            return {"status": status, "userInfo": user_info}, 200
        except stripe.error.StripeError as e:
            logger.error(f"Stripe error: {str(e)}")
            return _stripe_error(e)
        except Exception as e:
            logger.error(f"Error verifying payment session: {str(e)}")
            return {"error": "An error occurred while verifying payment session"}, 500

@payment_ns.route('/cancel-subscription')
class CancelSubscription(Resource):
    @jwt_required()
    @payment_ns.doc(
        responses={
            200: 'Success - Subscription cancelled',
            400: 'Bad Request',
            401: 'Unauthorized',
            404: 'Subscription not found',
            500: 'Server Error'
        },
        description='Cancel user\'s current subscription'
    )
    def post(self):
        """Cancel user's current subscription"""
        try:
            plan_data = stripe_service.cancel_subscription(get_jwt_identity())
            return {
                "message": "Subscription cancelled successfully",
                "plan": plan_data
            }, 200
        except PaymentError as e:
            return {"error": e.message}, e.status
        except stripe.error.StripeError as e:
            logger.error(f"Stripe error while cancelling subscription: {str(e)}")
            return _stripe_error(e)
        except Exception as e:
            logger.error(f"Error cancelling subscription: {str(e)}")
            return {"error": "An error occurred while cancelling subscription"}, 500

@payment_ns.route('/generate-code')
class GenerateVerificationCode(Resource):
    @jwt_required()
    @admin_required()
    @payment_ns.expect(verification_code_model)
    @payment_ns.doc(
        responses={
            200: 'Success - Returns verification code',
            400: 'Invalid Input',
            401: 'Unauthorized',
            500: 'Server Error'
        },
        description='Generate a verification code for membership duration'
    )
    def post(self):
        """Generate a verification code for membership duration"""
        try:
            duration = request.json.get('duration')
            if not duration or duration not in DURATION_MAPPING:
                return {"error": "Invalid duration specified"}, 400
            code = codes.generate_code(duration, DURATION_MAPPING[duration], get_jwt_identity())
            return {"code": code, "expires_in": VERIFICATION_CODE_EXPIRE_SECONDS}, 200
        except Exception as e:
            logger.error(f"Error generating verification code: {str(e)}")
            return {"error": "An error occurred while generating verification code"}, 500

@payment_ns.route('/verify-code')
class VerifyCode(Resource):
    @jwt_required()
    @payment_ns.expect(verification_model)
    @payment_ns.doc(
        responses={
            200: 'Success - Code verified and membership applied',
            400: 'Invalid Input or Code',
            401: 'Unauthorized',
            404: 'Code Not Found or Expired',
            500: 'Server Error'
        },
        description='Verify a membership code and apply the membership'
    )
    def post(self):
        """Verify a membership code and apply the membership"""
        try:
            user_email = get_jwt_identity()
            plan_data = codes.redeem_code(user_email, request.json.get('code'))
            logger.info(f"Successfully applied membership for user {user_email}: {plan_data}")
            return {
                "message": "Membership successfully applied",
                "plan": plan_data
            }, 200
        except PaymentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error verifying code: {str(e)}")
            return {"error": "An error occurred while verifying code"}, 500

@payment_ns.route('/verification-codes')
class VerificationCodes(Resource):
    @jwt_required()
    @admin_required()
    @payment_ns.doc(
        responses={
            200: 'Success - Returns all active verification codes',
            401: 'Unauthorized',
            403: 'Forbidden - Not an admin',
            500: 'Server Error'
        },
        description='Get all active verification codes (Admin only)'
    )
    def get(self):
        """Get all active verification codes (Admin only)"""
        try:
            active = codes.list_active_codes()
            return {"codes": active, "count": len(active)}, 200
        except Exception as e:
            logger.error(f"Error retrieving verification codes: {str(e)}")
            return {"error": "An error occurred while retrieving verification codes"}, 500

@payment_ns.route('/assign-code')
class AssignVerificationCode(Resource):
    @jwt_required()
    @admin_required()
    @payment_ns.expect(payment_ns.model('AssignCode', {
        'code': fields.String(required=True, description='Verification code to assign'),
        'userEmail': fields.String(required=True, description='Email of the user to assign the code to')
    }))
    @payment_ns.doc(
        responses={
            200: 'Success - Code assigned to user',
            400: 'Invalid Input or Code',
            401: 'Unauthorized',
            403: 'Forbidden - Not an admin',
            404: 'Code Not Found or Expired',
            500: 'Server Error'
        },
        description='Assign a verification code to a specific user (Admin only)'
    )
    def post(self):
        """Assign a verification code to a specific user (Admin only)"""
        try:
            data = request.json
            code = data.get('code')
            user_email = data.get('userEmail')
            if not code or not user_email:
                return {"error": "Verification code and user email are required"}, 400

            plan_data = codes.assign_code(user_email, code, get_jwt_identity())
            logger.info(f"Admin assigned membership to user {user_email}. Plan details: {plan_data}")
            return {
                "message": f"Membership successfully assigned to {user_email}",
                "plan": plan_data
            }, 200
        except PaymentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error assigning verification code: {str(e)}")
            return {"error": "An error occurred while assigning verification code"}, 500

# 如果需要自定义天数，可以添加一个新的模型
custom_verification_code_model = payment_ns.model('CustomVerificationCode', {
    'days': fields.Integer(required=True, description='Custom membership duration in days')
})

@payment_ns.route('/generate-custom-code')
class GenerateCustomVerificationCode(Resource):
    @jwt_required()
    @admin_required()
    @payment_ns.expect(custom_verification_code_model)
    @payment_ns.doc(
        responses={
            200: 'Success - Returns verification code',
            400: 'Invalid Input',
            401: 'Unauthorized',
            500: 'Server Error'
        },
        description='Generate a verification code with custom duration in days'
    )
    def post(self):
        """Generate a verification code with custom duration in days"""
        try:
            days = request.json.get('days')
            if not days or not isinstance(days, int) or days <= 0:
                return {"error": "Invalid days specified. Must be a positive integer."}, 400
            code = codes.generate_code(f"custom_{days}days", days, get_jwt_identity())
            return {"code": code, "expires_in": VERIFICATION_CODE_EXPIRE_SECONDS}, 200
        except Exception as e:
            logger.error(f"Error generating custom verification code: {str(e)}")
            return {"error": "An error occurred while generating custom verification code"}, 500


# Invite codes

@payment_ns.route('/invite')
class Invite(Resource):
    @jwt_required()
    @payment_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """The user's invite code (created the first time), what it gives and earns, and the code applied
        to their own account"""
        try:
            return referrals.summary_for(get_jwt_identity()), 200
        except Exception as e:
            logger.error(f"Error getting the invite summary: {type(e).__name__}")
            return {"error": "An error occurred while getting your invite code"}, 500


@payment_ns.route('/invite/bind')
class InviteBind(Resource):
    @jwt_required()
    @payment_ns.expect(payment_ns.model('InviteBind', {
        'code': fields.String(required=True, description='The invite code')
    }))
    @payment_ns.doc(responses={200: 'Success', 400: 'Own code', 401: 'Unauthorized', 404: 'Code not found',
                               409: 'Already applied or already paid', 500: 'Server Error'})
    def post(self):
        """Apply an invite code to the user's account before their first payment"""
        try:
            return referrals.bind(get_jwt_identity(), (request.json or {}).get('code'), 'manual'), 200
        except referrals.InviteError as e:
            return {"error": e.message, "reason": e.reason}, e.status
        except Exception as e:
            logger.error(f"Error applying an invite code: {type(e).__name__}")
            return {"error": "An error occurred while applying the invite code"}, 500


# Admin billing views (read-only)

def _admin_view(load):
    try:
        return load(), 200
    except ValueError as e:
        return {"error": str(e)}, 400
    except Exception as e:
        logger.error(f"Error loading an admin billing view: {type(e).__name__}: {e}")
        return {"error": "An error occurred while loading billing data"}, 500


@payment_ns.route('/admin/overview')
class AdminBillingOverview(Resource):
    @jwt_required()
    @admin_required()
    def get(self):
        """Paid orders, revenue, invite codes, bindings, conversions and rewarded days"""
        return _admin_view(admin_billing.overview)


@payment_ns.route('/admin/orders')
class AdminOrders(Resource):
    @jwt_required()
    @admin_required()
    @payment_ns.doc(params={'status': 'pending, paid, failed or expired', 'email': 'Part of the email',
                            'limit': 'Page size (max 200)', 'offset': 'Rows to skip'})
    def get(self):
        """Orders, newest first"""
        args = request.args
        return _admin_view(lambda: admin_billing.list_orders(args.get('status'), args.get('email'),
                                                             args.get('limit', 50), args.get('offset', 0)))


@payment_ns.route('/admin/members')
class AdminMembers(Resource):
    @jwt_required()
    @admin_required()
    @payment_ns.doc(params={'all': '1 to include Free users', 'email': 'Part of the email'})
    def get(self):
        """Users with a membership or an AI pack, with what they paid"""
        args = request.args
        return _admin_view(lambda: {"members": admin_billing.list_members(args.get('all') == '1',
                                                                          args.get('email'))})


@payment_ns.route('/admin/members/<string:email>')
class AdminMemberDetail(Resource):
    @jwt_required()
    @admin_required()
    def get(self, email):
        """One user's plan, AI pack, plan and AI history, orders and referrals"""
        return _admin_view(lambda: admin_billing.member_detail(email))


@payment_ns.route('/admin/referrals')
class AdminReferrals(Resource):
    @jwt_required()
    @admin_required()
    @payment_ns.doc(params={'email': 'Only bindings with this user as invitee or inviter'})
    def get(self):
        """Every invite code binding, its first order and the inviter's reward"""
        return _admin_view(lambda: {"referrals": admin_billing.list_referrals(request.args.get('email'))})


@payment_ns.route('/admin/inviters')
class AdminInviters(Resource):
    @jwt_required()
    @admin_required()
    def get(self):
        """Every invite code with its bindings, paying friends and rewards"""
        return _admin_view(lambda: {"inviters": admin_billing.list_inviters()})


@payment_ns.route('/admin/referral-events')
class AdminReferralEvents(Resource):
    @jwt_required()
    @admin_required()
    @payment_ns.doc(params={'email': 'Only events with this user', 'limit': 'Max events (500)'})
    def get(self):
        """The referral audit trail, newest first"""
        args = request.args
        return _admin_view(lambda: {"events": admin_billing.list_referral_events(args.get('email'),
                                                                                 args.get('limit', 200))})


@payment_ns.route('/admin/audit')
class AdminAudit(Resource):
    @jwt_required()
    @admin_required()
    @payment_ns.doc(params={'search': 'Part of an email, the start of an order id, or a subscription, payment or event id',
                            'category': 'order, subscription, webhook, membership, referral or admin',
                            'problems': '1 for refused and failed ones only', 'limit': 'Page size (max 200)',
                            'offset': 'Rows to skip'})
    def get(self):
        """What happened to orders, subscriptions and memberships, newest first"""
        args = request.args
        return _admin_view(lambda: admin_billing.audit_log(args.get('search'), args.get('category'),
                                                           args.get('problems') == '1', args.get('limit', 50),
                                                           args.get('offset', 0)))


@payment_ns.route('/admin/methods')
class AdminPaymentMethods(Resource):
    @jwt_required()
    @admin_required()
    def get(self):
        """The ways to pay, and whether new orders can use them"""
        return _admin_view(lambda: {"methods": methods.states()})

    @jwt_required()
    @admin_required()
    @payment_ns.expect(payment_ns.model('PaymentMethodSwitch', {
        'method': fields.String(required=True, enum=list(methods.METHODS)),
        'isOpen': fields.Boolean(required=True)
    }))
    def put(self):
        """Open or close a way to pay, at once. Orders and subscriptions that exist go on"""
        data = request.get_json(silent=True) or {}
        return _admin_view(lambda: {"methods": methods.switch(data.get('method'), data.get('isOpen'), get_jwt_identity())})


@payment_ns.route('/admin/prices')
class AdminPrices(Resource):
    @jwt_required()
    @admin_required()
    def get(self):
        """Every price, with who changed it and what it was to begin with"""
        return _admin_view(prices.admin_list)

    @jwt_required()
    @admin_required()
    @payment_ns.expect(payment_ns.model('PriceChange', {
        'list': fields.String(required=True, enum=list(prices.DEFAULTS)),
        'plan': fields.String(required=True, enum=['Premium', 'AI']),
        'duration': fields.Integer(required=True, enum=[30, 365, 36500]),
        'price': fields.String(required=True, example='4.99'),
        'offerPrice': fields.String(description='Lifetime plans only: the price until the offer ends')
    }))
    def put(self):
        """Set a price for new orders, at once. Orders and subscriptions that exist keep theirs"""
        data = request.get_json(silent=True) or {}
        return _admin_view(lambda: prices.change(data.get('list'), data.get('plan'), data.get('duration'), data.get('price'),
                                                 data.get('offerPrice'), get_jwt_identity()))


# The plans page

@payment_ns.route('/prices')
class Prices(Resource):
    @payment_ns.doc(responses={200: 'Success', 500: 'Server Error'})
    def get(self):
        """The prices for everyone, signed in or not: the public pages show them"""
        try:
            return prices.public_list(), 200
        except Exception as e:
            logger.error(f"Error listing the prices: {type(e).__name__}: {e}")
            return {"error": "An error occurred while listing the prices"}, 500



@payment_ns.route('/plans')
class Plans(Resource):
    @jwt_required()
    @payment_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """What the user can buy, every open way to pay each plan with its price, and their subscriptions"""
        try:
            return checkout.plans_for(get_jwt_identity()), 200
        except Exception as e:
            logger.error(f"Error listing plans: {type(e).__name__}: {e}")
            return {"error": "An error occurred while listing plans"}, 500


@payment_ns.route('/orders')
class Orders(Resource):
    @jwt_required()
    @payment_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """The user's orders, newest first"""
        try:
            return {"orders": orders.list_user_orders(get_jwt_identity())}, 200
        except Exception as e:
            logger.error(f"Error listing a user's orders: {type(e).__name__}")
            return {"error": "An error occurred while listing your orders"}, 500

    @jwt_required()
    @payment_ns.expect(payment_ns.model('Order', {
        'plan': fields.String(required=True, enum=['Premium', 'AI']),
        'duration': fields.Integer(required=True, enum=[30, 365, 36500]),
        'method': fields.String(required=True, enum=list(methods.METHODS)),
        'price': fields.String(description='The price the buyer was shown; 409 if it has changed'),
        'language': fields.String(description='Interface language, for the payment page')
    }))
    @payment_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 409: 'Already subscribed, or the price changed',
                               503: 'Unavailable, or the method is closed'})
    def post(self):
        """Create an order; returns its id and the provider's payment page"""
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return {"error": "Plan, duration and method are required"}, 400
        try:
            order = waffo_service.create_order(get_jwt_identity(), data.get('plan'), data.get('duration'), data.get('method'),
                                               data.get('language'), data.get('price'))
            return {"orderId": order['order_id'], "paymentUrl": order['payment_url'], "amount": order['amount'],
                    "currency": order['currency']}, 200
        except waffo_service.PriceChanged as e:
            return {"error": e.message, "reason": "price_changed"}, e.status
        except PaymentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error creating an order: {type(e).__name__}")
            return {"error": "An error occurred while creating the order"}, 500


@payment_ns.route('/orders/<string:order_id>')
class OrderStatus(Resource):
    @jwt_required()
    @payment_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 404: 'Order not found'})
    def get(self, order_id):
        """The user's order, granted if its provider reports it paid"""
        try:
            return waffo_service.get_order_status(get_jwt_identity(), order_id), 200
        except PaymentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error getting an order: {type(e).__name__}")
            return {"error": "An error occurred while getting the order"}, 500
