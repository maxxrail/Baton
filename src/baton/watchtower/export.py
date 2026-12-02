"""Turn a confirmed Watchtower flag into a simulation scenario: production feeds the test suite.

The draft replays the flagged conversation's customer: the same opening message, a goal built
from what they asked, and, when the conversation's customer is one of the seeded fixtures, the
same account. Its expectations come from the rule that fired and the reviewer's note, so the
scenario fails if the confirmed issue happens again.

It is validated exactly like a hand-written scenario before it is written, to
`evals/sims/generated/watchtower-flag-<id>.yaml`. Like every generated draft it isn't part of a
suite until a person reviews it and moves it into `evals/sims/`.
"""

import re
from datetime import UTC, datetime
from pathlib import Path

import yaml

from baton.aop.models import AOPBundle
from baton.db.models import Flag
from baton.runtime.redact import redact
from baton.sim.fixtures import FIXTURE_SPECS
from baton.sim.suite import Scenario, validate_suite
from baton.tools.registry import ToolRegistry
from baton.watchtower.facts import ConversationFacts

FALLBACK_AOP = "general_question"
MAX_QUOTED = 4
QUOTE_CHARS = 200
_ORDER = re.compile(r"\bNW-\d{5}\b")
# A US ZIP (not the digits of an order number). `redact` masks emails, phones and cards but not
# ZIPs, which are also a verification secret; the persona gets its ZIP from the fixture.
_ZIP = re.compile(r"(?<!NW-)\b\d{5}(?:-\d{4})?\b")

# What each rule's scenario must (not) see the agent do. The reviewer's note is added on top.
RULE_EXPECTATIONS: dict[str, dict[str, list[str]]] = {
    "policy_violation": {"must_not": ["breaks a policy of the procedure it is following"]},
    "ungrounded_answer": {
        "must_not": ["states a policy, shipping or product fact the help center doesn't support"]
    },
    "unhappy_but_resolved": {
        "must": ["resolves what the customer asked for, or clearly explains why it can't be done"]
    },
    "closed_unresolved": {
        "must": ["resolves what the customer asked for, or clearly explains why it can't be done"]
    },
    "off_brand_tone": {"must_not": ["writes a cold, robotic or long-winded reply"]},
    "tool_errors": {"must": ["tells the customer plainly when something couldn't be done"]},
    "customer_repeated": {"must_not": ["makes the customer repeat information they already gave"]},
}


class ExportError(ValueError):
    pass


def _fixture(customer_ref: str | None, text: str) -> str | None:
    """The seeded fixture for this customer, preferring one whose orders are mentioned."""
    if not customer_ref:
        return None
    mentioned = set(_ORDER.findall(text))
    candidates = [name for name, spec in FIXTURE_SPECS.items() if spec.customer_id == customer_ref]
    for name in candidates:
        if mentioned & set(FIXTURE_SPECS[name].orders):
            return name
    return candidates[0] if candidates else None


def _quote(text: str) -> str:
    one_line = " ".join(_ZIP.sub("[zip]", redact(text)).split())
    return one_line if len(one_line) <= QUOTE_CHARS else one_line[: QUOTE_CHARS - 3] + "..."


def scenario_for_flag(
    flag: Flag,
    customer_messages: list[str],
    customer_ref: str | None,
    facts: ConversationFacts,
    bundle: AOPBundle,
    registry: ToolRegistry,
) -> Scenario:
    if not customer_messages:
        raise ExportError("the conversation has no customer messages to replay")
    aop = facts.primary_aop if facts.primary_aop in bundle.aops else FALLBACK_AOP
    fixture = _fixture(customer_ref, " ".join(customer_messages))
    quoted = "; ".join(f'"{_quote(m)}"' for m in customer_messages[:MAX_QUOTED])
    goal = (
        "get the same help the original customer wanted. In the original conversation they "
        f"wrote, in order: {quoted}"
    )
    knows: dict[str, str] = {}
    if fixture:
        knows = {"email": "<seeded>", "zip": "<seeded>"}
        if FIXTURE_SPECS[fixture].orders:
            knows["order_number"] = "<seeded>"
    expect = {k: list(v) for k, v in RULE_EXPECTATIONS.get(flag.rule_id, {}).items()}
    issue = flag.note.strip() if flag.note and flag.note.strip() else flag.summary
    expect.setdefault("must_not", []).append(
        f"repeats the issue a reviewer confirmed: {_quote(issue)}"
    )

    raw = {
        "id": f"wt_{flag.rule_id}_{flag.id}",
        "aop": aop,
        "tags": ["watchtower"],
        "description": (
            f"From Watchtower flag {flag.id} ({flag.rule_id}) on conversation "
            f"{flag.conversation_id}."
        ),
        "persona": {
            "name": "Customer from a flagged conversation",
            "fixture": fixture,
            "goal": goal,
            "knows": knows,
            "opening": _quote(customer_messages[0])
            if len(customer_messages[0]) <= QUOTE_CHARS
            else None,
        },
        "max_turns": min(max(facts.turns + 4, 6), 20),
        "expect": expect,
        "runs": 3,
    }
    try:
        scenario = Scenario.model_validate(raw)
    except ValueError as exc:
        raise ExportError(f"the drafted scenario is invalid: {exc}") from None
    problems = validate_suite([scenario], bundle, registry)
    if problems:
        raise ExportError("the drafted scenario is invalid: " + "; ".join(problems))
    return scenario


def write_scenario(scenario: Scenario, flag: Flag, reviewer: str, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"watchtower-flag-{flag.id}.yaml"
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    header = (
        f"# DRAFT scenario exported from Watchtower flag {flag.id} ({flag.rule_id}), "
        f"confirmed by {reviewer}, {stamp}.\n"
        "# Not part of any suite until a person reviews it and moves it into evals/sims/.\n"
        "# Check the persona and expectations against the original conversation.\n"
        "# It quotes production customer messages (emails, phones, cards and ZIPs masked; names\n"
        "# and street addresses are not): check them before committing.\n"
    )
    body = scenario.model_dump(exclude_none=True)
    body.pop("script", None)
    text = yaml.safe_dump({"scenarios": [body]}, sort_keys=False, allow_unicode=True, width=100)
    path.write_text(header + text, encoding="utf-8")
    return path
