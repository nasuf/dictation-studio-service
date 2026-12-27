import sys
import os
import logging
from flask import Flask
from flask_restx import Api
from flask_cors import CORS
from flask_jwt_extended import JWTManager
from config import JWT_SECRET_KEY, JWT_ACCESS_TOKEN_EXPIRES
from core.auth_helpers import is_token_revoked
from core.error_handlers import register_error_handlers

from auth.routes import auth_ns
from users.routes import user_ns
from payments.routes import payment_ns
from payments.waffo import payment_waffo_ns
from payments.zpay import payment_zpay_ns
from content.namespace import ns
from insights.routes import ai_ns
# Imported for their side effect of registering routes on ns / user_ns
import admin.stats  # noqa: F401
import content.channel  # noqa: F401
import content.transcript  # noqa: F401
import users.error_reports  # noqa: F401
import users.feedback  # noqa: F401
import users.recommendations  # noqa: F401
import visits.routes  # noqa: F401

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = Flask(__name__)
CORS(app, expose_headers=['x-ds-access-token', 'x-ds-refresh-token'])
app.config['JWT_SECRET_KEY'] = JWT_SECRET_KEY
app.config['JWT_ACCESS_TOKEN_EXPIRES'] = JWT_ACCESS_TOKEN_EXPIRES
app.config['JWT_TOKEN_LOCATION'] = ['headers']  # Only allow JWT tokens in headers
app.config['ERROR_INCLUDE_MESSAGE'] = False  # Don't append exception text to error responses
jwt = JWTManager(app)
jwt.token_in_blocklist_loader(is_token_revoked)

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
api.add_namespace(payment_waffo_ns, path='/dictation-studio/payment/waffo')
api.add_namespace(ai_ns, path='/dictation-studio/ai')

# Each gunicorn worker loads the app after forking, so every worker keeps the voice token renewed
if os.environ.get('DASHSCOPE_API_KEY') and 'pytest' not in sys.modules:
    from shadowing import tokens
    tokens.start_renewal()


if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=4001, threaded=True)
