"""The nightly demo reset: store back to seed, conversations cleared, traffic regenerated."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from baton.api.auth import create_user
from baton.config import get_settings
from baton.db import make_engine, make_session_factory
from baton.db.models import Conversation, User, UserRole
from scripts import reset_demo
from scripts.generate_traffic import migrate
from tests.dbutil import database_url


def test_the_reset_clears_conversations_keeps_users_and_regenerates_traffic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store_http: TestClient
) -> None:
    url = database_url(tmp_path)
    migrate(url)
    sessions = make_session_factory(make_engine(url))
    with sessions() as s:
        create_user(s, "ada", "correct horse battery", UserRole.ADMIN)
        s.add(Conversation(channel="web"))  # a visitor's conversation
        s.commit()
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("MOCK_COMMERCE_ADMIN_TOKEN", "reset-me")
    get_settings.cache_clear()

    store_http.post("/orders/NW-10002/refund", json={"amount_cents": 500, "reason": "x"})
    assert reset_demo.main(["--traffic", "20"], http=store_http) == 0
    assert store_http.get("/orders/NW-10002").json()["refunded_cents"] == 0

    with sessions() as s:
        assert s.scalar(select(func.count()).select_from(Conversation)) == 20  # traffic only
        assert s.scalar(select(User.username)) == "ada"


def test_without_a_token_the_store_step_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOCK_COMMERCE_ADMIN_TOKEN", raising=False)
    get_settings.cache_clear()
    from baton.config import Settings

    assert "skipped" in reset_demo.reset_store(Settings(_env_file=None))  # type: ignore[call-arg]
