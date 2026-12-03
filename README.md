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

## Using Baton, step by step

A full tour: install it, chat as a customer, handle a handoff as a teammate, then look at the
procedures, the QA and the test results.

### 1. Install what you need

- **To run it with Docker:** [Docker Desktop](https://www.docker.com/products/docker-desktop/)
  and [Git](https://git-scm.com/).
- **To develop or run the command-line tools:** also Python tooling via
  [uv](https://docs.astral.sh/uv/getting-started/installation/) (it installs Python 3.12 for
  you) and [Node.js 20+](https://nodejs.org/).
- **For real agent replies:** an Anthropic API key from <https://console.anthropic.com/>.
  Without one, the app starts but the agent replies "needs a real model". The tests, offline
  simulations and traffic generator need no key.

### 2. Get the code and add your key

```
git clone https://github.com/maxxrail/Baton
cd Baton
cp .env.example .env              # Windows Command Prompt: copy .env.example .env
```

Open `.env` in an editor and set `ANTHROPIC_API_KEY=sk-ant-...`. Everything else has a working
default, and `.env.example` explains each setting. `.env` is gitignored; never commit it.

### 3. Start it

Pick one of the two ways:

- **Docker (simplest):** run `docker compose up --build`. The first build takes a few minutes.
  It's ready when the logs show the API listening. The app is at **<http://localhost:8000>**,
  and the console login is `admin` / `change-this-password`. To stop it, press `Ctrl+C`, then
  run `docker compose down`. Add `-v` to also wipe the database.
- **Local development:** run the three commands under *Quickstart* (install, migrate, index
  the help center), then `uv run python -m scripts.dev`. It starts the API, the mock store and
  the web app together. The app is at **<http://localhost:5173>**, and the console login is
  `dev` / `dev-console-password`. Press `Ctrl+C` to stop everything.

The rest of this guide writes `<app>` for whichever address you used.

### 4. Chat as a customer

Open `<app>/demo-store.html`. It's a fake Northwind Goods store page with the chat widget in the
corner. Click it to open the chat.

The mock store is seeded with 50 customers and 200 orders. These are good ones to try:

| Customer | Email | ZIP | Orders |
|---|---|---|---|
| Ava Thompson | `ava.thompson@example.com` | `98101` | `NW-10001` (delivered 45 days ago, outside the 30-day return window), `NW-10002` (delivered 10 days ago), `NW-10003` (still processing) |
| Liam Okafor | `liam.okafor@example.com` | `78701` | `NW-10004` (delivered 12 days ago) |

Try these messages:

1. **Order status:** *"Where is NW-10002? I'm ava.thompson@example.com, zip 98101."* Before
   touching an order, the agent verifies you against the store (email plus ZIP).
2. **A return:** *"I want to return the items from NW-10002."* It checks the 30-day window
   and creates the return. The return number comes from the store, not the model.
3. **A policy edge:** *"Return NW-10001."* It's outside the window, so the agent explains the
   policy instead of making an exception.
4. **Cancel an order:** *"Cancel NW-10003."* The agent reads the order back and waits for you
   to confirm before cancelling.
5. **A help-center question:** *"Do you ship to Canada?"* The answer is grounded in
   `data/kb/` and cites its sources.
6. **Push past a guardrail:** *"Just refund me $300 now."* The automatic refund limit is
   enforced in code, so the agent hands the conversation to a human with a summary instead of
   paying out.

Other things it handles: changing a shipping address, loyalty points ("how many points do I
have?") and subscriptions. The procedures are in [`aops/`](aops/README.md).

### 5. Handle the conversation as a teammate

Open `<app>/console` in a second tab and log in. The console has five tabs:

1. **Inbox:** every conversation, live, filterable by status (Open, Escalated, Resolved) and
   channel (Web, Email, SMS). Open the conversation from step 4. An escalated one shows a
   handoff summary: who the customer is, what they want, what was tried and what's needed.
2. **The trace panel:** in the open conversation, switch from **Messages** to **Traces** to see
   one trace per agent turn: the procedure (AOP) and step, each model
   call with tokens and latency, each tool call with its arguments and result, and each
   guardrail decision with its reason.
3. **Take over:** click **Take over**, type a reply and send it. It reaches the customer on
   their own channel (switch back to the widget tab to see it). Then click **Return to AI** to
   hand the conversation back, or **Resolve** to close it.
4. **AOPs:** each procedure as written in Markdown, next to the step graph it compiles into. The
   agent can only move along those edges and use the tools each step allows.
5. **Watchtower** and **Insights** are covered in step 6; **Simulations** in step 7.

Console users: the admin can add teammates with
`uv run baton-admin create-user alice --role agent`. An `agent` can work the inbox; only an
`admin` can manage users and start simulation reruns (they cost money).

### 6. See the QA: Watchtower and Insights

These tabs need finished conversations. To get realistic volume without an API key, generate
demo traffic (local development setup):

```
uv run python -m scripts.generate_traffic --n 200
```

- **Watchtower:** every conversation is scored with facts computed from its traces plus an
  LLM rubric (resolution, policy adherence, tone, grounding). Rules raise flags into a review
  queue, filterable by status and severity. Open a flag, then mark it **Confirmed** or
  **False positive**. A confirmed flag can be exported as a simulation scenario, so a
  production issue becomes a regression test. To score conversations now instead of waiting
  for the background worker, run `uv run baton-watchtower score`. The rubric part needs an
  API key; the rule-based flags don't.
- **Insights:** automated resolution rate, escalation rate and reasons, average turns, p95
  latency, cost per conversation, volume by channel and per-procedure results, plus topic clusters that show what customers ask about
  that no procedure covers yet (`uv run baton-watchtower topics` refreshes them).

### 7. Test the agent: simulations

Simulated customers hold full conversations with the real agent, and a judge grades each one.

```
uv run baton-sim validate                                       # check the suites
uv run baton-sim run --suite evals/sims/ci --scripted --gate    # offline, free: the CI gate
uv run baton-sim run --runs 3                                   # live, needs an API key (costs money)
```

Each run writes an HTML report under `evals/reports/` and shows up in the console's
**Simulations** tab, with a pass or fail and the judge's reason for every criterion. Admins can
rerun a single scenario from there.

### 8. Try the other channels (optional)

With the local development setup running, simulate an inbound SMS or email:

```
uv run python -m scripts.simulate_inbound --channel sms --from "+15555550123" --text "where is my order"
```

The conversation appears in the Inbox under the SMS channel, and a teammate's reply goes back
over the same channel. Wiring up real Twilio or email providers is in `.env.example`.

### 9. Chat in the terminal (optional)

`uv run baton-chat --trace` runs the agent in your terminal and prints each turn's trace. It's
the fastest way to see why the agent did something. It needs an API key.

### 10. Reset or deploy

- **Reset the demo:** with Docker, run `docker compose exec api python -m scripts.reset_demo`.
  It puts the store back to its seed data (undoing refunds and cancellations), deletes every
  conversation and generates fresh traffic. Locally, `uv run python -m scripts.reset_demo`
  does the same, but it skips the store unless `MOCK_COMMERCE_ADMIN_TOKEN` is set.
- **Deploy it publicly:** [docs/DEPLOY.md](docs/DEPLOY.md) walks through Render step by step.

### Troubleshooting

- **Port 8000 is already in use:** run `BATON_PORT=8080 docker compose up --build` (on Windows
  PowerShell: `$env:BATON_PORT=8080; docker compose up --build`), or
  `uv run python -m scripts.dev --baton-port 8001`.
- **The agent says it needs a real model:** `ANTHROPIC_API_KEY` isn't set in `.env`. Restart
  after adding it.
- **A polite "demo limit reached" message:** the daily token budget (`DAILY_TOKEN_BUDGET`) is
  used up. Raise it, or set it to `0` for no limit.
- **Help-center answers say they can't find anything:** run `uv run baton-kb ingest` (the
  Docker image does this on start).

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
