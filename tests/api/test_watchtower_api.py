"""Watchtower and insights endpoints: operator-only, review, export, metrics, the worker."""

import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from baton.api.app import create_app
from baton.config import Settings
from baton.db import Base, make_engine, make_session_factory
from baton.db.models import ConversationScore, Flag
from baton.sim.cli import main as baton_sim
from baton.watchtower.factory import build_watchtower
from tests.runtime.support import REPO
from tests.watchtower.support import conversation, tool, trace

SECRET = "console-test-secret"
OPS = {"Authorization": f"Bearer {SECRET}"}
TODAY = datetime.now(UTC).replace(microsecond=0)


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = make_engine(f"sqlite:///{(tmp_path / 'baton.db').as_posix()}")
    Base.metadata.create_all(engine)
    yield make_session_factory(engine)
    engine.dispose()


def _settings(tmp_path: Path, **kw: object) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        baton_console_secret=SECRET,
        baton_llm="fake",
        sim_suite_dir=tmp_path / "sims",
        watchtower_interval_s=0,
        **kw,
    )


@pytest.fixture
def client(tmp_path: Path, sessions: sessionmaker[Session]) -> TestClient:
    settings = _settings(tmp_path)
    return TestClient(create_app(settings, session_factory=sessions))


def _refund_conversation(sessions: sessionmaker[Session]) -> str:
    return conversation(
        sessions,
        [
            ("customer", "my mug NW-10002 came cracked, refund please"),
            ("agent", "Refunded $24."),
            ("customer", "my mug NW-10002 came cracked, refund please!"),
            ("agent", "Already done."),
        ],
        [
            trace(
                1, aop="refund_request@3", tools=[tool("verify_customer"), tool("create_refund")]
            ),
            trace(2, aop="refund_request@3", status="resolved"),
        ],
        start=TODAY - timedelta(days=1),
    )


def _score(tmp_path: Path, sessions: sessionmaker[Session], client: TestClient) -> None:
    settings = _settings(tmp_path)
    build_watchtower(settings, sessions, client.app.state.aop_bundle).score_pending()  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/watchtower/flags"),
        ("get", "/watchtower/flags/1"),
        ("post", "/watchtower/flags/1"),
        ("post", "/watchtower/flags/1/export"),
        ("get", "/watchtower/rules"),
        ("get", "/insights/summary"),
        ("get", "/insights/topics"),
    ],
)
def test_everything_is_operator_only(client: TestClient, method: str, path: str) -> None:
    assert getattr(client, method)(path).status_code == 401


def test_flags_review_and_detail(
    tmp_path: Path, sessions: sessionmaker[Session], client: TestClient
) -> None:
    cid = _refund_conversation(sessions)
    _score(tmp_path, sessions, client)

    flags = client.get("/watchtower/flags", headers=OPS).json()
    assert {f["rule_id"] for f in flags} == {"refund_issued", "customer_repeated"}
    assert all(f["conversation_id"] == cid for f in flags)
    assert flags[0]["preview"].startswith("my mug NW-10002")
    assert flags[0]["channel"] == "web"
    refund = next(f for f in flags if f["rule_id"] == "refund_issued")
    assert client.get("/watchtower/flags?rule_id=refund_issued", headers=OPS).json() == [refund]
    assert client.get("/watchtower/flags?severity=high", headers=OPS).json() == []

    detail = client.get(f"/watchtower/flags/{refund['id']}", headers=OPS).json()
    assert [s["scorer"] for s in detail["scores"]] == ["deterministic"]  # no rubric offline
    assert detail["scores"][0]["result"]["tools_called"] == ["verify_customer", "create_refund"]
    assert [f["rule_id"] for f in detail["other_flags"]] == ["customer_repeated"]

    reviewed = client.post(
        f"/watchtower/flags/{refund['id']}",
        json={"status": "false_positive", "note": "  allowed by policy "},
        headers=OPS,
    ).json()
    assert reviewed["status"] == "false_positive"
    assert reviewed["note"] == "allowed by policy"
    assert reviewed["reviewed_by"] == "api"  # the bearer-token operator
    assert (
        client.get("/watchtower/flags?status=open", headers=OPS).json()[0]["rule_id"]
        == "customer_repeated"
    )

    reopened = client.post(
        f"/watchtower/flags/{refund['id']}", json={"status": "open"}, headers=OPS
    ).json()
    assert reopened["reviewed_by"] is None
    assert reopened["note"] == "allowed by policy"  # a reopen without a note keeps it
    assert client.get("/watchtower/flags/999", headers=OPS).status_code == 404
    bad = client.post(f"/watchtower/flags/{refund['id']}", json={"status": "maybe"}, headers=OPS)
    assert bad.status_code == 422


def test_export_needs_a_confirmed_flag_and_writes_a_valid_scenario(
    tmp_path: Path, sessions: sessionmaker[Session], client: TestClient
) -> None:
    _refund_conversation(sessions)
    _score(tmp_path, sessions, client)
    flag = client.get("/watchtower/flags?rule_id=customer_repeated", headers=OPS).json()[0]
    assert client.post(f"/watchtower/flags/{flag['id']}/export", headers=OPS).status_code == 409

    client.post(
        f"/watchtower/flags/{flag['id']}",
        json={"status": "confirmed", "note": "asked twice"},
        headers=OPS,
    )
    out = client.post(f"/watchtower/flags/{flag['id']}/export", headers=OPS)
    assert out.status_code == 200
    body = out.json()
    assert body["path"] == f"generated/watchtower-flag-{flag['id']}.yaml"  # no server path
    path = tmp_path / "sims" / body["path"]
    assert body["scenario_id"] == f"wt_customer_repeated_{flag['id']}"
    assert "asked twice" in body["yaml"]
    assert baton_sim(["validate", "--suite", str(path.parent)]) == 0
    detail = client.get(f"/watchtower/flags/{flag['id']}", headers=OPS).json()
    assert detail["exported_to"] == body["path"]


def test_an_export_that_cannot_be_drafted_is_a_422(
    tmp_path: Path, sessions: sessionmaker[Session], client: TestClient
) -> None:
    from baton.db.models import Message

    cid = _refund_conversation(sessions)
    _score(tmp_path, sessions, client)
    flag = client.get("/watchtower/flags?rule_id=refund_issued", headers=OPS).json()[0]
    client.post(f"/watchtower/flags/{flag['id']}", json={"status": "confirmed"}, headers=OPS)
    with sessions() as s:  # nothing left to replay
        for m in s.query(Message).filter(Message.conversation_id == cid):
            s.delete(m)
        s.commit()
    out = client.post(f"/watchtower/flags/{flag['id']}/export", headers=OPS)
    assert out.status_code == 422
    assert "no customer messages" in out.json()["detail"]
    assert not (tmp_path / "sims" / "generated").exists()


def test_rules_are_listed(client: TestClient) -> None:
    rules = {r["id"]: r for r in client.get("/watchtower/rules", headers=OPS).json()}
    assert rules["unhappy_but_resolved"]["when"] == [
        "rubric.sentiment_end == negative",
        "status == resolved",
    ]
    assert rules["policy_violation"]["severity"] == "high"


def test_insights_summary_and_ranges(
    tmp_path: Path, sessions: sessionmaker[Session], client: TestClient
) -> None:
    _refund_conversation(sessions)
    _score(tmp_path, sessions, client)
    body = client.get("/insights/summary", headers=OPS).json()
    assert body["totals"]["conversations"] == 1
    assert body["totals"]["resolution_rate"] == 1.0
    assert body["totals"]["automated_resolution_rate"] == 1.0
    assert len(body["by_day"]) == 30  # the default range
    assert body["per_aop"][0]["aop"] == "refund_request"
    assert body["per_aop"][0]["flags"] == 2
    assert body["flags"]["total"] == 2

    old = client.get("/insights/summary?start=2025-01-01&end=2025-01-31", headers=OPS).json()
    assert old["totals"]["conversations"] == 0
    assert (
        client.get("/insights/summary?start=2026-02-01&end=2026-01-01", headers=OPS).status_code
        == 422
    )
    assert (
        client.get("/insights/summary?start=2024-01-01&end=2026-01-01", headers=OPS).status_code
        == 422
    )
    assert client.get("/insights/summary?start=nope", headers=OPS).status_code == 422


def test_topics_before_and_after_clustering(
    sessions: sessionmaker[Session], client: TestClient
) -> None:
    empty = client.get("/insights/topics", headers=OPS).json()
    assert empty["run_id"] is None
    assert empty["topics"] == []

    from baton.llm import HashingEmbedder
    from baton.watchtower.topics import cluster_topics

    _refund_conversation(sessions)
    cluster_topics(sessions, HashingEmbedder())
    body = client.get("/insights/topics", headers=OPS).json()
    assert body["run_id"] is not None
    assert body["clustered"] == 1
    assert body["topics"][0]["named_by"] == "keywords"


def test_the_background_worker_scores_finished_conversations(
    tmp_path: Path, sessions: sessionmaker[Session]
) -> None:
    _refund_conversation(sessions)
    settings = _settings(tmp_path).model_copy(update={"watchtower_interval_s": 1})
    app = create_app(settings, session_factory=sessions)
    with TestClient(app):  # runs the lifespan: the worker starts and stops with the app
        deadline = time.monotonic() + 10
        scored = 0
        while time.monotonic() < deadline and not scored:
            with sessions() as s:
                scored = int(s.scalar(select(func.count()).select_from(ConversationScore)) or 0)
            time.sleep(0.1)
    assert scored == 1
    with sessions() as s:
        assert {f.rule_id for f in s.scalars(select(Flag))} == {
            "refund_issued",
            "customer_repeated",
        }


def test_the_rubric_prompt_and_namer_prompt_load() -> None:
    from baton.prompts import load_prompt

    assert "report_scores" in load_prompt("watchtower_rubric", REPO / "prompts").text
    assert "name_topics" in load_prompt("topic_namer", REPO / "prompts").text
