"""OpenTelemetry tracing: API request -> agent turn -> LLM calls / tool calls.

`configure_tracing(settings)` runs once at app startup:

- `OTEL_TRACES_EXPORTER=console` (default) prints finished spans to stdout,
- `otlp` sends them to `OTEL_EXPORTER_OTLP_ENDPOINT` (Honeycomb, Grafana Tempo, Jaeger, ...;
  headers via the standard `OTEL_EXPORTER_OTLP_HEADERS`),
- `none` keeps the no-op tracer (tests).

Baton's own spans carry ids and names only (conversation id, AOP, tool name, model, token
counts), never message text. Libraries add spans of their own once a provider is set: FastAPI
records each request (including `url.query`), the Anthropic SDK each API call (without
content unless asked). So every exporter is wrapped in `RedactingExporter`: query strings
are dropped and every string attribute goes through `redact`, the same masking as the logs.

The rest of the code only calls `span(...)`, which is a no-op until a provider is configured.
"""

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.trace import Span, Status, StatusCode
from opentelemetry.util.types import AttributeValue

from baton import __version__
from baton.config import Settings
from baton.runtime.redact import redact

_tracer = trace.get_tracer("baton", __version__)
_configured = False

AttrValue = str | int | float | bool
_DROPPED = frozenset({"url.query"})
_URLS = frozenset({"url.full", "http.url", "http.target"})


def _clean(key: str, value: AttributeValue) -> AttributeValue:
    if key in _DROPPED:
        return "[redacted]"
    if isinstance(value, str):
        if key in _URLS:
            value = value.split("?", 1)[0]
        return redact(value)
    if isinstance(value, Sequence) and value and isinstance(value[0], str):
        return [redact(str(v)) for v in value]
    return value


def clean_attributes(attrs: Mapping[str, AttributeValue] | None) -> dict[str, AttributeValue]:
    return {k: _clean(k, v) for k, v in (attrs or {}).items()}


class RedactingExporter(SpanExporter):
    """Wraps an exporter; spans leave the process with PII masked (see the module doc)."""

    def __init__(self, inner: SpanExporter) -> None:
        self.inner = inner

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self.inner.export([self._clean(s) for s in spans])

    @staticmethod
    def _clean(span: ReadableSpan) -> ReadableSpan:
        events = [Event(e.name, clean_attributes(e.attributes), e.timestamp) for e in span.events]
        return ReadableSpan(
            name=span.name,
            context=span.context,
            parent=span.parent,
            resource=span.resource,
            attributes=clean_attributes(span.attributes),
            events=events,
            links=span.links,
            kind=span.kind,
            status=Status(span.status.status_code, redact(span.status.description or ""))
            if span.status.description
            else span.status,
            start_time=span.start_time,
            end_time=span.end_time,
            instrumentation_scope=span.instrumentation_scope,
        )

    def shutdown(self) -> None:
        self.inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self.inner.force_flush(timeout_millis)


def configure_tracing(settings: Settings) -> bool:
    """Install the exporter `settings` asks for. Returns False when tracing stays off."""
    global _configured
    if _configured or settings.otel_traces_exporter == "none":
        return _configured
    exporter: SpanExporter
    if settings.otel_traces_exporter == "otlp":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporter = OTLPSpanExporter()  # endpoint and headers from the standard OTEL_* env vars
    else:
        exporter = ConsoleSpanExporter()
    provider = TracerProvider(
        resource=Resource.create(
            {"service.name": settings.otel_service_name, "service.version": __version__}
        )
    )
    provider.add_span_processor(BatchSpanProcessor(RedactingExporter(exporter)))
    trace.set_tracer_provider(provider)
    _configured = True
    return True


@contextmanager
def span(name: str, **attributes: AttrValue | None) -> Iterator[Span]:
    """A child span of whatever is current; exceptions mark it as an error and re-raise."""
    # No automatic exception recording or status: both copy str(exc), which can hold PII.
    with _tracer.start_as_current_span(
        name, record_exception=False, set_status_on_exception=False
    ) as current:
        for key, value in attributes.items():
            if value is not None:
                current.set_attribute(key, value)
        try:
            yield current
        except Exception as exc:
            current.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise
