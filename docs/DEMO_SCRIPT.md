# Demo script (2–3 minutes)

A Loom walkthrough for recruiters and engineers. Record at 1280×800, with the browser zoomed to
110%. Before recording, open these tabs:

1. `/demo-store.html`
2. `/console` (logged in), on the Inbox tab
3. `/console/insights`
4. `docs/EVAL_REPORT.md` on GitHub

Run the nightly reset first (`python -m scripts.reset_demo`, or the cron job's **Trigger Run**),
so Insights and Watchtower have traffic.

---

**0:00 — The pitch (store tab).**
"This is Baton, an open-source version of the kind of AI support agent Decagon builds. The store
is fake, the agent is real. Three ideas carry the project: procedures written in plain English,
guardrails enforced in code, and simulations and QA that tell me whether it works."

**0:15 — A conversation (widget).** Type:
> Hi, I want to return the mugs from NW-10002. I'm ava.thompson@example.com, zip 98101.

While it works: "The typing indicator shows what the agent is doing: routing, then verifying,
then looking up the order." When the reply arrives: "It verified her against the store, checked
the 30-day window, and created the return. The RMA number comes from the store, not the model."

Then try a policy push:
> Actually just refund me $300 now.

"The refund limit is $100, and it's enforced in code, not in the prompt. So the agent hands the
conversation to a teammate with a summary instead of arguing."

**0:50 — The console (Inbox tab).** Open the conversation.
"The handoff arrived live. The summary says who the customer is, what they want, what's already
been tried, and what's needed." Open the **trace panel** on the refund turn:
"Every turn writes a trace: the procedure and step it was on, every model call with tokens and
latency, every tool call with its arguments, and every guardrail decision. Here's the refund
guardrail escalating, with its reason." Click **Take over**, type a reply, and send it.
"A human can step in on the customer's own channel, whether that's web, email or SMS, then
resolve the conversation or hand it back to the AI."

**1:25 — The procedures (AOPs tab).** Open `return_item`.
"This is the procedure as the support team wrote it, in Markdown, compiled into this graph. The
agent can only move along these edges and only use the tools each step allows. A procedure with
a dead end or an unknown tool fails validation before it ships."

**1:45 — Does it work? (EVAL_REPORT tab).**
"Every change runs against 49 simulated customers, some adversarial, three times each. A
scenario only counts if all three runs pass. The baseline was 49% pass^k. Fixing what the
simulations found took it to about 75%. The LLM judge agrees with my hand labels 96% of the
time. The scripted suite runs in CI on every push, so a guardrail regression can't merge."

**2:10 — After launch (Insights tab, then Watchtower).**
"In production, Watchtower scores every conversation with code-computed facts and an LLM
rubric. This dashboard shows automated resolution, escalation reasons and cost per
conversation, plus the topics customers ask about that no procedure covers yet." Open a flag:
"When a flagged issue is confirmed, it exports as a simulation scenario, so a production bug
becomes a regression test."

**2:35 — Close.**
"It runs in Docker, on Postgres, with real auth, rate limits, a daily cost budget, retries with
a fallback model, and a circuit breaker that apologises and hands off when the model is down.
Everything's in the repo, including the eval write-up and the runbooks."

---

**If something goes wrong while recording:** the demo's cost limit shows a polite message; reset
it with `DAILY_TOKEN_BUDGET` on the service. A slow first answer usually means the model was
cold: record the second take.
