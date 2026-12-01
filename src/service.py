import sys
import os
import logging
import threading
from flask import Flask
from flask_restx import Api
from flask_cors import CORS
from flask_jwt_extended import JWTManager
from config import JWT_SECRET_KEY, JWT_ACCESS_TOKEN_EXPIRES

from auth import auth_ns
from error_handlers import register_error_handlers
from user import user_ns
from payment import payment_ns
from payment_zpay import payment_zpay_ns
from service_ns import ns
# Imported for their side effect of registering routes on ns
import admin_stats  # noqa: F401
import channel  # noqa: F401
import transcript  # noqa: F401
import user_error_reports  # noqa: F401
import user_feedback  # noqa: F401
import user_recommendations  # noqa: F401

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = Flask(__name__)
CORS(app, expose_headers=['x-ds-access-token', 'x-ds-refresh-token'])
app.config['JWT_SECRET_KEY'] = JWT_SECRET_KEY
app.config['JWT_ACCESS_TOKEN_EXPIRES'] = JWT_ACCESS_TOKEN_EXPIRES
app.config['JWT_TOKEN_LOCATION'] = ['headers']  # Only allow JWT tokens in headers
jwt = JWTManager(app)

api = Api(
    app, 
    version='1.0', 
    title='Dictation Studio API', 
    description='API for Dictation Studio'
)
register_error_handlers(api)

api.add_namespace(ns, path='/dictation-studio/service')
api.add_namespace(auth_ns, path='/dictation-studio/auth')
api.add_namespace(user_ns, path='/dictation-studio/user')
api.add_namespace(payment_ns, path='/dictation-studio/payment')
api.add_namespace(payment_zpay_ns, path='/dictation-studio/payment/zpay')


def schedule_check_expired_plans():
    from payment import check_expired_plans
    try:
        check_expired_plans()
    except Exception as e:
        print(f"Error in scheduled check_expired_plans: {e}")
    # check every 300 seconds
    threading.Timer(300, schedule_check_expired_plans).start()

def start_initial_check_expired_plans():
    """Start the first check after 10 seconds delay"""
    logger.info("Starting initial check_expired_plans")
    threading.Timer(10, schedule_check_expired_plans).start()

if __name__ == '__main__':
    # Only start the timer in the main process, not in the reloader process
    if os.environ.get('WERKZEUG_RUN_MAIN') == 'true':
        start_initial_check_expired_plans()
    app.run(debug=True, host='0.0.0.0', port=4001, threaded=True)
