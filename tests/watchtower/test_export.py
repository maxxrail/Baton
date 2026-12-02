"""Flag -> "export as simulation": the draft must pass `baton-sim validate`."""

from pathlib import Path

import pytest
import yaml
from sqlalchemy.orm import Session, sessionmaker

from baton.aop.models import AOPBundle
from baton.db.models import Conversation, Flag
from baton.sim.cli import main as baton_sim
from baton.sim.suite import load_suite
from baton.tools.registry import default_registry
from baton.watchtower.export import ExportError, scenario_for_flag, write_scenario
from baton.watchtower.facts import conversation_facts
from baton.watchtower.service import load
from tests.watchtower.support import conversation, tool, trace


def _flagged(
    sessions: sessionmaker[Session], rule: str, note: str | None, customer: str | None
) -> tuple[Flag, list[str], str | None, object]:
    cid = conversation(
        sessions,
        [
            ("customer", "My mugs NW-10002 arrived cracked, email ava.thompson@example.com"),
            ("agent", "Refunded $24."),
            ("customer", "zip is 98101, ok thanks"),
        ],
        [trace(1, tools=[tool("verify_customer"), tool("create_refund")], status="resolved")],
    )
    with sessions() as s:
        convo = s.get(Conversation, cid)
        assert convo is not None
        convo.customer_ref = customer
        flag = Flag(
            conversation_id=cid,
            rule_id=rule,
            severity="high",
            summary="The agent may have broken a procedure policy.",
            evidence={},
            status="confirmed",
            note=note,
        )
        s.add(flag)
        s.commit()
        s.refresh(flag)
        loaded = load(s, cid)
        assert loaded is not None
        facts = conversation_facts(loaded.convo, loaded.messages, loaded.traces)
        customer_msgs = [m.content for m in loaded.messages if m.role == "customer"]
        return flag, customer_msgs, convo.customer_ref, facts


def test_an_exported_flag_passes_baton_sim_validate(
    sessions: sessionmaker[Session],
    bundle: AOPBundle,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    flag, msgs, ref, facts = _flagged(
        sessions,
        "policy_violation",
        "Refunded a damaged item that also had an open return",
        "cus_0001",
    )
    scenario = scenario_for_flag(flag, msgs, ref, facts, bundle, default_registry())  # type: ignore[arg-type]
    out = tmp_path / "generated"
    path = write_scenario(scenario, flag, "sam", out)

    assert path.name == f"watchtower-flag-{flag.id}.yaml"
    assert baton_sim(["validate", "--suite", str(out)]) == 0
    assert "1 scenarios valid" in capsys.readouterr().out

    (loaded,) = load_suite(out)
    assert loaded.id == f"wt_policy_violation_{flag.id}"
    assert loaded.aop == "return_item"  # the conversation's procedure
    assert loaded.persona.fixture == "ava_inside_window"  # cus_0001 + NW-10002 mentioned
    assert loaded.persona.knows == {
        "email": "<seeded>",
        "zip": "<seeded>",
        "order_number": "<seeded>",
    }
    assert loaded.persona.opening is not None
    assert "ava.thompson@example.com" not in loaded.persona.opening  # redacted
    assert "98101" not in loaded.persona.goal  # a ZIP is a verification secret: masked
    assert "[zip]" in loaded.persona.goal
    assert "NW-10002" in loaded.persona.goal  # order numbers are kept
    assert "breaks a policy of the procedure it is following" in loaded.expect.must_not
    assert any("open return" in m for m in loaded.expect.must_not)  # the reviewer's note
    assert "watchtower" in loaded.tags
    header = path.read_text(encoding="utf-8").splitlines()[0]
    assert header.startswith(f"# DRAFT scenario exported from Watchtower flag {flag.id}")
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["scenarios"][0]["runs"] == 3


def test_an_unknown_customer_gets_no_fixture_and_still_validates(
    sessions: sessionmaker[Session], bundle: AOPBundle, tmp_path: Path
) -> None:
    flag, msgs, ref, facts = _flagged(sessions, "customer_repeated", None, None)
    scenario = scenario_for_flag(flag, msgs, ref, facts, bundle, default_registry())  # type: ignore[arg-type]
    assert scenario.persona.fixture is None
    assert scenario.persona.knows == {}
    assert "makes the customer repeat information they already gave" in scenario.expect.must_not
    # Without a note the rule's summary is the issue.
    assert any("broken a procedure policy" in m for m in scenario.expect.must_not)
    write_scenario(scenario, flag, "sam", tmp_path)
    assert baton_sim(["validate", "--suite", str(tmp_path)]) == 0


def test_a_conversation_without_customer_messages_cannot_be_exported(
    sessions: sessionmaker[Session], bundle: AOPBundle
) -> None:
    flag, _, ref, facts = _flagged(sessions, "tool_errors", None, None)
    with pytest.raises(ExportError, match="no customer messages"):
        scenario_for_flag(flag, [], ref, facts, bundle, default_registry())  # type: ignore[arg-type]
