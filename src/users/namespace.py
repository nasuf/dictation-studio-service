from flask_restx import Namespace

# Create a namespace for user-related routes
user_ns = Namespace('user', description='User operations')
