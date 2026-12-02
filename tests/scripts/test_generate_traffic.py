"""The traffic generator and `baton-watchtower` from the command line, on a fresh database."""

from pathlib import Path

import pytest

from baton.config import get_settings
from baton.watchtower.cli import main as watchtower
from scripts import generate_traffic
from scripts.traffic_pool import POOL, load_pool, slim_trace
from tests.dbutil import database_url


@pytest.fixture
def database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    url = database_url(tmp_path, "baton.db")
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    return url


def test_generate_migrates_a_fresh_database_and_fills_it(
    database: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert generate_traffic.main(["--n", "30", "--days", "3", "--no-topics"]) == 0
    out = capsys.readouterr().out
    assert "inserted 30 conversations over 3 days" in out
    assert "watchtower: scored 30" in out
    assert "rubric skipped (no ANTHROPIC_API_KEY)" in out

    # Everything is scored already; the CLI finds nothing left to do.
    assert watchtower(["score"]) == 0
    assert "scored 0 conversations" in capsys.readouterr().out
    assert watchtower(["topics", "--days", "10", "--k", "3"]) == 0
    assert "topic run" in capsys.readouterr().out
    assert watchtower(["flags"]) == 0
    assert watchtower(["rules"]) == 0
    assert "policy_violation       high    rubric.policy_adherence < 3" in capsys.readouterr().out


def test_bad_arguments_and_an_unmigrated_database(
    database: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert generate_traffic.main(["--n", "0"]) == 2
    assert watchtower(["score"]) == 2
    assert "alembic upgrade head" in capsys.readouterr().err


def test_the_pool_is_real_redacted_conversations() -> None:
    pool = load_pool(POOL)
    assert len(pool) >= 300
    statuses = {r["end_status"] for r in pool}
    assert statuses == {"resolved", "escalated", "open"}
    first = pool[0]
    assert first["turns"]
    trace = first["turns"][0]["trace"]  # type: ignore[index]
    assert set(trace) >= {
        "aop_ref",
        "llm_calls",
        "tool_calls",
        "guardrails",
        "latency_ms",
        "status",
    }
    blob = str(pool)
    assert "@example.com" not in blob.replace("***@example.com", "")  # emails are masked


def test_slim_traces_drop_arguments_results_and_allow_decisions() -> None:
    trace = {
        "turn": 2,
        "aop_ref": "refund_request@3",
        "route": {"aop_id": "refund_request", "confidence": 0.9, "rationale": "long text"},
        "tool_calls": [
            {
                "name": "verify_customer",
                "ok": True,
                "args": {"zip": "[redacted]"},
                "result": {"x": 1},
            }
        ],
        "guardrails": [
            {"guardrail": "pii", "action": "allow", "reason": "ok"},
            {"guardrail": "refund_limit", "action": "escalate", "reason": "over"},
        ],
        "prompt_versions": {"agent": "agent@1"},
    }
    slim = slim_trace(trace)
    assert slim["route"] == {"aop_id": "refund_request"}
    assert slim["tool_calls"] == [{"name": "verify_customer", "ok": True, "args": {}}]
    assert slim["guardrails"] == [
        {"guardrail": "refund_limit", "action": "escalate", "reason": "over"}
    ]
    assert "prompt_versions" not in slim
