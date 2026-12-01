"""The shared 'service' namespace. Route modules register on it, service.py mounts it."""
from flask_restx import Namespace

ns = Namespace('service', description='Dictation Studio Service Operations')
