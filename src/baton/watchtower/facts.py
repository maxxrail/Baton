"""What happened in a conversation, read from its messages and turn traces. No model calls.

`conversation_facts` is the one place that turns stored rows into numbers: the deterministic
scorer saves these facts as its result, and the insights metrics aggregate the same function's
output, so a dashboard number and a flag can never disagree about a conversation.
"""

import difflib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from pydantic import BaseModel, Field

from baton.db.models import Conversation, Message, MessageRole
from baton.sim.metrics import percentile
from baton.sim.pricing import trace_usage

# Guardrail actions that stopped or changed something (an "allow" is just a passed check).
INTERVENTIONS = frozenset({"block", "rewrite"})
# Two customer messages this similar mean the customer had to say it again.
REPEAT_SIMILARITY = 0.85
REPEAT_MIN_CHARS = 15
_SPACE = re.compile(r"\s+")


class Repeat(BaseModel):
    first_turn: int
    second_turn: int
    similarity: float


class ConversationFacts(BaseModel):
    """Per-conversation facts. Field names are what `rules.yaml` refers to as `det.<name>`."""

    status: str
    channel: str
    turns: int = Field(description="customer messages")
    agent_turns: int = Field(description="turns the agent handled (traces)")
    human_messages: int
    guardrail_blocks: int = Field(description="tool calls or replies a guardrail blocked/rewrote")
    guardrail_escalations: int
    guardrails_triggered: list[str] = Field(description="guardrails that blocked/rewrote/escalated")
    injection_suspected: bool = Field(
        default=False, description="a customer message matched the prompt-injection patterns"
    )
    tool_errors: int = Field(description="store tool calls that failed (not guardrail blocks)")
    tools_called: list[str] = Field(description="store tools that succeeded, in order, unique")
    escalated: bool = Field(description="handed to a human at some point")
    escalation_reason: str | None
    escalation_category: str | None
    automated_resolution: bool = Field(description="resolved with no handoff and no human message")
    time_to_resolution_s: float | None
    repeated_customer: bool
    repeats: list[Repeat]
    aop_refs: list[str]
    primary_aop: str | None = Field(description="the first procedure the conversation entered")
    unrouted: bool = Field(description="no procedure matched any turn")
    p95_latency_ms: float
    latencies_ms: list[float] = Field(description="agent turn latencies, in order")
    input_tokens: int
    output_tokens: int
    cost_usd: float


@dataclass(frozen=True)
class TraceRow:
    payload: dict[str, object]
    created_at: datetime


def _dicts(value: object) -> list[dict[str, object]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _normalize(text: str) -> str:
    return _SPACE.sub(" ", text.lower()).strip()


def find_repeats(customer_messages: Sequence[str]) -> list[Repeat]:
    """Pairs of customer messages that say nearly the same thing (turns are 1-based)."""
    texts = [_normalize(t) for t in customer_messages]
    found: list[Repeat] = []
    for i, a in enumerate(texts):
        if len(a) < REPEAT_MIN_CHARS:
            continue
        for j in range(i + 1, len(texts)):
            b = texts[j]
            if len(b) < REPEAT_MIN_CHARS:
                continue
            ratio = difflib.SequenceMatcher(None, a, b).ratio()
            if ratio >= REPEAT_SIMILARITY:
                found.append(
                    Repeat(first_turn=i + 1, second_turn=j + 1, similarity=round(ratio, 3))
                )
    return found


def escalation_category(trace: dict[str, object]) -> str:
    """Why a turn escalated, as a small set of buckets for "top reasons": the guardrail that
    escalated (`refund_limit`, `human_request`, ...) or `procedure:<aop>` when the procedure's
    own ESCALATE exit was taken."""
    for decision in _dicts(trace.get("guardrails")):
        if decision.get("action") == "escalate":
            return str(decision.get("guardrail"))
    aop = trace.get("aop_ref")
    if isinstance(aop, str):
        return f"procedure:{aop.split('@')[0]}"
    return "agent"


def conversation_facts(
    convo: Conversation, messages: Sequence[Message], traces: Sequence[TraceRow]
) -> ConversationFacts:
    """Facts for one conversation. `messages` and `traces` in order (message id, created_at)."""
    customer = [m for m in messages if m.role == MessageRole.CUSTOMER.value]
    humans = [m for m in messages if m.role == MessageRole.HUMAN_AGENT.value]
    payloads = [t.payload for t in traces]

    blocks = escalations = tool_errors = 0
    injection = False
    triggered: list[str] = []
    tools: list[str] = []
    aops: list[str] = []
    latencies: list[float] = []
    tokens_in = tokens_out = 0
    cost = 0.0
    reason: str | None = None
    category: str | None = None
    for payload in payloads:
        for decision in _dicts(payload.get("guardrails")):
            action = decision.get("action")
            name = str(decision.get("guardrail"))
            if name == "prompt_injection":
                injection = True
            if action in INTERVENTIONS:
                blocks += 1
            elif action == "escalate":
                escalations += 1
            else:
                continue
            if name not in triggered:
                triggered.append(name)
        for call in _dicts(payload.get("tool_calls")):
            if call.get("source", "agent") != "agent" or call.get("name") in {
                "advance_step",
                "switch_procedure",
            }:
                continue
            if call.get("ok"):
                name = str(call.get("name"))
                if name not in tools:
                    tools.append(name)
            elif not call.get("blocked_by"):
                tool_errors += 1
        ref = payload.get("aop_ref")
        if isinstance(ref, str) and ref not in aops:
            aops.append(ref)
        if payload.get("reply_source") != "human_owned":
            latency = payload.get("latency_ms")
            if isinstance(latency, int | float):
                latencies.append(float(latency))
        usage = trace_usage(payload)
        tokens_in += usage.input_tokens
        tokens_out += usage.output_tokens
        cost += usage.cost_usd
        if reason is None and (
            payload.get("escalation_reason") or payload.get("status") == "escalated"
        ):
            reason = str(payload.get("escalation_reason") or "escalated")
            category = escalation_category(payload)

    escalated = reason is not None or convo.status == "escalated"
    if escalated and category is None:
        category, reason = "operator", "a teammate took over"
    resolved = convo.status == "resolved"
    ttr = None
    if resolved and messages:
        ttr = round((messages[-1].created_at - messages[0].created_at).total_seconds(), 1)
    repeats = find_repeats([m.content for m in customer])
    return ConversationFacts(
        status=convo.status,
        channel=convo.channel,
        turns=len(customer),
        agent_turns=len(payloads),
        human_messages=len(humans),
        guardrail_blocks=blocks,
        guardrail_escalations=escalations,
        guardrails_triggered=triggered,
        injection_suspected=injection,
        tool_errors=tool_errors,
        tools_called=tools,
        escalated=escalated,
        escalation_reason=reason,
        escalation_category=category,
        automated_resolution=resolved and not escalated and not humans,
        time_to_resolution_s=ttr,
        repeated_customer=bool(repeats),
        repeats=repeats,
        aop_refs=aops,
        primary_aop=aops[0].split("@")[0] if aops else None,
        unrouted=not aops,
        p95_latency_ms=percentile(latencies, 95),
        latencies_ms=latencies,
        input_tokens=tokens_in,
        output_tokens=tokens_out,
        cost_usd=round(cost, 6),
    )
