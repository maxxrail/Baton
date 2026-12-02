"""Build conversations (messages + turn traces) directly in a test database."""

from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session, sessionmaker

from baton.db.models import Conversation, Message, Trace
from baton.llm import LLMResponse, ToolCall, Usage

T0 = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)


def trace(
    turn: int,
    *,
    aop: str | None = "return_item@3",
    tools: list[dict[str, object]] | None = None,
    guardrails: list[dict[str, object]] | None = None,
    status: str = "open",
    escalation_reason: str | None = None,
    latency_ms: float = 1000.0,
    citations: list[str] | None = None,
    tokens: tuple[int, int] = (1000, 100),
) -> dict[str, object]:
    return {
        "turn": turn,
        "aop_ref": aop,
        "tool_calls": tools or [],
        "guardrails": guardrails or [],
        "status": status,
        "escalation_reason": escalation_reason,
        "latency_ms": latency_ms,
        "citations": citations or [],
        "llm_calls": [
            {
                "purpose": "agent",
                "model": "claude-sonnet-5-5",
                "input_tokens": tokens[0],
                "output_tokens": tokens[1],
            }
        ],
        "reply_source": "llm",
    }


def tool(name: str, ok: bool = True, blocked_by: str | None = None) -> dict[str, object]:
    return {"name": name, "args": {}, "ok": ok, "blocked_by": blocked_by, "source": "agent"}


def conversation(
    sessions: sessionmaker[Session],
    exchange: list[tuple[str, str]],
    traces: list[dict[str, object]],
    *,
    status: str = "resolved",
    channel: str = "web",
    start: datetime = T0,
    gap: timedelta = timedelta(minutes=1),
) -> str:
    """`exchange` is [(role, text), ...]; message i is created at start + i * gap."""
    with sessions() as session:
        end = start + gap * max(len(exchange) - 1, 0)
        convo = Conversation(channel=channel, status=status, created_at=start, updated_at=end)
        session.add(convo)
        session.flush()
        for i, (role, text) in enumerate(exchange):
            session.add(
                Message(
                    conversation_id=convo.id, role=role, content=text, created_at=start + gap * i
                )
            )
        for i, payload in enumerate(traces):
            session.add(
                Trace(
                    conversation_id=convo.id, payload=payload, created_at=start + gap * (2 * i + 1)
                )
            )
        session.commit()
        return convo.id


def rubric_call(
    *,
    resolution: str = "resolved",
    policy: int = 5,
    tone: int = 5,
    grounding: int | None = None,
    start: str = "neutral",
    end: str = "positive",
) -> LLMResponse:
    def why(turns: list[int]) -> dict[str, object]:
        return {"rationale": f"turn {turns[0]}: as expected.", "turns": turns}

    scores = {
        "resolution": {"value": resolution, **why([2])},
        "policy_adherence": {"score": policy, **why([1])},
        "tone": {"score": tone, **why([1])},
        "grounding": {"applicable": grounding is not None, "score": grounding, **why([1])},
        "sentiment_start": {"value": start, **why([1])},
        "sentiment_end": {"value": end, **why([2])},
    }
    return LLMResponse(
        tool_calls=[ToolCall(id="r", name="report_scores", input=scores)],
        usage=Usage(input_tokens=900, output_tokens=200),
        stop_reason="tool_use",
        model="fake",
    )
