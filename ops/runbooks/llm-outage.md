# Runbook: LLM outage

**Alerts:** `LLMCircuitOpen`, `LLMCallsFailing`.

**What customers see:** a new message gets "Sorry, I'm having trouble on my side right now, so
I've passed your conversation to a teammate". The conversation shows up in the console inbox as
escalated, with reason *the AI model was unavailable*. There are no 500s and no silent drops.

## What the system already does
1. Every model call has a timeout (`BATON_LLM_TIMEOUT_S`, default 60 s). Timeouts, connection
   errors, 429s and 5xx responses are retried with exponential backoff and jitter
   (`BATON_LLM_RETRIES`, default 2).
2. On an *overloaded* error (529 or 503), the next attempt goes straight to
   `BATON_FALLBACK_MODEL`, with no wait.
3. If `BATON_LLM_BREAKER_FAILURES` (default 5) calls in a row still fail, the circuit opens for
   `BATON_LLM_BREAKER_COOLDOWN_S` (default 30 s). While it's open, turns go straight to the
   apology and handoff instead of making each customer sit through timeouts. When the cooldown
   ends, one probe call is let through to test the model.

## Check
1. Find out whether the problem is ours or the provider's. Look at
   https://status.anthropic.com, then at the dashboard panel *LLM retries, fallbacks, give-ups*,
   which shows the error kind: `timeout`, `rate_limit`, `overloaded` or `server_error`.
2. If every failure is `rate_limit`, we're over our own API limits. Go to
   [cost-spike.md](cost-spike.md); the usual cause is a traffic spike or a loop.
3. Search the logs for the `llm_circuit_open`, `llm_unavailable` and `llm_fallback_model`
   events. They record the error kind, never message text.
4. Authentication errors and "credit balance" errors are not retried and don't open the
   breaker. Those turns get a generic apology. Fix the key or the billing, then redeploy.

## Act
- **Provider outage:** no code change is needed; the breaker recovers on its own. Staff the
  console inbox: every escalated conversation has a handoff summary, built without the model
  while it's down.
- **One model is overloaded:** in the platform's environment settings, set
  `BATON_FALLBACK_MODEL` to another model, or temporarily point `BATON_MODEL` at the fallback.
  Render restarts the service when environment settings change.
- **We hit our own rate limit:** lower `DAILY_TOKEN_BUDGET` or the per-IP rate limits until the
  spike passes.

## Afterwards
- Filter the inbox by escalation reason *the AI model was unavailable* and make sure each of
  those conversations got a human reply.
- Record how long the outage lasted and how many customers it reached (the number of
  escalations with that reason).
