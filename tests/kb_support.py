"""Shared help-center test helpers (fixtures that use them live in tests/conftest.py)."""

from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from baton.db import make_session_factory
from tests.dbutil import fresh_engine

REPO = Path(__file__).resolve().parents[1]
KB_DIR = REPO / "data" / "kb"


def make_kb_sessions(path: Path) -> sessionmaker[Session]:
    return make_session_factory(fresh_engine(path.parent, path.name))
