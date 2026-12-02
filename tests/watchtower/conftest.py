from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy.orm import Session, sessionmaker

from baton.aop.compiler import compile_aops
from baton.aop.models import AOPBundle
from baton.db import make_session_factory
from tests.dbutil import fresh_engine
from tests.runtime.support import REPO


@pytest.fixture(scope="session")
def bundle() -> AOPBundle:
    return compile_aops(REPO / "aops", prompts_dir=REPO / "prompts")


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = fresh_engine(tmp_path, "baton.db")
    yield make_session_factory(engine)
    engine.dispose()
