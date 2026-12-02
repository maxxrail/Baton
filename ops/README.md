# ops/

Everything needed to run Baton in production. The step-by-step deploy guide is
[docs/DEPLOY.md](../docs/DEPLOY.md).

| File | What it is |
|---|---|
| [render.yaml](render.yaml) | Render Blueprint: the web service, the private mock store, managed Postgres, the nightly reset cron job, and the secrets |
| [prometheus.yml](prometheus.yml) | Prometheus scrape config for `GET /metrics` (authenticated with the bearer `METRICS_TOKEN`) |
| [alerts.yml](alerts.yml) | Alert rules; each one names its runbook |
| [dashboards/baton.json](dashboards/baton.json) | Grafana dashboard: requests, agent turns, LLM latency, tokens and retries, the circuit breaker, tool errors, escalations, guardrails, and the demo limits |
| [runbooks/llm-outage.md](runbooks/llm-outage.md) | The model is down or overloaded |
| [runbooks/bad-deploy.md](runbooks/bad-deploy.md) | Errors or escalations jump after a deploy |
| [runbooks/cost-spike.md](runbooks/cost-spike.md) | Token spend climbs |

## Metrics
`/metrics` exposes these series, all prefixed `baton_`:

- **HTTP:** `http_requests_total`, `http_request_duration_seconds`
- **Agent:** `agent_turns_total`, `agent_turn_duration_seconds`
- **LLM:** `llm_call_duration_seconds`, `llm_tokens_total`, `llm_retries_total`,
  `llm_fallbacks_total`, `llm_unavailable_total`, `llm_circuit_open`
- **Tools:** `tool_calls_total`, `tool_errors_total`
- **Outcomes:** `escalations_total`, `guardrail_decisions_total`
- **Limits:** `rate_limited_total`, `demo_limits_total`, `prompt_injection_suspected_total`,
  `daily_tokens`

Labels only take values from small fixed sets: route templates, tool names, LLM purposes and
guardrail names. They never contain ids or customer text.

## Traces
Baton emits OpenTelemetry spans for each request, agent turn, model call and tool call. To send
them to Honeycomb, Grafana Tempo or Jaeger, set `OTEL_TRACES_EXPORTER=otlp` along with the
standard `OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_EXPORTER_OTLP_HEADERS` variables.

Baton's own spans carry ids and names, never message text. Libraries add spans of their own:
FastAPI records request URLs, including the query string. So every exporter is wrapped to drop
query strings and redact emails, phone numbers and card numbers before a span leaves the
process.
