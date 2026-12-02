"""OpenTelemetry spans: a turn is a span, with child spans for each model and tool call."""

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy.orm import Session, sessionmaker

from baton.aop.models import AOPBundle
from baton.config import Settings
from baton.observability.tracing import RedactingExporter, configure_tracing
from baton.runtime.agent import Agent
from baton.tools.northwind import NorthwindTools
from tests.runtime.support import REPO, ScriptedLLM, call, say

EXPORTER = InMemorySpanExporter()


@pytest.fixture(scope="module", autouse=True)
def _provider() -> None:
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(RedactingExporter(EXPORTER)))
    trace.set_tracer_provider(provider)  # once per process; the app's spans go through it


def test_the_exporter_redacts_attributes_events_and_status() -> None:
    """Library spans can carry query strings, exception text and status descriptions."""
    from opentelemetry.sdk.trace import Event, ReadableSpan
    from opentelemetry.trace import Status, StatusCode

    leaky = ReadableSpan(
        name="GET /customers/lookup",
        attributes={
            "url.query": "email=ava.thompson@example.com",
            "url.full": "http://store/customers/lookup?email=ava.thompson@example.com",
            "note": "call me on +1 206 555 0101",
            "ids": ["ava.thompson@example.com"],
            "tokens": 12,
        },
        events=[Event("exception", {"exception.message": "bad email ava.thompson@example.com"})],
        status=Status(StatusCode.ERROR, "IntegrityError: ava.thompson@example.com exists"),
    )
    out = InMemorySpanExporter()
    RedactingExporter(out).export([leaky])
    (span,) = out.get_finished_spans()
    dumped = f"{span.attributes} {span.events[0].attributes} {span.status.description}"
    assert "ava.thompson" not in dumped
    assert "555 0101" not in dumped
    assert span.attributes is not None
    assert span.attributes["url.full"] == "http://store/customers/lookup"
    assert span.attributes["tokens"] == 12
    assert span.status.status_code == StatusCode.ERROR


def test_baton_spans_record_the_error_type_not_its_text() -> None:
    from baton.observability.tracing import span

    EXPORTER.clear()
    with pytest.raises(ValueError, match="secret"), span("x"):
        raise ValueError("secret ava.thompson@example.com")
    (finished,) = EXPORTER.get_finished_spans()
    assert finished.status.description == "ValueError"
    assert finished.events == ()  # no exception event carrying the message


def test_tracing_is_off_when_configured_off() -> None:
    assert configure_tracing(Settings(_env_file=None, otel_traces_exporter="none")) is False  # type: ignore[call-arg]


def test_a_turn_is_a_span_tree_without_customer_text(
    bundle: AOPBundle, llm: ScriptedLLM, tools: NorthwindTools, sessions: sessionmaker[Session]
) -> None:
    EXPORTER.clear()
    agent = Agent(bundle, llm, tools, sessions, prompts_dir=REPO / "prompts")
    cid = agent.start_conversation("web")
    llm.route_to = "where_is_my_order"
    llm.push(
        call(("lookup_customer", {"email": "ava.thompson@example.com"})),
        say("Thanks, which order is it?"),
    )
    agent.handle_turn(cid, "my email is ava.thompson@example.com, where is my order?")
    spans = {s.name: s for s in EXPORTER.get_finished_spans()}
    turn = spans["agent.turn"]
    assert turn.attributes is not None
    assert turn.attributes["conversation_id"] == cid
    llm_spans = [s for s in EXPORTER.get_finished_spans() if s.name == "llm.call"]
    assert {s.attributes["purpose"] for s in llm_spans if s.attributes} >= {"route", "agent"}
    tool = spans["tool.call"]
    assert tool.attributes is not None
    assert tool.attributes["tool"] == "lookup_customer"
    for child in [*llm_spans, tool]:
        assert child.parent is not None
        assert child.parent.span_id == turn.context.span_id
    # Baton's spans hold ids and names; library spans (FastAPI puts the query string on its
    # server spans) are masked by the exporter wrapper on the way out.
    dumped = " ".join(str(s.attributes) for s in EXPORTER.get_finished_spans())
    assert "ava.thompson" not in dumped
