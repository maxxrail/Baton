"""Prometheus metrics, served at `/metrics` (`baton.api.observability`).

Request metrics come from the HTTP middleware. Agent metrics (LLM latency and tokens, tool
calls and errors, escalations) are read off each finished turn's trace in `observe_turn`, so
they count exactly what the trace records and the runtime needs no extra bookkeeping.

Label values are always from small fixed sets (route templates, tool names, LLM purposes,
guardrail names), never ids or customer text, so cardinality stays bounded.
"""

from collections.abc import Mapping

from prometheus_client import Counter, Gauge, Histogram, disable_created_metrics

# No `*_created` series: they double the output and nothing reads them.
disable_created_metrics()  # type: ignore[no-untyped-call]

_LATENCY_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 15, 30, 60)

HTTP_REQUESTS = Counter("baton_http_requests_total", "HTTP requests", ["method", "route", "status"])
HTTP_LATENCY = Histogram(
    "baton_http_request_duration_seconds",
    "HTTP request latency",
    ["method", "route"],
    buckets=_LATENCY_BUCKETS,
)

TURNS = Counter("baton_agent_turns_total", "Agent turns", ["channel", "reply_source"])
TURN_LATENCY = Histogram(
    "baton_agent_turn_duration_seconds", "Agent turn latency", buckets=_LATENCY_BUCKETS
)
LLM_LATENCY = Histogram(
    "baton_llm_call_duration_seconds",
    "LLM call latency",
    ["purpose", "outcome"],
    buckets=_LATENCY_BUCKETS,
)
LLM_TOKENS = Counter("baton_llm_tokens_total", "LLM tokens", ["purpose", "direction"])
LLM_RETRIES = Counter("baton_llm_retries_total", "LLM calls retried", ["kind"])
LLM_FALLBACKS = Counter("baton_llm_fallbacks_total", "Calls moved to the fallback model")
LLM_UNAVAILABLE = Counter(
    "baton_llm_unavailable_total", "LLM calls given up on (outage)", ["cause"]
)
LLM_CIRCUIT_OPEN = Gauge("baton_llm_circuit_open", "1 while the LLM circuit breaker is open")

TOOL_CALLS = Counter("baton_tool_calls_total", "Store tool calls", ["tool", "outcome"])
TOOL_ERRORS = Counter("baton_tool_errors_total", "Store tool calls that failed", ["tool", "code"])
ESCALATIONS = Counter("baton_escalations_total", "Handoffs to a human", ["category"])
GUARDRAIL_BLOCKS = Counter(
    "baton_guardrail_decisions_total", "Guardrail decisions that weren't 'allow'", ["guardrail"]
)

RATE_LIMITED = Counter("baton_rate_limited_total", "Requests refused by a rate limit", ["scope"])
DEMO_LIMITS = Counter(
    "baton_demo_limits_total", "Turns answered with a demo limit message", ["limit"]
)
INJECTION_SUSPECTED = Counter(
    "baton_prompt_injection_suspected_total", "Customer messages flagged as prompt injection"
)
DAILY_TOKENS = Gauge("baton_daily_tokens", "Tokens used today (UTC) against the daily budget")


def _dicts(value: object) -> list[Mapping[str, object]]:
    return [v for v in value if isinstance(v, Mapping)] if isinstance(value, list) else []


def _num(value: object) -> float:
    return float(value) if isinstance(value, int | float) else 0.0


def observe_turn(trace: Mapping[str, object]) -> None:
    """Record one finished turn from its trace payload (`TurnTrace.model_dump()`)."""
    from baton.watchtower.facts import escalation_category  # avoids an import cycle

    TURNS.labels(str(trace.get("channel", "")), str(trace.get("reply_source", ""))).inc()
    TURN_LATENCY.observe(_num(trace.get("latency_ms")) / 1000)
    for call in _dicts(trace.get("llm_calls")):
        purpose = str(call.get("purpose", ""))
        outcome = "error" if call.get("error") else "ok"
        LLM_LATENCY.labels(purpose, outcome).observe(_num(call.get("latency_ms")) / 1000)
        LLM_TOKENS.labels(purpose, "input").inc(_num(call.get("input_tokens")))
        LLM_TOKENS.labels(purpose, "output").inc(_num(call.get("output_tokens")))
    for tool in _dicts(trace.get("tool_calls")):
        name = str(tool.get("name", ""))
        if tool.get("blocked_by"):
            TOOL_CALLS.labels(name, "blocked").inc()
        elif tool.get("ok"):
            TOOL_CALLS.labels(name, "ok").inc()
        else:
            TOOL_CALLS.labels(name, "error").inc()
            TOOL_ERRORS.labels(name, str(tool.get("error_code") or "unknown")).inc()
    for decision in _dicts(trace.get("guardrails")):
        if decision.get("action") != "allow":
            GUARDRAIL_BLOCKS.labels(str(decision.get("guardrail", ""))).inc()
    if trace.get("escalation_reason"):
        category = escalation_category(dict(trace))
        # `procedure:<aop>` is bounded by the number of AOPs; keep it.
        ESCALATIONS.labels(category).inc()
