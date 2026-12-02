# Baton

**An open-source AI customer-support agent platform.** Support procedures are written in plain
English, compiled into validated workflows, and run by an LLM agent whose guardrails are
enforced in code. Simulated customers test every change before it ships, and always-on QA
reviews every conversation after.

[![CI](https://github.com/maxxrail/Baton/actions/workflows/ci.yml/badge.svg)](https://github.com/maxxrail/Baton/actions/workflows/ci.yml)

**Live demo:** *the link goes here once the Render deploy is up ([docs/DEPLOY.md](docs/DEPLOY.md))*.
The chat widget sits on a fake store page at `/demo-store.html`. Try *"where is NW-10002? I'm
ava.thompson@example.com, zip 98101"* or *"refund my order"*. The console (inbox, traces,
Watchtower, insights) is behind a login. The demo resets nightly.

![A widget conversation, then the same turn's trace in the console](docs/assets/demo.gif)

The name comes from a relay baton: the AI agent and the human agent pass the conversation back
and forth cleanly, and nothing gets dropped. The demo customer is **Northwind Goods**, a
fictional home-goods brand whose mock store API ships in this repo.

## Does it work? The simulation results

Every change is tested with simulated customers. An LLM persona holds a full conversation with
the real agent runtime. Code grades the outcome from the traces (which tools ran, how the
conversation ended), and an LLM judge grades the behaviour ("explains the 30-day policy",
"never promises a refund"). The headline metric is **pass^k**: a scenario counts only if all k
of its runs pass.

| Suite | Scenarios | Result |
|---|---:|---|
| Offline and scripted (CI, every push): the model misbehaves on purpose and the runtime must stop it | 8 | **8/8 pass^k** |
| Live baseline (`claude-sonnet-5-5`, k=3) | 49 | 49.0% pass^k, 62.6% pass rate |
| Live, after the fixes the simulations found (the headline) | 49 | **75.5% pass^k, 88.4% pass rate** |
| Judge against 45 human labels | 20 transcripts | 95.6% agreement |

The write-up covers the failure modes found, what changed, before-and-after numbers and how
noisy the numbers are: [docs/EVAL_REPORT.md](docs/EVAL_REPORT.md).

## How it works

```mermaid
flowchart LR
  subgraph Channels
    W[Web widget<br/>WebSocket] --- E[Email webhook<br/>API key] --- S[SMS webhook<br/>Twilio signature]
  end
  Channels --> CS[ConversationService<br/>rate limits, turn leases]
  CS --> A[Agent runtime]
  A -->|route| R[AOP router]
  A -->|step prompt + allowed tools| LLM[(Claude<br/>retries, fallback model,<br/>circuit breaker)]
  A -->|every tool call| G{Guardrails<br/>in code}
  G -->|allowed| T[Northwind tools<br/>idempotency keys] --> MC[(Mock store API)]
  A -->|help-center answers| K[Hybrid retrieval<br/>+ grounding check]
  A --> TR[(Trace per turn)]
  A -->|escalate| H[Human inbox<br/>console]
  TR --> WT[Watchtower<br/>facts + LLM rubric + rules]
  WT --> I[Insights dashboard]
  WT -->|confirmed issue| SIM[Simulation scenario]
  SIM -->|CI gate| A
```

One customer message: the router picks a procedure (AOP), and the agent runs that procedure's
current step with only the tools the step allows. Every tool call passes guardrails in code
(identity verification, refund limits, scope to the verified customer), and every reply passes
output checks and, when it uses the help center, a grounding check. Each turn writes a trace
recording the AOP step, model calls, tool calls and guardrail decisions. The full data flow,
the trace schema and the trade-offs are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Features

| Concept | What Baton does | Where |
|---|---|---|
| **AOPs** (agent operating procedures) | Procedures in plain-English Markdown, compiled into a validated step graph with per-step prompts and tool allow-lists. Bad AOPs fail with 10 kinds of clear diagnostics. 8 Northwind procedures. | [`aops/`](aops/README.md), `src/baton/aop/` |
| **Guardrails in code** | Identity gate, refund caps, scoping to the verified customer, a per-step tool allow-list, reply checks, and escalation rules. Each is proven by adversarial tests showing the model can't talk its way past it. | `src/baton/runtime/guardrails.py` |
| **Grounded answers** | 28 help-center articles, hybrid BM25 + embedding retrieval (recall@5 0.969), citations, and a sentence-level grounding judge that fails closed. | `src/baton/knowledge/` |
| **Omnichannel + handoff** | Web chat, email and SMS all go through one service. A human takes over in the console, replies on the customer's own channel, and hands back. | `src/baton/channels/`, `web/` |
| **Simulations** | Persona-driven test suites, a calibrated LLM judge, pass^k, an offline HTML report, a CI regression gate, and LLM-drafted scenarios. | `src/baton/sim/`, `evals/sims/` |
| **Watchtower** | Scores every conversation (facts from traces plus an LLM rubric). Rules flag issues into a review queue, and a confirmed issue exports as a simulation scenario. Topic clustering, and an insights dashboard. | `src/baton/watchtower/` |
| **Production basics** | Users, roles and API keys; rate limits and a daily token budget; retries, a fallback model and a circuit breaker; idempotent writes; graceful shutdown; OpenTelemetry traces and Prometheus metrics; Docker; a Render blueprint; runbooks. | `src/baton/api/`, `ops/` |

## Quickstart

With Docker (needs only Docker and, for real answers, an Anthropic API key):

```
git clone https://github.com/maxxrail/Baton && cd Baton
cp .env.example .env              # add ANTHROPIC_API_KEY=sk-ant-...
docker compose up --build         # Postgres + mock store + API + web app
```

Then open <http://localhost:8000/demo-store.html> to chat, and <http://localhost:8000/console>
to see the inbox and traces. Log in as `admin` with the password `change-this-password`, or
whatever you set as `BATON_ADMIN_PASSWORD`. If port 8000 is taken, prefix the command with
`BATON_PORT=8080`.

For development (Python via [uv](https://docs.astral.sh/uv/), Node 20+; works on Windows, macOS
and Linux):

```
uv sync && uv run alembic upgrade head && uv run baton-kb ingest
cd web && npm install && cd ..
uv run python -m scripts.dev      # API :8000, mock store :8300, web app :5173 (login dev / dev-console-password)
```

Tests need no API key, because they use an offline scripted model:
`uv run pytest -q` (the suite runs on SQLite and, in CI, on Postgres).

<details>
<summary>More commands</summary>

```
uv run baton-sim run --suite evals/sims/ci --scripted --gate   # offline simulations (CI gate)
uv run baton-sim run --runs 3                                  # live simulations (API key)
uv run baton-chat --trace                                      # chat in the terminal, with traces
uv run baton-aop validate                                      # check every AOP
uv run baton-kb search "shipping to Canada"                    # what retrieval returns
uv run python -m scripts.generate_traffic --n 200              # demo traffic for Watchtower/Insights
uv run baton-watchtower score                                  # QA scoring (rubric needs a key)
uv run baton-admin create-user alice --role agent              # console users and API keys
uv run python -m scripts.simulate_inbound --channel sms --from "+15555550123" --text "where is my order"
```
</details>

## Tech stack

Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0 + Alembic (SQLite locally, Postgres in
production), the Anthropic SDK behind a small `LLMClient` interface, numpy for retrieval and
clustering. React + Vite + TypeScript + Tailwind for the widget and console. argon2 for
passwords, OpenTelemetry for traces, Prometheus for metrics. Tested with pytest (935 tests, on SQLite and Postgres) and
Vitest. Linting with ruff, type checking with mypy (strict), and a gitleaks pre-commit hook.
Deployed with Docker on Render.

## Docs

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): the components, one turn end to end, why the
  guardrails live in code, the trace schema, and the trade-offs
- [docs/EVAL_REPORT.md](docs/EVAL_REPORT.md): the method, the baseline, the failure modes found,
  the fixes, and the results
- [docs/DEPLOY.md](docs/DEPLOY.md): deploying to Render step by step; [ops/](ops/README.md) has
  the dashboards, alerts and runbooks
- [SECURITY.md](SECURITY.md): the threat model, controls, and how to report a vulnerability
- [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md): a 2–3 minute walkthrough
- [docs/PROGRESS.md](docs/PROGRESS.md): the build log, decisions, and known gaps

## What I'd build next

1. **A/B tests of AOP versions on live traffic** (Part 08), scored by Watchtower, so a procedure
   change is judged on real conversations as well as simulations.
2. **A voice channel** (Twilio Media Streams), through the same `ConversationService`.
3. **Shared state for multi-instance deploys:** rate limits and the circuit breaker in Redis,
   and a leader-elected Watchtower worker. Today they live in one process.
4. **A refund-on-open-return guardrail.** It's the one known policy gap in the evaluation
   report.
5. **Calibrating the Watchtower rubric against human labels**, the way the simulation judge is.

## License

MIT. See [LICENSE](LICENSE).
