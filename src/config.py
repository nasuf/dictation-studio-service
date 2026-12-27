import json
import os
from datetime import timedelta

# Redis Configuration
REDIS_HOST = os.getenv('REDIS_HOST')
REDIS_PORT = os.getenv('REDIS_PORT')
REDIS_PASSWORD = os.getenv('REDIS_PASSWORD')

# Redis Configuration for User Data
REDIS_USER_DB = 0 
REDIS_RESOURCE_DB = 1
REDIS_BLACKLIST_DB = 2

CHANNEL_PREFIX = "channel:"
VIDEO_PREFIX = "video:"
USER_PREFIX = "user:"
VERIFICATION_CODE_PREFIX = "verification_code:"
TRANSCRIPT_FILTERS_PREFIX = "transcript_filters:"
ATTACHMENT_PREFIX = "attachment:"

# JWT Configuration
JWT_SECRET_KEY = os.getenv('JWT_SECRET_KEY')
if not JWT_SECRET_KEY or len(JWT_SECRET_KEY) < 32:
    raise RuntimeError('JWT_SECRET_KEY must be set to a random string of at least 32 characters')
JWT_ACCESS_TOKEN_EXPIRES = timedelta(minutes=120)
JWT_REFRESH_TOKEN_EXPIRES = False

# default expiry time is 30 days (UTC milliseconds)
USER_PLAN_DEFAULT = json.dumps({
    "name": "Free", 
    # "expireTime": int((datetime.now(timezone.utc) + timedelta(days=30)).timestamp() * 1000), 
    "expireTime": None,
    "isRecurring": False, 
    "status": "active"
})
USER_ROLE_DEFAULT = "User"
USER_DICTATION_CONFIG_DEFAULT = json.dumps({"playback_speed": 1, "auto_repeat": 0, "shortcuts": {"repeat": "Tab", "next": "Enter", "prev": "ControlLeft"}})
USER_LANGUAGE_DEFAULT = "en"

# Supabase (frontend login). The anon key is public; it is also shipped in the UI bundle.
SUPABASE_URL = os.getenv('SUPABASE_URL', 'https://orvcshdggqwqpndspqzm.supabase.co')
SUPABASE_ANON_KEY = os.getenv('SUPABASE_ANON_KEY', 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6Im9ydmNzaGRnZ3F3cXBuZHNwcXptIiwicm9sZSI6ImFub24iLCJpYXQiOjE3Mjk0MDEyNTcsImV4cCI6MjA0NDk3NzI1N30.OtWRrOxagU6DUiAvgEYioAanPTdYrMZ2gfa0-PCO0LY')
# /auth/login and /auth/userinfo only issue a JWT for the email verified from a Supabase token
SUPABASE_AUTH_REQUIRED = True

# Stripe Configuration
STRIPE_SECRET_KEY = os.getenv('STRIPE_SECRET_KEY')
STRIPE_WEBHOOK_SECRET = os.getenv('STRIPE_WEBHOOK_SECRET')
STRIPE_SUCCESS_URL = os.getenv('STRIPE_SUCCESS_URL')
STRIPE_CANCEL_URL = os.getenv('STRIPE_CANCEL_URL')

# ZPAY Configuration
ZPAY_PID = os.getenv('ZPAY_PID')
ZPAY_KEY = os.getenv('ZPAY_KEY')
ZPAY_NOTIFY_URL = os.getenv('ZPAY_NOTIFY_URL')
ZPAY_RETURN_URL = os.getenv('ZPAY_RETURN_URL')

# Waffo Pancake: USD payments, and the safety check of what users write before it goes to an AI model (Prompt Sift).
# Both stay off until the merchant id and the private key are set. A key belongs to one environment.
WAFFO_MERCHANT_ID = os.getenv('WAFFO_MERCHANT_ID')
WAFFO_PRIVATE_KEY = os.getenv('WAFFO_PRIVATE_KEY')  # PEM; line breaks may be written as \n
WAFFO_STORE_ID = os.getenv('WAFFO_STORE_ID')
WAFFO_ENVIRONMENT = os.getenv('WAFFO_ENVIRONMENT') or 'test'  # test or prod
WAFFO_WEBHOOK_PUBLIC_KEY = os.getenv('WAFFO_WEBHOOK_PUBLIC_KEY')  # PEM, of the same environment
# Real payments in USD are open to everyone (since 2026-12-27). false: for admins only; what is paid stays paid
WAFFO_OPEN = os.getenv('WAFFO_OPEN', 'true').lower() == 'true'
WAFFO_RETURN_URL = os.getenv('WAFFO_RETURN_URL') or 'https://www.dictationstudio.com/payment/success'

# Visibility
VISIBILITY_PUBLIC = "public"
VISIBILITY_PRIVATE = "private"
VISIBILITY_ALL = "all"

# Language
LANGUAGE_EN = "en"
LANGUAGE_ZH = "zh"
LANGUAGE_JA = "ja"
LANGUAGE_KO = "ko"
LANGUAGE_ALL = "all"

# 验证码过期时间（秒）
# Verification code expiration time (seconds)
VERIFICATION_CODE_EXPIRE_SECONDS = 3600  # 1 hour

# Resource DB. Keep immutable editions and learner bindings out of public video lists.
TRANSCRIPT_HISTORY_PREFIX = "transcript_history:"
TRANSCRIPT_BINDINGS_PREFIX = "transcript_bindings:"
