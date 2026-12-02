"""Stripe checkout, webhook and subscription cancellation."""
import logging
from datetime import datetime, timezone

import stripe

from config import STRIPE_CANCEL_URL, STRIPE_SECRET_KEY, STRIPE_SUCCESS_URL, STRIPE_WEBHOOK_SECRET
from payments import repository
from payments.errors import PaymentError
from payments.plans import attach_plan, update_user_plan

logger = logging.getLogger(__name__)

stripe.api_key = STRIPE_SECRET_KEY

# Define Stripe price IDs for different plans
STRIPE_PRICE_IDS = {
    'Basic': {
        'OneTime': 'price_1QLQ1uIIAqSdCVKTeFznb96J',
        'Recurring': 'price_1QKKPbIIAqSdCVKTirwsdkhZ'
    },
    'Pro': {
        'OneTime': 'price_1QLQ5eIIAqSdCVKTLUhszqnD',
        'Recurring': 'price_1QKKRaIIAqSdCVKT95VKqeru'
    },
    'Premium': {
        'OneTime': 'price_1QNqxqIIAqSdCVKTIoYfNQxq',
        'Recurring': 'price_1QNqz4IIAqSdCVKTgjuYjaGB'
    }
}


def create_checkout_session(user_email, plan_name, duration, isRecurring):
    """Returns the Stripe checkout session; its url is the checkout page to redirect to."""
    if not plan_name or not duration:
        raise PaymentError("Plan and duration are required", 400)
    if plan_name not in STRIPE_PRICE_IDS:
        raise PaymentError("Invalid plan selected", 400)

    # Stored with the session and read back by the webhook
    metadata = {
        'user_email': user_email,
        'plan': plan_name,
        'duration': str(duration),
        'isRecurring': str(isRecurring)
    }
    price_key = 'Recurring' if isRecurring else 'OneTime'
    session = stripe.checkout.Session.create(
        payment_method_types=['card'],
        line_items=[{
            'price': STRIPE_PRICE_IDS[plan_name][price_key],
            'quantity': 1,
        }],
        mode='subscription' if isRecurring else 'payment',
        success_url=f"{STRIPE_SUCCESS_URL}?payment_session_id={{CHECKOUT_SESSION_ID}}",
        cancel_url=STRIPE_CANCEL_URL,
        customer_email=user_email,
        metadata=metadata
    )
    logger.info(f"Created Stripe session for user: {user_email}, plan: {plan_name}")
    return session


def handle_webhook(payload, sig_header):
    """Verify the webhook signature and grant the plan for a paid checkout session."""
    try:
        event = stripe.Webhook.construct_event(payload, sig_header, STRIPE_WEBHOOK_SECRET)
    except ValueError:
        logger.error("Invalid payload")
        raise PaymentError("Invalid payload", 400)
    except stripe.error.SignatureVerificationError:
        logger.error("Invalid signature")
        raise PaymentError("Invalid signature", 400)

    if event['type'] != 'checkout.session.completed':
        logger.warning(f"Unhandled event type: {event['type']}")
        return

    session = event['data']['object']
    if session.payment_status != 'paid':
        logger.warning(f"Checkout session {session.id} not paid yet")
        return

    metadata = session.get('metadata', {})
    user_email = metadata.get('user_email')
    plan_name = metadata.get('plan')
    duration = int(metadata.get('duration', 0))
    isRecurring = str(metadata.get('isRecurring')).lower() == 'true'  # metadata values are strings
    logger.info(f"Received session metadata: {metadata}")

    if not all([user_email, plan_name, duration]):
        logger.error(f"Missing required metadata in session {session.id}")
        raise PaymentError("Missing required metadata", 400)

    try:
        plan_data = update_user_plan(user_email, plan_name, duration, isRecurring, source='stripe')
    except Exception as e:
        # A non-2xx reply makes Stripe redeliver the webhook later
        logger.error(f"Error updating user plan for session {session.id}: {str(e)}")
        raise PaymentError("Plan update failed", 500)
    logger.info(f"Successfully updated plan for user {user_email}: {plan_data}")


def verify_session(session_id):
    """Returns (payment_status, user_info) for a checkout session."""
    session = stripe.checkout.Session.retrieve(session_id)
    logger.info(f"Session verification successful: {session}")
    user_email = session.metadata.get('user_email')
    return session.payment_status, attach_plan(repository.get_public_user_info(user_email), user_email)


def cancel_subscription(user_email):
    """Cancel at period end. The plan stays usable until its next payment time."""
    if not repository.user_exists(user_email):
        raise PaymentError("User not found", 404)

    plan_data = repository.get_plan(user_email) or {}
    if not plan_data.get('isRecurring'):
        raise PaymentError("No active recurring subscription found", 404)

    customers = stripe.Customer.list(email=user_email, limit=1)
    if not customers.data:
        raise PaymentError("No Stripe customer found", 404)

    subscriptions = stripe.Subscription.list(customer=customers.data[0].id, limit=1)
    if not subscriptions.data:
        raise PaymentError("No active subscription found", 404)

    stripe.Subscription.modify(subscriptions.data[0].id, cancel_at_period_end=True)

    # expireTime should be set to original nextPaymentTime, and remove nextPaymentTime
    plan_data['cancelledAt'] = int(datetime.now(timezone.utc).timestamp() * 1000)
    plan_data['status'] = 'cancelled'
    plan_data['expireTime'] = plan_data['nextPaymentTime']
    plan_data.pop('nextPaymentTime', None)
    repository.save_plan(user_email, plan_data, {'time': plan_data['cancelledAt'], 'source': 'stripe_cancel'})

    logger.info(f"Subscription cancelled for user: {user_email}")
    return plan_data
