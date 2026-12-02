"""Apply pending database migrations. Deploy runs this before starting the new container:
    python -m jobs.migrate

Migrations are the files in src/migrations, applied in name order, each in its own transaction:
  NNN_name.sql  plain SQL
  NNN_name.py   a run(conn) function, for data moves SQL can't do (e.g. reading Redis)
Applied versions are recorded in ds_meta.schema_migrations; editing an applied file is an error.
"""
import hashlib
import importlib.util
import logging
import sys
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from core import db

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / 'migrations'
LOCK_ID = 7342001  # pg_advisory_lock key: one migration run at a time


def _migration_files():
    return sorted(p for p in MIGRATIONS_DIR.iterdir()
                  if p.suffix in ('.sql', '.py') and p.name[:3].isdigit())


def _run_python(path, conn):
    spec = importlib.util.spec_from_file_location(f"migration_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.run(conn)


def apply_migrations(conn):
    """Apply every pending migration on an autocommit connection. Returns the versions applied."""
    conn.execute("create schema if not exists ds_meta")
    conn.execute("""create table if not exists ds_meta.schema_migrations (
                        version text primary key,
                        checksum text not null,
                        applied_at timestamptz not null default now())""")
    conn.execute("select pg_advisory_lock(%s)", (LOCK_ID,))
    try:
        applied = {r['version']: r['checksum']
                   for r in conn.execute("select version, checksum from ds_meta.schema_migrations")}
        done = []
        for path in _migration_files():
            checksum = hashlib.sha256(path.read_bytes()).hexdigest()
            if path.stem in applied:
                if applied[path.stem] != checksum:
                    raise RuntimeError(f"Migration {path.name} was edited after it was applied; add a new migration instead")
                continue
            logger.info(f"Applying migration {path.name}")
            with conn.transaction():
                if path.suffix == '.sql':
                    conn.execute(path.read_text())
                else:
                    _run_python(path, conn)
                conn.execute("insert into ds_meta.schema_migrations (version, checksum) values (%s, %s)",
                             (path.stem, checksum))
            done.append(path.stem)
        return done
    finally:
        conn.execute("select pg_advisory_unlock(%s)", (LOCK_ID,))


def main():
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(name)s: %(message)s')
    with psycopg.connect(db.conninfo(), autocommit=True, row_factory=dict_row) as conn:
        done = apply_migrations(conn)
    logger.info(f"Migrations applied: {done or 'none pending'}")


if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        logging.getLogger(__name__).error(f"Migration failed: {e}")
        sys.exit(1)
