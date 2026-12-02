# Baton architecture

This document covers how the pieces fit together, what happens during one customer message,
why the policies are enforced in code, what a trace records, and the trade-offs made along the
way.

## Components

| Component | Code | Responsibility |
|---|---|---|
| **API** | `src/baton/api/` | FastAPI app. Customer endpoints (conversations, the widget WebSocket), channel webhooks, operator endpoints (console, Watchtower, insights, simulations, admin), `/healthz`, `/readyz`, `/metrics`. In production it also serves the built web app (`api/web.py`). |
| **Auth** | `api/auth.py`, `api/passwords.py`, `api/admin.py` | Console users with argon2id passwords and the roles `admin` and `agent`. Sessions live in the database, so logging out revokes them; the cookie only carries a random token, and the database stores its hash. API keys with scopes (`email`, `ops`, `admin`) for machine callers. |
| **Limits** | `api/limits.py`, `runtime/budget.py` | Sliding-window rate limits per IP, per conversation and on failed logins; a cap on turns per conversation; a daily LLM token budget; a message length cap. |
| **Channels** | `src/baton/channels/` | Web, email and SMS adapters. Each one parses what arrives, formats what goes out, and delivers it. They all feed `ConversationService`, which runs the agent and publishes live events to the widget and the console. |
| **AOP compiler** | `src/baton/aop/` | Parses the Markdown procedures, validates them (10 diagnostic codes), and compiles each into a step graph. Every step gets a prompt, the tools it allows, and its transitions. A broken AOP stops startup. |
| **Router** | `aop/router.py` | An embedding pre-filter over AOP triggers, then an LLM classifier with structured output. The answer is checked in code. |
| **Agent runtime** | `src/baton/runtime/agent.py` | One message in, one guarded reply out (see the next section). Conversation state is stored as JSON on the conversation row, behind a turn lease. |
| **Guardrails** | `runtime/guardrails.py`, `knowledge/grounding.py` | Checks on every tool call, every refund and every reply, plus the grounding check on help-center answers. |
| **Tools** | `src/baton/tools/` | 13 typed Northwind tools over HTTP, each with a `side_effect` flag and a `requires_verification` flag. Customer-safe error codes. Idempotency keys on writes. |
| **Knowledge** | `src/baton/knowledge/` | Heading-aware chunking, incremental ingest, and hybrid BM25 + embedding retrieval with reciprocal-rank fusion. When two articles conflict, the newer policy ranks first. Citations. |
| **LLM layer** | `src/baton/llm/` | The `LLMClient` protocol; `AnthropicClient`; `ResilientLLM` (retries, fallback model, circuit breaker); `FakeLLM`; embedders. |
| **Simulations** | `src/baton/sim/` | A persona model plays the customer against the real runtime. Code checks the outcome, an LLM judge grades the behaviour, and the run produces pass^k, an HTML report and a CI gate. |
| **Watchtower** | `src/baton/watchtower/` | A background worker scores finished conversations, rules raise flags into a review queue, and topics are clustered. The insights API serves the dashboard. |
| **Observability** | `src/baton/observability/` | OpenTelemetry spans, with a redacting exporter; Prometheus metrics computed from turn traces. |
| **Mock store** | `src/mock_commerce/` | A separate FastAPI app standing in for a brand's commerce backend. It enforces business rules server-side and honours `Idempotency-Key`. |
| **Web** | `web/` | React: `/widget` (with a `widget.js` embed snippet), `/console`, and a demo store page. |

```mermaid
flowchart TB
  subgraph Browser
    Store[Demo store page<br/>widget.js iframe] --> Widget[/widget/]
    Console[/console/]
  end
  Widget -- WebSocket /ws/chat --> API
  Console -- cookie session, /ws/ops --> API
  Email[Email provider] -- API key --> API
  Twilio -- signed webhook --> API
  subgraph API process
    API[FastAPI] --> Svc[ConversationService]
    Svc --> Agent
    Agent --> Router
    Agent --> Guards[Guardrails]
    Agent --> KB[Knowledge + grounding]
    Agent --> Tools
    Worker[Watchtower worker] --> DB
    Agent --> DB
  end
  Agent --> Claude[(Anthropic API)]
  Tools --> Store2[(Mock store API)]
  DB[(Postgres)]
```

## One turn, end to end

Take a customer typing *"I want to return the mugs from NW-10002"* in the widget.

1. **Arrival.** The widget sends `{"type": "message", "text": ...}` over `/ws/chat/{id}`. The
   API checks the length cap and the rate limits (per IP and per conversation). Then
   `ConversationService.customer_message` registers the turn with the graceful-shutdown
   tracker and calls `Agent.handle_turn`.
2. **Lease and storage.** In one short transaction the agent takes the conversation's turn
   lease (a second turn gets `ConversationBusyError`), loads the state, and stores the
   customer's message. No transaction stays open while the model or the store is called.
3. **Pre-checks, before any model call.**
   - A message that looks like prompt injection is recorded on the trace, and the turn goes on.
   - The demo limits: past `MAX_TURNS_PER_CONVERSATION`, or with today's token budget used up,
     the customer gets a limit message and the model is never called.
   - Conversation-level guardrails: "talk to a human", or too many turns without progress,
     escalate straight away.
4. **Routing.** If no procedure is active, the router picks one, here `return_item`. The state
   records the AOP id and version and the current step.
5. **Tool loop** (at most 10 model calls and 6 store calls per turn).
   - **Prompt.** The system prompt is the brand voice, the rules, a state summary and the
     current step's compiled prompt. Only the tools that step allows are offered, plus
     `advance_step`, `switch_procedure` and `search_knowledge`.
   - **Tool calls.** Each one passes `check_tool_call`: the allow-list, the identity gate (no
     account tool before `verify_customer` succeeds) and scope (only the verified customer's
     orders). A refund also passes `check_refund`, which caps it at $100 and at the order's
     refundable balance and escalates anything larger. A blocked call goes back to the model as
     a tool error, with the guardrail's reason.
   - **Writes.** Side-effecting calls carry an `Idempotency-Key`, derived from the
     conversation, turn, tool and arguments, so a retried write is applied once.
   - **Steps.** `advance_step(target)` is checked against the compiled graph: the model can't
     jump to a step that has no edge from the current one.
6. **Reply checks.** The final text passes `check_reply`, which blocks unbacked refund claims,
   other customers' orders and unmasked PII, and caps the length. A blocked reply gets one
   rewrite, then a safe fallback. A help-center answer then passes the grounding judge:
   unsupported sentences are removed, or the whole reply becomes "I'm not sure", plus an offer
   of a teammate.
7. **Save.** In a second short transaction: the reply, the new state, the trace, and the lease
   released. Then the turn is counted in the Prometheus metrics and its tokens are added to
   today's budget.
8. **Delivery.** The service publishes the reply to the widget's socket and an update event to
   the console's inbox socket. Email and SMS replies go out through their senders.
9. **Later.** Once the conversation resolves, or goes quiet for 30 minutes, the Watchtower
   worker scores it, and any rule that fires puts it in the review queue.

**When the model is down,** `ResilientLLM` retries transient errors with backoff and moves to
the fallback model on overload. After repeated failures it opens its circuit breaker. The agent
turns the resulting `LLMUnavailableError` into an apology and a handoff to a human, with a
handoff summary built without the model. The customer never sees a 500, and the conversation is
never dropped.

## Why the guardrails live in code

A prompt is a request, not a control. Models follow instructions very well, but "very well"
isn't "always", and the failures that matter (refunding $500, reading someone else's order,
skipping identity verification) are exactly what a determined customer tries to talk the model
into. So every policy with a cost attached is enforced by the runtime or the store:

- **The model can only call what the current step allows.** Tools outside the allow-list
  aren't even offered, and a call to one anyway is blocked.
- **Identity is a state transition, not a claim.** `verified` becomes true only when
  `verify_customer` succeeds against the store. "I'm the account owner" changes nothing.
- **Money has hard ceilings.** Refunds over the auto limit, or over the order's balance, escalate
  no matter what the model writes in the reason. The store enforces the balance a second time.
- **Replies are checked after they're written.** "I've issued your refund" is blocked unless a
  refund succeeded this turn.
- **Every one of these has a test that tries to talk past it.** See
  `tests/runtime/test_agent_adversarial.py` and the scripted CI simulations, where the scripted
  model misbehaves on purpose.

The prompt still states the policies, so the model *usually* does the right thing and the
customer gets a good explanation. The code makes sure that *usually* is never a refund it
shouldn't have issued.

Prompt-injection detection (`runtime/injection.py`) is deliberately not a defence. It flags
suspicious messages for Watchtower review; the defence is that nothing a customer types can
change what the runtime allows.

## The trace schema

One row per agent turn in `traces`, written by `runtime/traces.py`. Payloads are redacted
before they're stored: emails, phone numbers and card numbers are masked, and `zip` and street
address fields are replaced.

| Field | Meaning |
|---|---|
| `conversation_id`, `turn`, `channel` | Which turn this is |
| `aop_ref`, `aop_source_hash`, `step_prompt_version` | The exact compiled procedure and step prompt (`return_item@3`) |
| `step_before`, `step_after` | Where in the procedure the turn started and ended |
| `prompt_versions` | `{agent, brand, router, handoff, ...}`: each prompt file's name and content hash |
| `route` | The router's decision: AOP, confidence, rationale, candidates |
| `llm_calls[]` | Per call: `purpose` (route, agent, rewrite, grounding, handoff), `model`, tokens, `latency_ms`, `stop_reason`, `error` |
| `tool_calls[]` | Per call: `name`, `args`, `ok`, `result`, `error_code`, `blocked_by` (the guardrail), `source`, `latency_ms` |
| `guardrails[]` | Every decision: `guardrail`, `action` (allow, block, rewrite or escalate), `reason`, `tool` |
| `knowledge_searches[]` | Query, whether the help center covered it, articles and chunk ids |
| `grounding[]` | Each grounding check: per-sentence verdicts and what was removed |
| `citations` | Article ids cited in the reply |
| `input_tokens`, `output_tokens`, `latency_ms` | Totals for the turn |
| `status`, `escalation_reason` | How the turn left the conversation |
| `reply_source` | `llm`, `rewrite`, `fallback`, `escalation`, `abstention`, `human_owned` or `limit` |
| `rejected_replies`, `error` | Drafts a guardrail blocked; an exception, redacted |

Traces answer "why did the agent say that?" in the console's trace panel. They're also what
everything downstream reads: the simulation checks grade from them, Watchtower's facts are
computed from them, and the Prometheus metrics are counted from them. A dashboard number, a
flag and a test therefore can't disagree about what happened.

## Trade-offs

| Decision | Why | Cost |
|---|---|---|
| **Procedures as Markdown compiled to a graph**, not code or a visual builder | Support teams can write and review them; the compiler catches dead ends and unknown tools before deploy | A small DSL to maintain |
| **The model moves through steps with `advance_step`**, checked against the graph | Flexible conversations without letting the model skip steps | One extra tool call per step |
| **A hashing embedder by default** | Tests and CI run offline and deterministically; retrieval is still good (recall@5 0.969) | Weaker on paraphrase than a real embedding model (Voyage is one env var away) |
| **SQLite for development, Postgres in production**, with only portable SQL | Zero setup on Windows; CI runs the whole suite on both | No Postgres-only features (no JSONB operators in app code) |
| **Conversation state as JSON on the row, plus a turn lease** | One read and one write per turn; easy to inspect | No per-field queries without loading the state |
| **Rate limits, circuit breaker and Watchtower worker in process memory** | No Redis for a single-instance demo | With several instances, limits multiply and each instance runs a worker. The fix: Redis behind the same interfaces, and one worker (documented in PROGRESS and DEPLOY) |
| **Sessions in the database, not signed cookies** | Logout and disabling a user take effect immediately | One indexed lookup per operator request |
| **An injection detector that flags but doesn't block** | False positives would refuse real customers; the real defences are structural | It can be evaded, which is acceptable because nothing depends on it |
| **One Docker image for the API, the mock store and the reset job** | One build, one thing to scan, identical code everywhere | The mock store's image carries the API's dependencies |
| **Render over Fly.io** | One Blueprint declares the web service, the private service, managed Postgres, the cron job and the prompted secrets | Less control over regions and machines; see [DEPLOY.md](DEPLOY.md) |
| **Watchtower scores at resolution or after 30 quiet minutes, not on every message** | A rubric call per message during a handoff would multiply the cost | Flags arrive minutes after a conversation ends, not instantly |
