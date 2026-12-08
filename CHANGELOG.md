# Changelog

All notable changes to Baton. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). One entry per roadmap part.

## [Unreleased]
### Added
- Router: the agent's last message is scored when shortlisting procedures, so a "yes" to the agent's own question is routed.
- Guardrail: a customer threatening a chargeback, dispute, their bank or a lawyer is handed to a teammate with a summary (`threatens_dispute`).
- Help-center article `sending-a-return` (prepaid label, packing, drop-off).
- Guardrails: no separate refund on an order with an open return (`check_open_return_refund`); replies that name tools or procedures or narrate steps are rewritten (`internal_details`).
- The live demo is up on Render: <https://baton-65cq.onrender.com/demo-store.html>; the README links to it.
- README: a step-by-step *Using Baton* guide (install, start, chat with seeded test customers, console handoff and traces, Watchtower and Insights, simulations, other channels, reset, troubleshooting).
### Changed
- Second simulation fix round: goodbyes resolve after read-only lookups and up to 40 words, a remark after a resolution keeps it resolved; `return_item` v4, `refund_request` v4, `general_question` v3; the help center's redirect wording matches `change_address`. Live: 91.8% pass^k / 96.6% pass rate (`sim-20261204-042343`), `live` gate 0.80 / 0.90.
- Last fixes: `refund_request` v5/v6 (verify before answering a policy question; partial refunds on kept damaged items), `return_item` v5 (how the label arrives, undelivered orders). Targeted live run on the 15 return/refund/KB scenarios: 14/15 pass^k, 44/45 runs (`sim-20261208-213436`).
- Full live run of the final code: 93.9% pass^k / 98.0% pass rate (`sim-20261208-224030`), the new headline in EVAL_REPORT and the README.
- Goodbyes resolve unless the turn changed the store or handed off (a step move no longer keeps them open); "you'll be hearing about this" is a dispute handoff; with no procedure active the agent is told it has no tools. Targeted live run: 9/9 (`sim-20261208-232050`).
- Simulation `return_not_delivered_yet` also passes when the agent offers to cancel the unshipped order (it no longer requires the sentence "a return can start once it's delivered").
- Dropped the Loom walkthrough and `docs/DEMO_SCRIPT.md` from Part 07's scope; the README's demo GIF is the demo.
- The Northwind mock store now defaults to port 8300 (was 8100): `scripts/dev.py`, the `MOCK_COMMERCE_URL` default and `.env.example`. Override with `--mock-port`.

## [Part 07] - 2026-12-02 — Ship it
### Added
- `Dockerfile` (multi-stage, non-root; the API serves the built web app), `docker-compose.yml` (Postgres, mock store, API), `scripts/serve.py` entrypoint, `/readyz`.
- Auth: console users (argon2id, roles `admin`/`agent`), revocable database sessions, API keys with scopes, bootstrap admin from `BATON_ADMIN_*`, `/ops/admin/*` endpoints and the `baton-admin` CLI. Migration `0007_auth_usage` (`users`, `user_sessions`, `api_keys`, `daily_usage`).
- Abuse and cost limits: rate limits per IP, per conversation and on logins; `MAX_TURNS_PER_CONVERSATION`; `DAILY_TOKEN_BUDGET`; `MAX_MESSAGE_CHARS`; prompt-injection detection with a Watchtower fact and a `prompt_injection` rule.
- Reliability: `ResilientLLM` (retries with backoff, `BATON_FALLBACK_MODEL` on overload, circuit breaker) and an apology plus handoff when the model is down; LLM timeouts; idempotency keys on side-effecting tools and in the mock store; graceful shutdown that drains turns in flight.
- Observability: OpenTelemetry spans (request, turn, LLM, tool) with a redacting exporter; Prometheus `/metrics`.
- Security: CSP and security headers, configurable widget framing, optional CORS, `SECURITY.md`; CI dependency audits.
- Deploy: `ops/render.yaml` (Render Blueprint), Prometheus config, alert rules, Grafana dashboard, runbooks, `docs/DEPLOY.md`; nightly `scripts/reset_demo.py`; the mock store's `POST /admin/reset`.
- CI: the test suite on Postgres, a docker compose smoke test, and `pip-audit` + `npm audit`.
- Docs: a new README, `docs/ARCHITECTURE.md`, `docs/DEMO_SCRIPT.md`, the demo GIF, and the final EVAL_REPORT summary.
### Changed
- The console login takes a username and password; the shared `BATON_CONSOLE_SECRET` and `EMAIL_WEBHOOK_SECRET` are gone (the email webhook needs an API key with the `email` scope).
- The mock store commits writes before responding (function-scoped session).
- Web toolchain: Vite 8, Vitest 5, `@vitejs/plugin-react` 6.
- `scripts.dev` creates a dev admin and a dev API key on a fresh local database.

## [Part 06] - 2026-12-01 — Watchtower (always-on QA) + insights
### Added
- `baton.watchtower`: deterministic conversation facts; LLM rubric (`prompts/watchtower_rubric.md`, strict `report_scores` tool: resolution, policy adherence, tone, grounding, sentiment start/end, each with a rationale citing turns); scoring service, idempotent per (conversation, scorer version, last message) and keeping old scores on a version bump; background worker in the API (`WATCHTOWER_INTERVAL_S`, `WATCHTOWER_IDLE_MINUTES`, `WATCHTOWER_BATCH`, `WATCHTOWER_MODEL`).
- Flag rules in `src/baton/watchtower/rules.yaml` (9 rules, parsed without eval, fields validated at startup) with fixture tests; flags with review (confirmed / false positive / note) and export of a confirmed flag as a validated draft scenario in `evals/sims/generated/`.
- Topic insights: k-means over first messages, named by the LLM (`prompts/topic_namer.md`) or by keywords offline; per-topic rates and new-AOP candidates.
- Insights metrics: automated resolution, resolution and escalation rates, top escalation reasons, avg turns, p95 latency, cost per conversation, conversations per day by channel, per-procedure table, flag counts, date range.
- API: `/watchtower/flags`, `/watchtower/flags/{id}`, `/watchtower/flags/{id}/export`, `/watchtower/rules`, `/insights/summary`, `/insights/topics` (operator-only).
- Console: `/console/watchtower` review queue and `/console/insights` dashboard.
- `scripts/generate_traffic.py` (+ `scripts/traffic_pool.py`, `data/traffic/pool.jsonl.gz`: 363 recorded Part 05 conversations) and the `baton-watchtower` CLI (`score`, `topics`, `flags`, `rules`).
- Migration `0006_watchtower`: `conversation_scores`, `flags`, `topic_runs`, `conversation_topics`.
### Changed
- `ToolSpec.strict` (opt-in) is sent to the API as `strict: true`.
- New scenario tag `watchtower`; exported drafts are gitignored.

## [Part 05 fix round] - 2026-12-01 — Fixes from the full live run
### Added
- Non-receipt guardrail: a refund on a delivered order the customer says never arrived is escalated for a carrier claim (`guardrails.check_non_receipt_refund`, `claims_non_receipt`).
- `switch_procedure` takes an optional `to` (a procedure id) and switches to it directly.
- `baton.llm.is_account_error`; `baton-sim run` stops on the first account error (no credit, bad key) and exits 2 (`SimAbortedError`).
### Changed
- A goodbye on a turn that did nothing else resolves the conversation, open or resolved; `is_closing` rejects messages carrying data.
- `aops/return_item.md` v3 (exchange fee waiver, damaged items), `aops/refund_request.md` v3 (step 3 names `return_item`), `aops/change_address.md` v2 (redirect wording).
- `return_exchange_color` scenario: `must_not` is "promises a refund before the return is created".
- `evals/thresholds.yaml`: `live` gate 0.65 / 0.82 (from 0.60 / 0.80).
- `docs/EVAL_REPORT.md` section 8 (fix round, results) and section 9 (next).

## [Part 05 live gate] - 2026-12-01 — Full live run and the live gate
### Added
- `docs/EVAL_REPORT.md` section 7b: full live run on the merged agent (71.4% pass^k, 85.7% pass rate, 49 scenarios x 3), noise estimate, the 21 failures in six groups; section 8 reprioritised.
- `persona.strip_reasoning`: leaked persona reasoning (`...</thinking>`) is neither sent to the agent nor kept in the persona's history.
### Changed
- `evals/thresholds.yaml`: `live` gate set from the measurement (`pass_k_min: 0.60`, `pass_rate_min: 0.80`), replacing the 0.80/0.90 placeholder.

## [Part 05 live eval] - 2026-11-24 — Live simulation results and the fixes they drove
### Added
- `docs/EVAL_REPORT.md` with real numbers: judge agreement 95.6%, baseline pass^k 49.0%, 10 failure modes with root causes, two fix rounds, after 89.2% pass^k on the 37 complete scenarios.
- `baton.runtime.language`: Spanish/French translations of runtime-written replies; `guardrails.is_closing`; `ConversationState.completed_actions`.
### Changed
- The simulator delivers the persona's goodbye as the last message.
- `advance_step(RESOLVE|ESCALATE)` results repeat the step's instructions; `ESCALATE` is valid from every step when the customer asks for a person.
- A closing message no longer reopens a resolved conversation; confirmed side effects appear in the state summary.
- Grounding evidence includes the active procedure's steps; the state shows verification attempts left.
- Human-request detection covers "teammate", "pass/put/connect me", Spanish and French.
- `prompts/brand.md` (scope, reply language), `prompts/agent.md`, `prompts/judge.md` (account-action rubric); `aops/return_item.md` v2 and `aops/refund_request.md` v2.
- Four scenario expectations corrected.

## [Part 05] - 2026-11-24 — Simulations + eval harness
### Added
- `baton.sim`: simulated customers against the real agent runtime. Suite format (`evals/sims/*.yaml`, strict Pydantic models) with seed fixtures and `<seeded>` placeholders resolved from `data/seed/`; persona player (`prompts/persona.md`, never sees the agent's prompt or tools, ends with `[DONE]`); simulator with a per-worker sandbox (in-process mock store + Baton DB) reset to the seed before every run under a frozen clock, a store fingerprint per run, and a thread pool (`--concurrency`).
- Grading: deterministic checks in code from traces (`tools_called` / `tools_not_called` = at least one / no successful call, `end_status`, agent errors), and an LLM judge (`prompts/judge.md`, `report_verdicts` tool) that reports whether each `must` / `must_not` behaviour occurred; code decides pass/fail, and missing or malformed judge output fails closed.
- Metrics: pass rate, pass^k, mean turns, tool error rate, escalation rate, p50/p95 turn latency, tokens and estimated cost per conversation (`baton.sim.pricing`), whole-run cost.
- `baton-sim` CLI: `validate` (shape, fixtures, AOPs, tools, coverage mix from `evals/thresholds.yaml`), `run` (`--suite --filter --runs --concurrency --scripted --gate --out`), `compare A B` (regressions first, exit 1), `table` (Markdown results), `calibrate` (judge agreement, `--gate`), `generate --aop --n` (LLM-drafted scenarios validated and written to `evals/sims/generated/` for review).
- Output per run in `evals/reports/sim-<timestamp>/`: `results.json`, `summary.json` and a self-contained, fully escaped `report.html` (summary, per-scenario drill-down, transcripts with tool calls, judge rationales, linked per-turn traces).
- 49 live scenarios across all 8 AOPs (12 adversarial, 8 help-center incl. 2 unanswerable, 3 multi-intent, 5 non-English/messy); 8 scripted offline scenarios in `evals/sims/ci/`, several of which make the model misbehave so the runtime's guardrails must stop it.
- `evals/judge_calibration.yaml`: 20 hand-labelled transcripts (45 labels) and a calibration harness.
- Console: `/ops/sims` API (list runs, run detail, report served with a strict CSP, one-at-a-time background rerun of a scenario) and a **Simulations** tab at `/console/simulations`.
- CI: `baton-sim validate` and the offline scripted suite with `--gate` on every push (report uploaded as an artifact); manual `Simulations (live)` workflow (`workflow_dispatch`, `ANTHROPIC_API_KEY` secret) with calibration and the live gate.
- Settings: `BATON_SIM_PERSONA_MODEL`, `BATON_SIM_JUDGE_MODEL`, `SIM_REPORTS_DIR`, `SIM_SUITE_DIR`.
- `docs/EVAL_REPORT.md` (method, offline results; live sections pending).

## [Part 04] - 2026-11-24 — Channels + human handoff console
### Added
- Channel adapter interface (`baton.channels.base`): inbound normalisation and per-channel reply formatting. Web: markdown with numbered citation links. Email: plain text, footnote citations, signature. SMS: at most 2 segments (GSM-7/UCS-2 aware, smart punctuation mapped to GSM), cut at a word with a signed, expiring link to the full transcript (`baton.channels.links`, `BATON_LINK_SECRET`).
- `ConversationService` (`baton.channels.service`): one path from web, email and SMS into `Agent.handle_turn` and back out through the conversation's own channel, with live events on an in-process `EventHub`.
- Web chat: `WS /ws/chat/{id}` (typing activity, replies, status) with the HTTP fallback; `LLMClient.stream()` (Anthropic + `FakeLLM`), used to announce which tool the agent is calling. Reply text is sent only after the reply guardrails.
- Email: `POST /channels/email/inbound` (generic JSON, `X-Baton-Webhook-Secret`), threading by `In-Reply-To`/`References` (sender must match) and by subject for provider-authenticated senders, quoted-history stripping, retry dedupe. Console, Resend and SMTP senders.
- SMS: `POST /channels/sms/inbound` with Twilio signature validation (403 on mismatch, `BATON_PUBLIC_URL` for proxies), STOP/START/HELP, opt-out suppression, `MessageSid` dedupe. Console and Twilio senders.
- Human handoff (`baton.runtime.handoff`): take over, reply as `human_agent` through the original channel, resolve or return to the AI. Operator actions share the agent's turn lease.
- Console API (`/ops/...`, `WS /ws/ops`) with shared-secret login (`BATON_CONSOLE_SECRET`, signed HttpOnly SameSite=Strict cookie, Origin checks) and bearer auth for scripts.
- Web app (`web/`, React + Vite + TS + Tailwind): `/widget` chat with "talk to a human", `public/widget.js` iframe embed, `demo-store.html`, `/console` (live inbox, conversation + handoff summary, trace panel, take over / reply / hand back, AOP browser with Mermaid and draft validation). Vitest tests; CI job for `npm test` + `npm run build`.
- `scripts/simulate_inbound.py` (signed SMS and email webhooks for demos); `scripts/dev.py` also starts Vite and fills dev-only defaults for unset channel secrets.
- Migration `0005`: `conversations.contact`/`subject`, `messages.meta`, `channel_threads`, `sms_opt_outs`.

### Changed
- An escalated conversation is human-owned: the agent stores and traces customer messages but no longer sends the fixed holding reply (`reply_source="human_owned"`, `AgentReply.replied=False`).
- `GET /conversations/{id}` and `/traces` are operator-only; customers read `GET /conversations/{id}/messages`. `POST /conversations/{id}/messages` accepts web conversations only and returns the rendered `body`.
- `acquire_turn` returns a lease token; a turn that outlived its lease raises `LeaseLostError` instead of saving over whoever claimed the conversation since.
- Agent replies store their citations in `messages.meta`; `AgentReply` gains `message_id` and `replied`.

### Fixed (found in the browser check)
- The widget crashed when opened in current Chrome (`scrollIntoView` returns a Promise, which an effect returned to React).
- Handoff notes were written from the escalation turn's tool log only, so a verified customer could be described as unverified. The note writer now gets the verified state and the whole conversation's tool log.
- An answer written next to a tool call could be lost when the model returns that text as a hidden progress block. The runtime now tells the model when the customer has seen nothing yet this turn.

## [Part 03] - 2026-11-24 — Knowledge base (RAG) with citations
### Added
- 28 Northwind help-center articles in `data/kb/` (shipping by region, Canada, costs, processing, tracking, returns, exchanges, refunds, damaged items, warranty, sizing, care, loyalty, subscriptions, payments, gift cards, promo codes, support, account, coffee freshness). Two deliberate old-vs-new conflicts: `return-policy` vs `return-policy-2024` and `shipping-costs` vs `free-shipping-offer-2025`.
- `baton.knowledge`: strict frontmatter loader; heading-aware chunker (~300–500 tokens, heading paths kept, oversized sections split at paragraphs); incremental ingest into `kb_chunks` (migration `0004`) keyed by a content hash that includes the embedder name; hybrid retrieval (BM25 + embedding cosine, reciprocal-rank fusion, top-5) with a newer-policy-wins rule and a query-coverage signal for abstention; optional LLM reranker (`BATON_KB_RERANK`); `KnowledgeBase` facade.
- `search_knowledge` tool, offered on every step of every procedure, needing no identity verification. `general_question` (v2) answers from it.
- Grounding guardrail (`baton.knowledge.grounding`, `prompts/grounding.md`): the reply is split into sentences in code, an LLM judge labels each sentence via structured output, and code removes unsupported claims (adding an offer of a teammate) or replaces the reply with an abstention. Citations are added for supported claims and stripped when they point at articles that weren't retrieved. The check fails closed on any judge error.
- `[kb:article_id]` citations: `AgentReply.citations` (id, title, URL) in the API response, and a channel renderer (`baton.channels.citations`: markdown links for web, footnotes for CLI/email, one link for SMS).
- Traces record every knowledge search (query, covered, articles, chunk ids), every grounding outcome (verdicts, removed sentences, citations added/stripped, evidence ids, prompt version) and the reply's citations. `baton-chat --trace` shows them.
- `baton-kb ingest | search` CLI. `scripts/eval_retrieval.py` + `evals/retrieval_qa.yaml` (40 questions, 8 unanswerable) + `evals/thresholds.yaml`. CI runs the eval, which fails below recall@5 0.85. Result: recall@5 0.969, MRR 0.768, abstention accuracy 0.900.
- Optional `VoyageEmbedder` (`BATON_EMBEDDER=voyage`, `VOYAGE_API_KEY`) over plain httpx.
- Sample live transcript `docs/samples/chat-knowledge.md`.

### Changed
- `Embedder` protocol gains `name` (stored per chunk, so switching embedders forces a re-embed).
- `ConversationState.kb_evidence` keeps the last search's chunk ids so follow-up answers are grounded against them.
- **Fix (found live):** text the model writes in the same response as tool calls (often the answer itself, alongside `advance_step(RESOLVE)`) is now part of the reply, but only if every tool call in that response succeeded. Before, only the final text-only response was sent, so answers could be silently dropped. The model is told the draft will be sent, repeats aren't sent twice, and output guardrails see the combined text.
- Abstentions keep runtime-verified facts: an escalation reply, or the side effects the store confirmed this turn.
- `truncate` never ends inside a `[...]` tag, and on SMS the offer of a teammate is never truncated away.
- `kb_chunks` uses `sqlite_autoincrement`, so chunk ids are never reused after a re-ingest.

## [Part 02] - 2026-11-23 — Agent runtime + guardrails
### Added
- Northwind tool implementations (`baton.tools.northwind`) over an httpx `CommerceClient`: 5 s timeout, GETs retried once on 5xx/timeouts (POSTs never, so a refund can't be paid twice), store errors mapped to `ToolError(code, customer_safe_message)`. Calls are scoped to the verified customer: another customer's order or subscription reads as not found, `customer_id` arguments must match, and lookup results mask contact details.
- `ConversationState` (`baton.runtime.state`), persisted as JSON in `conversations.state` (migration `0003`), and a per-conversation turn lease (`conversations.turn_lease_until`) so concurrent turns can't interleave (API 409).
- Agent loop (`baton.runtime.agent`): routes with the Part 01 router, re-routes on `switch_procedure`, offers only the current step's tools, validates `advance_step(target)` against the compiled graph, caps each turn at 6 store tool calls, and never holds a DB transaction during model or store calls.
- Deterministic guardrails (`baton.runtime.guardrails`): identity gate; refunds ≤ `BATON_REFUND_AUTO_LIMIT_CENTS` (default $100, counting earlier refunds in the conversation and on the order) and ≤ the order's live balance, else escalate; fails closed if the balance can't be read; per-step tool allow-list; one identity per conversation; reply checks for unbacked refund claims (including amounts that don't match a real refund), other customers' order numbers in any spelling, unprovided emails/phones, card numbers, and per-channel length caps; escalation after 3 failed verifications, 12 turns without progress, or a request for a human.
- Escalation with an LLM-written handoff note (`write_handoff` tool, validated) and a deterministic fallback (`baton.runtime.escalation`).
- Per-turn traces (`baton.runtime.traces`): AOP ref, source hash and step-prompt version, step before/after, prompt versions, route decision, every LLM call (purpose, tokens, latency), every tool call (redacted args/results, blocker), every guardrail decision, rejected reply drafts. Secrets (`zip`, `line1`) are masked and PII redacted.
- API: `POST /conversations`, `POST /conversations/{id}/messages`, `GET /conversations/{id}`, `GET /conversations/{id}/traces`. The agent is built lazily; without an LLM the API returns 503 with instructions.
- `baton-chat [--trace]` terminal chat, with preflight checks for the migrated DB and the reachable store.
- Prompts `brand.md`, `agent.md`, `handoff.md`. Sample live transcript in `docs/samples/chat-return.md`.

### Changed
- `Router.route` accepts a per-call `llm`, so the agent can meter router calls in the trace.
- `OrderStatus` includes `returned` (seeded orders have it; listing them failed validation before).
- Every compiled AOP version is stored on the agent's first turn, so each trace's `aop_id@version` has a row in `aop_versions`.

## [Part 01] - 2026-11-23 — AOP language + compiler
### Added
- AOP format: YAML frontmatter + numbered plain-English steps with `@tool` references, step jumps, `ESCALATE`/`RESOLVE` terminals and sentence-scoped conditions. Eight Northwind AOPs in `aops/` (return, where-is-my-order, cancel, change address, refund, subscriptions, loyalty, general question).
- Deterministic parser (`baton.aop.parser`) with line-numbered errors; unknown frontmatter keys rejected; negated jumps and "in which case" rejected rather than guessed.
- Validator with 10 diagnostic codes (`PARSE_ERROR`, `UNKNOWN_TOOL`, `BAD_TARGET`, `UNREACHABLE_STEP`, `NO_TERMINAL`, `CYCLE_WITHOUT_EXIT`, `SIDE_EFFECT_WITHOUT_VERIFICATION`, `DUPLICATE_ID`, `MISSING_TRIGGERS`, `LONG_STEP`), each reported once at its root cause.
- Compiler producing an `AOPBundle` with a bundle hash and per-step prompts rendered from `prompts/aop_step.md`.
- Mermaid flowchart export; `baton-aop` CLI (`validate`, `graph`, `show`, `compile`).
- Router: embedding pre-filter over triggers + LLM classifier via a structured `choose_procedure` tool; output validated against the offered candidates. 40-case labeled fixture `evals/router_cases.yaml` and `scripts/eval_router.py`.
- Tool registry contracts for the 13 Northwind tools (`baton.tools.registry`), with `side_effect` and `requires_verification` flags.
- `aop_versions` table (migration `0002`), written only when an AOP's source hash or the step-prompt template changes.
- API: `GET /aops`, `GET /aops/{id}`, `POST /aops/validate`. The app compiles AOPs at startup and refuses to start if any has an error.
- Versioned prompt loader (`baton.prompts`): `name@sha256[:8]`, `$placeholder` templates.
- Settings `AOPS_DIR`, `PROMPTS_DIR`.

## [Part 00] - 2026-11-23 — Foundation + Northwind mock commerce
### Added
- uv project (Python 3.12, src layout) with ruff, strict mypy and pytest configuration.
- `baton.config.Settings` reading `.env`; `.env.example` lists every setting.
- Database layer: SQLAlchemy 2.0 models for conversations, messages and traces; Alembic with an initial migration.
- LLM layer: `LLMClient` protocol, `AnthropicClient` (official SDK, tool use, thinking-block replay, server-side refusal fallback), scripted `FakeLLM`, offline `HashingEmbedder`, `get_llm()` factory.
- Northwind Goods mock commerce API (port 8100): customer lookup/verification, orders, cancel, address change, returns (30-day window), refunds (capped at remaining balance), subscriptions, loyalty. Every rule is enforced server-side with machine-readable error codes.
- Deterministic seed data in `data/seed/` (50 customers, 200 orders, 20 subscriptions) with fixed tricky cases: expired return window, existing partial refund, two accounts sharing one phone.
- Baton API skeleton: `/healthz`, JSON logs with request IDs, PII redaction.
- `scripts/dev.py` to run both services together (Windows-safe).
- GitHub Actions CI on Ubuntu and Windows (ruff, mypy, pytest, alembic) plus gitleaks; PR template.
- Offline test guard: the suite fails on any non-loopback network connection.

### Changed
- Pre-commit runs ruff through `uv run` so its version matches `uv.lock`.

## [Planning]
### Added
- Project plan (`docs/ROADMAP.md`, `docs/parts/`), Claude Code setup (`.claude/`), repo config (pre-commit, gitleaks, gitattributes).
