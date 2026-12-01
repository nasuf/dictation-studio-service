from flask import request, make_response
from flask_restx import Namespace, Resource, fields
from flask_jwt_extended import get_jwt_identity, jwt_required
import hashlib
import hmac
import json
import logging
import requests
import secrets
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode
from config import (
    USER_PREFIX,
    ZPAY_PID,
    ZPAY_KEY,
    ZPAY_NOTIFY_URL,
    ZPAY_RETURN_URL
)
from payments.plans import update_user_plan
from core.redis_manager import RedisManager

# Configure logging
logger = logging.getLogger(__name__)

# ZPAY Configuration (PID and KEY come from the environment, see config.py)
ZPAY_BASE_URL = "https://zpayz.cn"
ZPAY_SUBMIT_URL = f"{ZPAY_BASE_URL}/submit.php"
ZPAY_API_URL = f"{ZPAY_BASE_URL}/api.php"


# Redis key prefixes
ZPAY_ORDER_PREFIX = "zpay_order:"
ZPAY_USER_ORDERS_PREFIX = "user_zpay_orders:"
ZPAY_CALLBACK_LOCK_PREFIX = "zpay_callback_lock:"

# Order status constants
ORDER_STATUS_PENDING = "pending"
ORDER_STATUS_PAID = "paid"
ORDER_STATUS_FAILED = "failed"
ORDER_STATUS_EXPIRED = "expired"

# Unpaid orders are kept long enough for a late payment to still be reconciled
PENDING_ORDER_EXPIRE_SECONDS = 86400 * 2
ORDER_LOCK_SECONDS = 30

# Delete the lock only if it still holds our token
RELEASE_LOCK_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""

# Payment type mapping
ZPAY_PAYMENT_TYPES = {
    'alipay': '支付宝',
    'wxpay': '微信支付'
}

# Plan pricing (in CNY)
ZPAY_PLAN_PRICING = {
    'Basic': '19',    # 1 month
    'Pro': '49.00',      # 3 months  
    'Premium': '89.00'   # 6 months
}

# Create namespace
payment_zpay_ns = Namespace('payment/zpay', description='ZPAY payment operations')

# Redis manager
redis_manager = RedisManager()
redis_user_client = redis_manager.get_user_client()

# Define models
zpay_order_model = payment_zpay_ns.model('ZPayOrder', {
    'plan': fields.String(required=True, description='Plan name (Premium/Pro/Basic)', enum=['Premium', 'Pro', 'Basic']),
    'duration': fields.Integer(required=True, description='Duration in days', enum=[30, 90, 180]),
    'payType': fields.String(required=True, description='Payment type', enum=['alipay', 'wxpay'])
})

# Utility functions
def generate_order_id() -> str:
    """Generate unique order ID"""
    timestamp = int(time.time())
    random_part = secrets.token_hex(4).upper()
    return f"DS_ZPAY_{timestamp}_{random_part}"

def zpay_configured() -> bool:
    return bool(ZPAY_PID and ZPAY_KEY)

def generate_zpay_signature(params: dict, key: str | None) -> str:
    """Generate ZPAY signature using MD5"""
    # Sort parameters by key name (ASCII order), skipping empty values as ZPAY does
    sorted_params = sorted((k, v) for k, v in params.items() if v not in (None, ''))

    # Build query string
    query_string = '&'.join([f"{k}={v}" for k, v in sorted_params])

    # Add key and generate MD5 hash
    sign_string = query_string + (key or "")
    signature = hashlib.md5(sign_string.encode('utf-8')).hexdigest()

    return signature

def verify_zpay_signature(params: dict, key: str | None, received_sign: str) -> bool:
    """Verify ZPAY callback signature"""
    # Remove sign and sign_type from params
    filtered_params = {k: v for k, v in params.items() if k not in ['sign', 'sign_type']}

    # Generate expected signature
    expected_sign = generate_zpay_signature(filtered_params, key)

    return hmac.compare_digest(expected_sign.lower(), received_sign.lower())

def amounts_match(expected, received) -> bool:
    """Compare money values numerically so '19' and '19.00' are equal"""
    try:
        return Decimal(str(expected)) == Decimal(str(received))
    except (InvalidOperation, TypeError):
        return False

def get_zpay_order_data(order_id: str) -> dict:
    """Get order data from Redis"""
    order_key = f"{ZPAY_ORDER_PREFIX}{order_id}"
    order_data = redis_user_client.hgetall(order_key)
    
    if not order_data:
        return {}
    
    # Parse JSON fields
    parsed_data = {}
    for k, v in order_data.items():
        if k in ['metadata']:
            try:
                parsed_data[k] = json.loads(v)
            except json.JSONDecodeError:
                parsed_data[k] = v
        else:
            parsed_data[k] = v
    
    return parsed_data

def store_zpay_order_data(order_id: str, order_data: dict):
    """Store order data to Redis"""
    order_key = f"{ZPAY_ORDER_PREFIX}{order_id}"
    
    # Convert dict fields to JSON strings
    redis_data = {}
    for k, v in order_data.items():
        if isinstance(v, dict):
            redis_data[k] = json.dumps(v)
        else:
            redis_data[k] = str(v)
    
    redis_user_client.hset(order_key, mapping=redis_data)
    if order_data.get('status') == ORDER_STATUS_PAID:
        # Paid orders are payment records, keep them permanently
        redis_user_client.persist(order_key)
    else:
        redis_user_client.expire(order_key, PENDING_ORDER_EXPIRE_SECONDS)

def add_order_to_user(user_email: str, order_id: str):
    """Add order ID to user's order list"""
    user_orders_key = f"{ZPAY_USER_ORDERS_PREFIX}{user_email}"
    redis_user_client.lpush(user_orders_key, order_id)
    redis_user_client.persist(user_orders_key)

def acquire_order_lock(order_id: str):
    """Acquire the per-order processing lock, returns the lock token or None"""
    token = secrets.token_hex(8)
    lock_key = f"{ZPAY_CALLBACK_LOCK_PREFIX}{order_id}"
    if redis_user_client.set(lock_key, token, nx=True, ex=ORDER_LOCK_SECONDS):
        return token
    return None

def release_order_lock(order_id: str, token: str):
    """Release the lock only if this caller still owns it"""
    lock_key = f"{ZPAY_CALLBACK_LOCK_PREFIX}{order_id}"
    redis_user_client.eval(RELEASE_LOCK_SCRIPT, 1, lock_key, token)

def plan_already_granted(user_email: str, order_id: str) -> bool:
    """Check the user's plan history for a grant from this order"""
    history_raw = redis_user_client.hget(f"{USER_PREFIX}{user_email}", 'plan_update_history')
    if not history_raw:
        return False
    try:
        history = json.loads(history_raw)
    except json.JSONDecodeError:
        return False
    return any(record.get('order_id') == order_id for record in history if isinstance(record, dict))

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
            if not zpay_configured():
                logger.error("ZPAY_PID / ZPAY_KEY not configured")
                return {"error": "Payment is temporarily unavailable"}, 503

            user_email = get_jwt_identity()
            data = request.json

            plan_name = data.get('plan')
            duration = data.get('duration')
            pay_type = data.get('payType')
            
            # Validate input
            if not all([plan_name, duration, pay_type]):
                return {"error": "Plan, duration, and payType are required"}, 400
            
            if plan_name not in ZPAY_PLAN_PRICING:
                return {"error": "Invalid plan selected"}, 400
            
            # Validate duration matches plan (Basic: 30, Pro: 90, Premium: 180)
            expected_durations = {'Basic': 30, 'Pro': 90, 'Premium': 180}
            if plan_name in expected_durations and duration != expected_durations[plan_name]:
                return {"error": f"Invalid duration for {plan_name} plan. Expected {expected_durations[plan_name]} days"}, 400
            
            if pay_type not in ZPAY_PAYMENT_TYPES:
                return {"error": "Invalid payment type"}, 400
            
            # Get pricing
            amount = ZPAY_PLAN_PRICING[plan_name]
            
            # Generate order ID
            order_id = generate_order_id()
            
            # Prepare ZPAY parameters
            zpay_params = {
                'money': amount,
                'name': f"Dictation Studio - {plan_name} Plan - {duration} Days",
                'notify_url': ZPAY_NOTIFY_URL,
                'out_trade_no': order_id,
                'pid': ZPAY_PID,
                'return_url': ZPAY_RETURN_URL,
                'sitename': 'Dictation Studio',
                'type': pay_type
            }
            
            # Generate signature
            signature = generate_zpay_signature(zpay_params, ZPAY_KEY)
            
            # Build payment URL
            # Send exactly the parameters that were signed (empty values are skipped)
            signed_params = {k: v for k, v in zpay_params.items() if v not in (None, '')}
            payment_url = f"{ZPAY_SUBMIT_URL}?" + urlencode({**signed_params, 'sign': signature, 'sign_type': 'MD5'})
            
            # Store order data
            order_data = {
                'order_id': order_id,
                'user_email': user_email,
                'plan_name': plan_name,
                'duration': duration,
                'amount': amount,
                'pay_type': pay_type,
                'status': ORDER_STATUS_PENDING,
                'created_at': int(datetime.now(timezone.utc).timestamp() * 1000),
                'payment_url': payment_url,
                'metadata': {
                    'zpay_params': zpay_params,
                    'signature': signature
                }
            }
            
            store_zpay_order_data(order_id, order_data)
            add_order_to_user(user_email, order_id)
            
            logger.info(f"Created ZPAY order for user: {user_email}, order: {order_id}, plan: {plan_name}")
            
            return {
                "orderId": order_id,
                "paymentUrl": payment_url,
                "amount": amount,
                "currency": "CNY"
            }, 200
            
        except Exception as e:
            logger.error(f"Error creating ZPAY order: {str(e)}")
            return {"error": "An error occurred while creating payment order"}, 500

def grant_paid_order(order_id: str, trade_no: str, paid_money, source: str) -> dict:
    """
    Single entry point for turning a paid ZPAY order into a plan.
    Used by the notify callback, the order-status check and the reconcile script.
    The order is only marked paid after the plan update succeeds, so a failure
    leaves it pending and ZPAY's callback retries (or reconcile) can finish it.
    """
    token = acquire_order_lock(order_id)
    if not token:
        return {"success": False, "error": "Payment already being processed"}

    try:
        order_data = get_zpay_order_data(order_id)
        if not order_data:
            return {"success": False, "error": "Order not found"}

        if order_data.get('status') == ORDER_STATUS_PAID:
            logger.info(f"Order {order_id} already processed")
            return {"success": True, "message": "Already processed"}

        expected_amount = order_data.get('amount')
        if not amounts_match(expected_amount, paid_money):
            logger.error(f"Amount mismatch for order {order_id}: expected {expected_amount}, received {paid_money}")
            return {"success": False, "error": "Amount mismatch"}

        # Guards against granting twice if a previous attempt updated the plan
        # but failed before the order was saved as paid
        if not plan_already_granted(order_data['user_email'], order_id):
            try:
                plan_data = update_user_plan(
                    order_data['user_email'],
                    order_data['plan_name'],
                    int(order_data['duration']),
                    False,  # ZPAY doesn't support recurring payments
                    from_order=order_id
                )
            except Exception as e:
                logger.error(f"Error updating user plan for order {order_id}: {str(e)}")
                return {"success": False, "error": "Plan update failed"}
            order_data['plan_update_result'] = plan_data
            logger.info(f"Updated plan for user {order_data['user_email']} from order {order_id} ({source}): {plan_data}")

        order_data['status'] = ORDER_STATUS_PAID
        order_data['trade_no'] = trade_no or ''
        order_data['paid_at'] = int(datetime.now(timezone.utc).timestamp() * 1000)
        order_data['paid_source'] = source
        store_zpay_order_data(order_id, order_data)

        return {"success": True}

    finally:
        release_order_lock(order_id, token)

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
            if not zpay_configured():
                logger.error("ZPAY_PID / ZPAY_KEY not configured")
                return make_response("fail", 500)

            # Validate required fields
            required_fields = ['pid', 'trade_no', 'out_trade_no', 'type', 'name', 'money', 'trade_status', 'sign', 'sign_type']
            missing_fields = [field for field in required_fields if field not in callback_data]
            if missing_fields:
                logger.error(f"Missing required fields: {missing_fields}")
                return make_response("fail", 400)

            if callback_data.get('pid') != ZPAY_PID:
                logger.error(f"ZPAY callback pid mismatch: {callback_data.get('pid')}")
                return make_response("fail", 400)

            received_sign = callback_data.get('sign', '')
            if not verify_zpay_signature(callback_data, ZPAY_KEY, received_sign):
                logger.error(f"Invalid ZPAY callback signature for order {callback_data.get('out_trade_no')}")
                return make_response("fail", 400)

            trade_no = callback_data.get('trade_no')
            out_trade_no = callback_data.get('out_trade_no')
            trade_status = callback_data.get('trade_status')

            if trade_status != 'TRADE_SUCCESS':
                logger.warning(f"Payment not successful for order {out_trade_no}, status: {trade_status}")
                order_data = get_zpay_order_data(out_trade_no)
                # Never downgrade an order that is already paid
                if order_data and order_data.get('status') == ORDER_STATUS_PENDING:
                    order_data['status'] = ORDER_STATUS_FAILED
                    store_zpay_order_data(out_trade_no, order_data)
                return make_response("success", 200)  # Return success to stop retries

            result = grant_paid_order(out_trade_no, trade_no, callback_data.get('money'), 'notify')

            if result['success']:
                logger.info(f"Successfully processed ZPAY payment for order: {out_trade_no}")
                return make_response("success", 200)

            # A non-success reply makes ZPAY retry the notification later
            logger.error(f"Failed to process ZPAY payment for order {out_trade_no}: {result['error']}")
            return make_response("fail", 500)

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
            user_email = get_jwt_identity()

            order_data = get_zpay_order_data(order_id)
            if not order_data or order_data.get('user_email') != user_email:
                return {"error": "Order not found"}, 404

            # If the callback has not arrived yet, ask ZPAY directly
            if order_data.get('status') == ORDER_STATUS_PENDING:
                zpay_status = query_zpay_order_status(order_id)
                if zpay_status and zpay_status.get('status') == 'paid':
                    result = grant_paid_order(order_id, zpay_status.get('trade_no'), zpay_status.get('money'), 'status_check')
                    if not result['success']:
                        logger.error(f"Failed to grant order {order_id} during status check: {result['error']}")
                    order_data = get_zpay_order_data(order_id)

            # Get updated user info if payment is successful
            user_info = None
            if order_data.get('status') == ORDER_STATUS_PAID:
                user_key = f"{USER_PREFIX}{user_email}"
                user_data = redis_user_client.hgetall(user_key)
                if user_data:
                    user_info = {}
                    for k, v in user_data.items():
                        if k != 'password':
                            try:
                                user_info[k] = json.loads(v)
                            except json.JSONDecodeError:
                                user_info[k] = v

            return {
                "orderId": order_id,
                "status": order_data.get('status'),
                "tradeNo": order_data.get('trade_no'),
                "amount": order_data.get('amount'),
                "planName": order_data.get('plan_name'),
                "duration": order_data.get('duration'),
                "createdAt": order_data.get('created_at'),
                "paidAt": order_data.get('paid_at'),
                "userInfo": user_info
            }, 200

        except Exception as e:
            logger.error(f"Error getting order status: {str(e)}")
            return {"error": "An error occurred while getting order status"}, 500

def query_zpay_order_status(order_id: str) -> dict | None:
    """Query order status from ZPAY API. ZPAY reports payment as status=1."""
    if not zpay_configured():
        return None
    try:
        response = requests.get(
            ZPAY_API_URL,
            params={'act': 'order', 'pid': ZPAY_PID, 'key': ZPAY_KEY, 'out_trade_no': order_id},
            timeout=10
        )

        if response.status_code == 200:
            result = response.json()
            if str(result.get('code')) == '1':
                return {
                    'status': 'paid' if str(result.get('status')) == '1' else 'pending',
                    'trade_no': result.get('trade_no'),
                    'money': result.get('money')
                }

        return None

    except Exception as e:
        logger.error(f"Error querying ZPAY order status for {order_id}: {str(e)}")
        return None

def list_user_orders(user_email: str) -> list:
    """Collect a user's ZPAY orders, newest first"""
    user_orders_key = f"{ZPAY_USER_ORDERS_PREFIX}{user_email}"
    order_ids = redis_user_client.lrange(user_orders_key, 0, -1)

    orders = []
    for order_id in order_ids:
        order_data = get_zpay_order_data(order_id)
        if order_data:
            orders.append({
                "orderId": order_id,
                "status": order_data.get('status'),
                "planName": order_data.get('plan_name'),
                "duration": order_data.get('duration'),
                "amount": order_data.get('amount'),
                "payType": order_data.get('pay_type'),
                "createdAt": order_data.get('created_at'),
                "paidAt": order_data.get('paid_at')
            })

    orders.sort(key=lambda x: int(x.get('createdAt') or 0), reverse=True)
    return orders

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
            orders = list_user_orders(get_jwt_identity())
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
            orders = list_user_orders(get_jwt_identity())
            return {"orders": orders, "count": len(orders)}, 200
        except Exception as e:
            logger.error(f"Error getting user payment history: {str(e)}")
            return {"error": "An error occurred while getting payment history"}, 500

def reconcile_pending_zpay_orders() -> dict:
    """
    Ask ZPAY about every pending order and grant the ones that were paid.
    Covers lost callbacks and failed plan updates. Run periodically from cron
    on the host via `docker exec dictation-studio-service python reconcile_zpay.py`.
    """
    checked = granted = 0
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

    for key in redis_user_client.scan_iter(match=f"{ZPAY_ORDER_PREFIX}*"):
        order_data = redis_user_client.hgetall(key)
        order_id = order_data.get('order_id')
        if not order_id or order_data.get('status') != ORDER_STATUS_PENDING:
            continue

        checked += 1
        try:
            zpay_status = query_zpay_order_status(order_id)
            if zpay_status and zpay_status.get('status') == 'paid':
                result = grant_paid_order(order_id, zpay_status.get('trade_no'), zpay_status.get('money'), 'reconcile')
                if result['success']:
                    granted += 1
                    logger.info(f"Reconciled paid ZPAY order {order_id}")
                else:
                    logger.error(f"Failed to reconcile ZPAY order {order_id}: {result['error']}")
            elif now_ms - int(order_data.get('created_at') or now_ms) > PENDING_ORDER_EXPIRE_SECONDS * 1000 // 2:
                # Unpaid for a day: mark expired, the key itself expires a day later
                redis_user_client.hset(key, 'status', ORDER_STATUS_EXPIRED)
        except Exception as e:
            logger.error(f"Error reconciling ZPAY order {order_id}: {str(e)}")

    return {"checked": checked, "granted": granted}
