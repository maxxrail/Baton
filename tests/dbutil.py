"""Test databases: SQLite files by default, Postgres when `BATON_TEST_DATABASE_URL` is set.

CI runs the whole suite a second time against a Postgres service. Each test then gets its own
schema (`CREATE SCHEMA t_<random>`, selected with the connection's `search_path`), which is
much faster than a database per test and just as isolated. Schemas are dropped when the
session ends.
"""

import os
import uuid
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.pool import NullPool

from baton.db import Base, make_engine

POSTGRES_URL = os.environ.get("BATON_TEST_DATABASE_URL", "")
_schemas: list[str] = []


def on_postgres() -> bool:
    return bool(POSTGRES_URL)


def database_url(tmp_path: Path, name: str = "baton.db") -> str:
    """A URL for an empty database (no tables)."""
    if not POSTGRES_URL:
        return f"sqlite:///{(tmp_path / name).as_posix()}"
    schema = f"t_{uuid.uuid4().hex[:16]}"
    admin = create_engine(POSTGRES_URL, poolclass=NullPool)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    admin.dispose()
    _schemas.append(schema)
    sep = "&" if "?" in POSTGRES_URL else "?"
    return f"{POSTGRES_URL}{sep}options={quote(f'-csearch_path={schema}')}"


def fresh_engine(tmp_path: Path, name: str = "baton.db") -> Engine:
    """An engine on a new database with every table created from the models."""
    engine = make_engine(database_url(tmp_path, name))
    Base.metadata.create_all(engine)
    return engine


def drop_schemas() -> None:
    if not POSTGRES_URL or not _schemas:
        return
    admin = create_engine(POSTGRES_URL, poolclass=NullPool)
    with admin.begin() as conn:
        # Connections a test leaked (left idle in a transaction) would hold locks on their
        # schema and block the drop; the session is over, so end them.
        conn.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = current_database() AND pid <> pg_backend_pid()"
            )
        )
    for schema in _schemas:  # one transaction each: a single one runs out of locks
        with admin.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '10s'"))
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
    admin.dispose()
    _schemas.clear()
