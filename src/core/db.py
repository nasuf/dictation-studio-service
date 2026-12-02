"""Postgres (Supabase) connection pool. Opened on first use, so importing the app never needs the database.

The database is far away (VPS in Chicago, Supabase in Singapore, ~230 ms per round trip):
keep one warm connection per process and make each operation a single statement where possible.
"""
import os
import threading

from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

LOCAL_HOSTS = {'localhost', '127.0.0.1', '::1'}
POOL_MAX_SIZE = 3  # per gunicorn worker; the Supabase session pooler has a small connection budget

_pool = None
_pool_lock = threading.Lock()


def conninfo():
    """DATABASE_URL with TLS required for anything but a local database. Never log the result: it has the password."""
    url = os.getenv('DATABASE_URL')
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    params = conninfo_to_dict(url)
    if 'sslmode' not in params and params.get('host') not in LOCAL_HOSTS:
        params['sslmode'] = 'require'
    params.setdefault('connect_timeout', 10)
    # Keep idle connections alive through NATs between the VPS and the pooler
    params.setdefault('keepalives', 1)
    params.setdefault('keepalives_idle', 60)
    return make_conninfo('', **params)


def _get_pool():
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = ConnectionPool(
                    conninfo(), min_size=1, max_size=POOL_MAX_SIZE, timeout=15,
                    max_idle=240, max_lifetime=1800, open=True, name='billing',
                    # autocommit: a single statement costs one round trip; use conn.transaction() for more
                    kwargs={'autocommit': True, 'row_factory': dict_row},
                )
    return _pool


def connection():
    """Context manager yielding a pooled connection (autocommit, rows as dicts)."""
    return _get_pool().connection()


def close():
    """Close the pool (jobs call this before exiting; tests between runs)."""
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.close()
            _pool = None
