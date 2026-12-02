"""The rules engine against fixtures: each shipped rule fires (and stays quiet) as expected."""

from pathlib import Path

import pytest
import yaml

from baton.watchtower.rules import RulesError, evaluate, load_rules, parse_condition, parse_rules

CASES = yaml.safe_load((Path(__file__).with_name("rule_cases.yaml")).read_text(encoding="utf-8"))[
    "cases"
]
RULES = load_rules()


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_each_case_fires_exactly_the_expected_rules(case: dict[str, object]) -> None:
    record = case["record"]
    assert isinstance(record, dict)
    fired = sorted(r.id for r in evaluate(RULES, record))
    assert fired == sorted(case["fires"])  # type: ignore[arg-type]


def test_every_rule_is_covered_firing_and_not_firing() -> None:
    ids = {r.id for r in RULES}
    fired = {rule for case in CASES for rule in case["fires"]}
    assert ids == fired, f"rules without a firing case: {ids - fired}"
    for rule in RULES:
        quiet = [
            c
            for c in CASES
            if rule.id not in c["fires"]
            and any(cond.field in c["record"] for cond in rule.conditions)
        ]
        assert quiet, f"{rule.id} has no case where its fields are set and it stays quiet"


def test_evidence_names_the_values_that_fired() -> None:
    rule = next(r for r in RULES if r.id == "unhappy_but_resolved")
    record = {"status": "resolved", "rubric.sentiment_end": "negative", "rubric.tone": 5}
    assert rule.evidence(record) == {"rubric.sentiment_end": "negative", "status": "resolved"}


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("rubric.polcy_adherence < 3", "unknown field"),  # typo fails at load, not silently
        ("det.turns ~ 3", "can't parse"),
        ("__import__('os') == 1", "can't parse"),
        ("status", "can't parse"),
    ],
)
def test_bad_conditions_are_rejected(text: str, error: str) -> None:
    with pytest.raises(RulesError, match=error):
        parse_condition(text)


def test_values_are_typed() -> None:
    assert parse_condition("det.turns >= 4").value == 4.0
    assert parse_condition("det.repeated_customer == true").value is True
    assert parse_condition("status == 'resolved'").value == "resolved"
    assert parse_condition("channel == sms").value == "sms"


def test_type_mismatches_never_fire() -> None:
    cond = parse_condition("det.turns > 3")
    assert not cond.holds({"det.turns": "many"})
    assert not cond.holds({"det.turns": True})
    assert not cond.holds({})
    assert not parse_condition("det.tools_called contains x").holds({"det.tools_called": "x"})


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("rules: {}", "top-level `rules:` list"),
        ("rules:\n  - {id: a, severity: urgent, when: det.turns > 1, summary: s}", "severity"),
        (
            "rules:\n  - {id: a, severity: low, when: det.turns > 1, summary: s}\n"
            "  - {id: a, severity: low, when: det.turns > 2, summary: s}",
            "duplicate",
        ),
        (
            "rules:\n  - {id: a, severity: low, when: det.turnz > 1, summary: s}",
            "rule a: unknown field",
        ),
        ("rules:\n  - {id: a, severity: low, when: det.turns > 1, summary: s, extra: 1}", "extra"),
    ],
)
def test_bad_rule_files_are_rejected(text: str, error: str) -> None:
    with pytest.raises(RulesError, match=error):
        parse_rules(text)
