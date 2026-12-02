# Runbook: bad deploy

**Alerts:** `HighServerErrorRate` and `EscalationRateJump`. Also use this when `/readyz` starts
failing after a deploy.

## Signs
- The 5xx rate rises right after a deploy (dashboard panel: *Requests per second by status*).
- Escalations jump in one category, such as `procedure:return_item` or `turn_budget`. That
  usually means an AOP or prompt change made the agent give up (dashboard panel: *Escalations
  by category*).
- Watchtower's review queue fills up with one rule, such as `policy_violation` or
  `ungrounded_answer`.

## Roll back first, then debug
1. In Render, open the **baton** service, go to **Events**, find the last good deploy and click
   **Rollback**. Render redeploys that commit's image; no data changes.
2. If the bad deploy ran a migration: this repo's migrations only add tables and columns, so the
   previous code still runs against the new schema. If a migration ever breaks that, write a
   down migration first and only then run `python -m scripts.serve migrate`. Never edit the
   database by hand.
3. Turn auto-deploy off (Settings, then Auto-Deploy) until the fix is merged.

## Find the cause
- **`GET /readyz` returns 503 "database unavailable":** check `DATABASE_URL` and the Postgres
  service.
- **The service won't start:** invalid AOPs or an invalid `rules.yaml` stop startup on purpose,
  and the logs show the diagnostics. Reproduce locally with `baton-aop validate` or
  `baton-watchtower rules`.
- **Behaviour changed but nothing errors:** run the simulation suite against the bad commit
  (`uv run baton-sim run --runs 3 --filter <aop>`) and compare the report with the last good
  one (`baton-sim compare`). Every trace records the prompt and AOP versions that produced it,
  so you can tell which change caused it.

## Prevent
CI must pass before anything merges. It runs lint, types, tests on SQLite and Postgres, the
offline simulation gate, the Docker smoke test and the dependency audits. Prompt and AOP changes
also need the live simulation workflow, *Simulations (live)*; run it before merging them.
