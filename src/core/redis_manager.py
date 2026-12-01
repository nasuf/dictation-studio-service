# redis_manager.py
import redis
from redis import ConnectionPool
from config import REDIS_BLACKLIST_DB, REDIS_HOST, REDIS_PORT, REDIS_PASSWORD, REDIS_RESOURCE_DB, REDIS_USER_DB


class RedisManager:
    """One shared client (and connection pool) per Redis DB for the whole process."""
    _clients = {}

    @classmethod
    def _get_client(cls, db, max_connections):
        if db not in cls._clients:
            pool = ConnectionPool(
                host=REDIS_HOST,
                port=REDIS_PORT,
                db=db,
                password=REDIS_PASSWORD,
                decode_responses=True,  # automatically decode responses
                max_connections=max_connections,
                socket_timeout=60,
                socket_connect_timeout=15,
                retry_on_timeout=True,
                health_check_interval=30,
                socket_keepalive=True,
                socket_keepalive_options={}  # Use default keepalive options
            )
            cls._clients[db] = redis.Redis(connection_pool=pool)
        return cls._clients[db]

    @classmethod
    def get_resource_client(cls):
        # Larger pool for concurrent batch processing
        return cls._get_client(REDIS_RESOURCE_DB, max_connections=20)

    @classmethod
    def get_user_client(cls):
        return cls._get_client(REDIS_USER_DB, max_connections=10)

    @classmethod
    def get_blacklist_client(cls):
        return cls._get_client(REDIS_BLACKLIST_DB, max_connections=5)
