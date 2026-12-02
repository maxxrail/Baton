# Runbook: cost spike

**Alerts:** `TokenSpendSpike` and `DailyBudgetNearlyUsed`.

## Limits already in place
- **`DAILY_TOKEN_BUDGET`:** counts today's tokens from the agent and the Watchtower rubric
  together. Once the budget is reached, new turns get a polite "demo limit reached" message and
  the model isn't called, and Watchtower skips the rubric. The count resets at midnight UTC.
  Turns that are already running can each overshoot by about one turn.
- **`MAX_TURNS_PER_CONVERSATION`:** caps how many messages one conversation can send the agent.
- **Request limits:** per-IP limits on new conversations and on messages, a per-conversation
  message limit, and a message length cap (`MAX_MESSAGE_CHARS`).

## Find the source
1. Compare the dashboard panels *LLM tokens per hour* (split into input and output) and *Agent
   turns by outcome*.
   - Tokens grow while turns stay flat: prompts got longer, usually after a prompt or
     help-center change.
   - Turns grow too: it's traffic.
2. Check the panel *Abuse and cost limits*. Many rate-limited events in one scope means a script
   is hammering the widget. Baton's logs record the request id, not the IP; Render's HTTP logs
   have the client IP.
3. Check Watchtower's backlog. If the worker was down for a while, it catches up at
   `WATCHTOWER_BATCH` conversations per pass, and each one costs a rubric call. That catch-up is
   expected and bounded.
4. On the Insights page, look at cost per conversation and turns per conversation for each
   procedure. A procedure that loops, which shows up as `turn_budget` escalations, burns tokens.

## Act
- **Abuse:** lower `RATE_LIMIT_IP_MESSAGES_PER_MINUTE` and `RATE_LIMIT_IP_CONVERSATIONS_PER_HOUR`,
  or block the IP at the platform. The nightly reset clears the demo data either way.
- **Real growth:** raise `DAILY_TOKEN_BUDGET` on purpose, or move the Watchtower rubric to a
  cheaper model with `WATCHTOWER_MODEL`.
- **A looping procedure:** roll back (see [bad-deploy.md](bad-deploy.md)) and add a simulation
  that reproduces the loop.
- **Emergency stop:** set `DAILY_TOKEN_BUDGET=1`. Every new turn then gets the limit message,
  while the console keeps working and humans can still answer.
