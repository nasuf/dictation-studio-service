"""HTTP layer for /auth. The logic lives in login_service.py and user_admin_service.py."""
from flask import jsonify, request, make_response
from flask_restx import Namespace, Resource, fields
from flask_jwt_extended import create_access_token, create_refresh_token, get_jwt_identity, get_jwt, jwt_required, unset_jwt_cookies
import json
import logging
from config import JWT_ACCESS_TOKEN_EXPIRES, JWT_REFRESH_TOKEN_EXPIRES
from core.auth_helpers import add_token_to_blacklist, admin_required
from auth import login_service, user_admin_service
from auth.errors import AuthError

# Configure logging
logger = logging.getLogger(__name__)

# Create a namespace for user-related routes
auth_ns = Namespace('auth', description='Authentication operations')

# Define models
google_token_model = auth_ns.model('GoogleToken', {
    'token': fields.String(required=True, description='Google Access token')
})

# Add new model for login
login_model = auth_ns.model('Login', {
    'email': fields.String(required=True, description='Email'),
    'username': fields.String(required=True, description='Username'),
    'avatar': fields.String(required=True, description='User avatar URL'),
    'explanation_language': fields.String(description='For a new user: en (the default), zh, zhTraditional, ja, ko, es, fr or de'),
    'language': fields.String(description='Interface language of a new user, the same choices'),
    'source': fields.String(description='Where a new user came from: a host, a utm_source, direct, invite or articles'),
    'invite_code': fields.String(description='An invite code to apply (from sign-up or an invite link)')
})

# Add new model for email check
email_check_model = auth_ns.model('EmailCheck', {
    'email': fields.String(required=True, description='Email to check')
})

# Add new model for plan update
plan_update_model = auth_ns.model('PlanUpdate', {
    'email': fields.String(required=True, description='User email'),
    'plan': fields.String(required=True, description='New plan for the user'),
    'duration': fields.Integer(required=False, description='Plan duration for the user, only applicable for "Pro" and "Premium" plans')
})

# Add new model for role update
role_update_model = auth_ns.model('RoleUpdate', {
    'email': fields.String(required=True, description='User email'),
    'role': fields.String(required=True, description='New role for the user')
})

supabase_token_model = auth_ns.model('SupabaseToken', {
    'access_token': fields.String(required=True, description='Supabase Access Token')
})

# Define model for user info
user_info_model = auth_ns.model('UserInfo', {
    'email': fields.String(required=True, description='User email'),
    'avatar': fields.String(required=True, description='User avatar URL'),
    'username': fields.String(required=True, description='Username'),
    'explanation_language': fields.String(description='For a new user: en (the default), zh, zhTraditional, ja, ko, es, fr or de'),
    'language': fields.String(description='Interface language of a new user, the same choices'),
    'source': fields.String(description='Where a new user came from: a host, a utm_source, direct, invite or articles'),
    'invite_code': fields.String(description='An invite code to apply (from sign-up or an invite link)')
})


def _with_tokens(payload, email):
    """200 JSON response carrying a new access and refresh token in the x-ds-* headers."""
    response = make_response(jsonify(payload), 200)
    response.headers['x-ds-access-token'] = create_access_token(identity=email, expires_delta=JWT_ACCESS_TOKEN_EXPIRES)
    response.headers['x-ds-refresh-token'] = create_refresh_token(identity=email, expires_delta=JWT_REFRESH_TOKEN_EXPIRES)
    return response


@auth_ns.route('/userinfo')
class UserInfo(Resource):
    @auth_ns.expect(user_info_model)
    @auth_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 500: 'Server Error'})
    def post(self):
        """Update or create user information and return user details"""
        data = dict(request.json or {})
        try:
            email = login_service.resolve_login_email(data)
        except AuthError as e:
            return {"error": e.message}, e.status
        if not email:
            return {"error": "Email is required"}, 400

        user_info = login_service.save_userinfo(email, data)
        return _with_tokens({"message": "User information processed successfully", "user": user_info}, email)

@auth_ns.route('/logout')
class Logout(Resource):
    @jwt_required()
    @auth_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def post(self):
        """Logout the current user"""
        try:
            add_token_to_blacklist(get_jwt()['jti'])

            response = jsonify({"message": "Successfully logged out"})
            unset_jwt_cookies(response)

            logger.info("User successfully logged out")
            return response

        except Exception as e:
            logger.error(f"Error during logout: {str(e)}")
            return {"error": "An error occurred during logout"}, 500

@auth_ns.route('/login')
class Login(Resource):
    @auth_ns.expect(login_model)
    @auth_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 500: 'Server Error'})
    def post(self):
        """Login or create a user without password"""
        try:
            data = request.json or {}
            email = login_service.resolve_login_email(data)
            user_data = login_service.login(email, data.get('username'), data.get('avatar'),
                                            data.get('explanation_language'), data.get('invite_code'),
                                            data.get('language'), data.get('source'))
            return _with_tokens({"message": "Login successful", "user": user_data}, email)
        except AuthError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error during login: {str(e)}")
            return {"error": "An error occurred during login"}, 500

@auth_ns.route('/refresh-token')
class TokenRefresh(Resource):
    @jwt_required(refresh=True)
    @auth_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def post(self):
        current_user = get_jwt_identity()
        response = make_response(jsonify({"message": "Token refreshed"}), 200)
        response.headers['x-ds-access-token'] = create_access_token(identity=current_user)
        # The body is the user info, replacing the message above
        response.data = json.dumps(login_service.get_user_info(current_user))
        return response

@auth_ns.route('/check-email')
class CheckEmail(Resource):
    @auth_ns.expect(email_check_model)
    @auth_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 500: 'Server Error'})
    def post(self):
        """Check if an email already exists"""
        try:
            if login_service.email_exists(request.json.get('email')):
                return {"exists": True, "message": "Email already exists"}, 200
            return {"exists": False, "message": "Email is available"}, 200
        except AuthError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error checking email existence: {str(e)}")
            return {"error": "An error occurred while checking email"}, 500

@auth_ns.route('/users')
class Users(Resource):
    @jwt_required()
    @admin_required()
    @auth_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """Get all users"""
        try:
            return {"users": user_admin_service.list_users()}, 200
        except Exception as e:
            logger.error(f"Error retrieving users: {str(e)}")
            return {"error": "An error occurred while retrieving users"}, 500

@auth_ns.route('/user/plan')
class UserPlan(Resource):
    @jwt_required()
    @admin_required()
    @auth_ns.expect(plan_update_model)
    @auth_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 403: 'Forbidden', 404: 'User Not Found', 500: 'Server Error'})
    def put(self):
        """Update user plan"""
        try:
            data = request.json
            results, success_count, failure_count = user_admin_service.set_plans(
                data.get('emails', []), data.get('plan'), data.get('duration'), get_jwt_identity())
            return {
                "message": f"Plan update completed. {success_count} successful, {failure_count} failed.",
                "results": results
            }, 200
        except AuthError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error updating user plans: {str(e)}")
            return {"error": "An error occurred while updating user plans"}, 500

@auth_ns.route('/user/role')
class UserRole(Resource):
    @jwt_required()
    @admin_required()
    @auth_ns.expect(role_update_model)
    @auth_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 403: 'Forbidden', 404: 'User Not Found', 500: 'Server Error'})
    def put(self):
        """Update user role"""
        try:
            data = request.json
            results, success_count, failure_count = user_admin_service.set_roles(
                data.get('emails', []), data.get('role'), get_jwt_identity())
            return {
                "message": f"Role update completed. {success_count} successful, {failure_count} failed.",
                "results": results
            }, 200
        except AuthError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error updating user roles: {str(e)}")
            return {"error": "An error occurred while updating user roles"}, 500
