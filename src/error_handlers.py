import logging
from flask_jwt_extended.exceptions import NoAuthorizationError, InvalidHeaderError, JWTDecodeError, RevokedTokenError
from flask_restx import Api
from jwt.exceptions import PyJWTError

logger = logging.getLogger(__name__)

def register_error_handlers(api_instance: Api):
    """Register global error handlers for Flask-RESTX Api instance"""
    
    @api_instance.errorhandler(NoAuthorizationError)
    def handle_auth_error(error):
        logger.warning("JWT validation failed: Missing Authorization Header")
        return {"error": "Missing Authorization Header"}, 401

    @api_instance.errorhandler(InvalidHeaderError)
    def handle_invalid_header_error(error):
        logger.warning(f"JWT validation failed: Invalid header - {str(error)}")
        return {"error": str(error)}, 401

    @api_instance.errorhandler(JWTDecodeError)
    def handle_jwt_decode_error(error):
        logger.warning(f"JWT validation failed: Token decode error - {str(error)}")
        return {"error": str(error)}, 401

    @api_instance.errorhandler(RevokedTokenError)
    def handle_revoked_token_error(error):
        logger.warning("JWT validation failed: token has been revoked")
        return {"error": "Invalid or expired token"}, 401

    @api_instance.errorhandler(PyJWTError)
    def handle_invalid_token_error(error):
        # Bad signature, expired, malformed: the client must log in again
        logger.warning(f"JWT validation failed: {type(error).__name__} - {str(error)}")
        return {"error": "Invalid or expired token"}, 401

    @api_instance.errorhandler(Exception)
    def handle_general_exception(error):
        logger.error(f"Unhandled exception: {str(error)}")
        return {"error": "Internal Server Error"}, 500

    return api_instance