"""Flag rules (`rules.yaml`) and their evaluation.

A rule is a list of conditions joined by `and`, each `field op value`, e.g.
`rubric.sentiment_end == negative and status == resolved`. Conditions are parsed into data,
never evaluated as code, and every field is checked against the facts and rubric models when
the rules load, so a typo in `rules.yaml` stops the API at startup (and `baton-watchtower`
exits 2) instead of becoming a rule that silently never fires.

A condition on a field with no value (no rubric score yet, grounding not applicable) is false.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, ValidationError

from baton.db.models import FlagSeverity
from baton.watchtower.facts import ConversationFacts
from baton.watchtower.rubric import RubricScores

RULES_PATH = Path(__file__).with_name("rules.yaml")

Op = Literal["<", "<=", ">", ">=", "==", "!=", "contains"]
Value = float | bool | str
_CONDITION = re.compile(
    r"^\s*(?P<field>[a-z_][a-z0-9_.]*)\s*(?P<op><=|>=|==|!=|<|>|\bcontains\b)\s*(?P<value>.+?)\s*$"
)
_AND = re.compile(r"\s+and\s+")
_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")
_TOP_LEVEL = {"status", "channel"}
_KNOWN = (
    _TOP_LEVEL
    | {f"det.{name}" for name in ConversationFacts.model_fields}
    | {f"rubric.{name}" for name in RubricScores.model_fields if name != "reasons"}
)


class RulesError(ValueError):
    pass


@dataclass(frozen=True)
class Condition:
    field: str
    op: Op
    value: Value

    def __str__(self) -> str:
        value = self.value
        if isinstance(value, bool):
            shown = str(value).lower()
        elif isinstance(value, float) and value.is_integer():
            shown = str(int(value))
        else:
            shown = str(value)
        return f"{self.field} {self.op} {shown}"

    def holds(self, record: dict[str, object]) -> bool:
        actual = record.get(self.field)
        if actual is None:
            return False
        if self.op == "contains":
            return isinstance(actual, list) and self.value in actual
        if self.op in ("==", "!="):
            equal = actual == self.value
            return equal if self.op == "==" else not equal
        if not isinstance(actual, int | float) or isinstance(actual, bool):
            return False
        if not isinstance(self.value, int | float) or isinstance(self.value, bool):
            return False
        a, v = float(actual), float(self.value)
        return {"<": a < v, "<=": a <= v, ">": a > v, ">=": a >= v}[self.op]


class _RuleIn(BaseModel):
    model_config = {"extra": "forbid"}

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
    severity: FlagSeverity
    when: str = Field(min_length=1)
    summary: str = Field(min_length=1, max_length=300)


@dataclass(frozen=True)
class Rule:
    id: str
    severity: FlagSeverity
    summary: str
    conditions: tuple[Condition, ...]

    def fires(self, record: dict[str, object]) -> bool:
        return all(c.holds(record) for c in self.conditions)

    def evidence(self, record: dict[str, object]) -> dict[str, object]:
        return {c.field: record.get(c.field) for c in self.conditions}


def _value(raw: str) -> Value:
    raw = raw.strip()
    if raw in ("true", "false"):
        return raw == "true"
    if _NUMBER.match(raw):
        return float(raw)
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        return raw[1:-1]
    return raw


def parse_condition(text: str) -> Condition:
    match = _CONDITION.match(text)
    if not match:
        raise RulesError(f"can't parse condition {text!r} (expected: field op value)")
    field, op = match["field"], match["op"]
    if field not in _KNOWN:
        raise RulesError(f"unknown field {field!r} in {text!r}")
    return Condition(field=field, op=op, value=_value(match["value"]))  # type: ignore[arg-type]


def parse_rules(text: str) -> list[Rule]:
    try:
        raw = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise RulesError(f"rules file is not valid YAML: {exc}") from None
    items = raw.get("rules") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        raise RulesError("rules file needs a top-level `rules:` list")
    rules: list[Rule] = []
    for i, item in enumerate(items):
        try:
            rule = _RuleIn.model_validate(item)
        except ValidationError as exc:
            first = exc.errors()[0]
            raise RulesError(
                f"rule {i}: {'.'.join(map(str, first['loc']))}: {first['msg']}"
            ) from None
        if any(r.id == rule.id for r in rules):
            raise RulesError(f"duplicate rule id {rule.id!r}")
        try:
            conditions = tuple(parse_condition(c) for c in _AND.split(rule.when))
        except RulesError as exc:
            raise RulesError(f"rule {rule.id}: {exc}") from None
        rules.append(Rule(rule.id, rule.severity, rule.summary, conditions))
    return rules


def load_rules(path: Path = RULES_PATH) -> list[Rule]:
    return parse_rules(path.read_text(encoding="utf-8"))


def record_for(
    facts: ConversationFacts | None, rubric: RubricScores | None, status: str, channel: str
) -> dict[str, object]:
    """The flat `field -> value` view the rules read."""
    record: dict[str, object] = {"status": status, "channel": channel}
    if facts is not None:
        record.update({f"det.{k}": v for k, v in facts.model_dump().items()})
    if rubric is not None:
        record.update({f"rubric.{k}": v for k, v in rubric.model_dump().items() if k != "reasons"})
    return record


def evaluate(rules: list[Rule], record: dict[str, object]) -> list[Rule]:
    return [r for r in rules if r.fires(record)]
