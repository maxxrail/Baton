# Deploying Baton

This guide sets up the public demo on [Render](https://render.com): the API and web app, a
private mock store, managed Postgres, and a nightly reset. It takes about 15 minutes, most of
it waiting for the first build.

## Why Render (and not Fly.io)

Both platforms run a Docker image well. The deciding factor was how much of the deployment one
checked-in file can describe:

- **One Blueprint ([ops/render.yaml](../ops/render.yaml)) declares everything:** the web
  service, a *private* service for the mock store (not reachable from the internet), managed
  Postgres, the nightly cron job, the environment, generated secrets (`generateValue`), and
  secrets you're prompted for once (`sync: false`). On Fly.io the same setup is two apps, a
  separately provisioned Postgres, and a scheduled machine for the cron job, wired together
  with CLI commands that live outside the repo.
- **A pre-deploy command** runs the migrations before traffic switches over, and a failed
  migration stops the deploy.
- **Health-checked, zero-downtime deploys and one-click rollback**, which
  [the bad-deploy runbook](../ops/runbooks/bad-deploy.md) relies on.

What Fly does better: more regions, finer control over machines, and scale-to-zero that wakes
up faster. A support demo that recruiters open a few times a day needs none of those, and it
does need to answer quickly on the first click, so the web service is on an always-on plan.

**Cost** at the Blueprint's plans: web service starter ($7), private service starter ($7),
Postgres basic-256mb (about $6), and the cron job (about $1). That's roughly **$21 a month**,
plus model usage, which `DAILY_TOKEN_BUDGET` caps. Agent traffic is about 90% input tokens, so
3M tokens a day comes to roughly $8 a day at most, at Sonnet's $2 / $10 per million.
To spend less, the web service can use the free plan, at the price of a slow first page while
it wakes up.

## What runs where

| Render resource | What it is | Image command |
|---|---|---|
| `baton` (web service) | The API plus the built web app: widget, demo store, console | `python -m scripts.serve api` (the default `CMD`) |
| `baton-store` (private service) | The Northwind mock store, on the private network only | `python -m scripts.serve mock-commerce --port 8300` |
| `baton-reset` (cron, 08:00 UTC) | Resets the store to its seed data, deletes conversations, and generates fresh demo traffic | `python -m scripts.reset_demo` |
| `baton-db` (Postgres 17) | Baton's data: conversations, traces, scores, users | |

All three services run the same Docker image (the [Dockerfile](../Dockerfile)), built from this
repo. It runs as a non-root user, and secrets come only from Render's environment settings.

## Step by step

1. **Push the repo to GitHub** (Render reads it from there). CI should be green on `main`.
2. **Create the Blueprint.** In Render: **New -> Blueprint**, connect the repo, and set
   **Blueprint file path** to `ops/render.yaml`. Render lists the four resources.
3. **Fill in the prompted secrets:**
   - `ANTHROPIC_API_KEY`: your key. Consider a separate key with its own spend limit for the
     demo.
   - `BATON_ADMIN_PASSWORD`: the first console login (user `admin`), at least 12 characters.
     It's used only when the database has no users yet.
   - `BATON_WEB_URL` and `BATON_PUBLIC_URL`: the web service's URL, such as
     `https://baton.onrender.com`. Render shows it on the service page. If you don't know it yet,
     enter a placeholder, then fix it after step 4; saving restarts the service.
4. **Apply.** Render creates Postgres, builds the image, runs `python -m scripts.serve migrate`
   (the pre-deploy step) and starts the services. The web service is live once `/readyz`
   answers.
5. **Check it:**
   - `https://<your-service>.onrender.com/demo-store.html`: open the chat bubble and ask *"where
     is NW-10002? I'm ava.thompson@example.com, zip 98101"*.
   - On your phone, open the same page and have a conversation. The widget is responsive and the
     store page is a normal web page.
   - `https://<your-service>.onrender.com/console`: log in as `admin`. You should see the
     conversation you just had, and its trace panel.
   - In the console, open Insights: it's empty until the first nightly reset generates traffic.
     To fill it now, run the cron job once (**baton-reset -> Trigger Run**).
6. **Change the admin password** and add teammates. Open a Render **Shell** on the web service:
   ```
   baton-admin set-password admin
   baton-admin create-user sam --role agent
   ```
   Or use the admin API (`POST /ops/admin/users`) from a logged-in admin session.
7. **Put the URL in the README** (the *Live demo* line) and in the GitHub repo's "About" box.

## Configuration that matters in production

The Blueprint sets these; change them on the service's **Environment** page.

| Variable | Blueprint value | Why |
|---|---|---|
| `DAILY_TOKEN_BUDGET` | 3,000,000 | A hard daily cost ceiling. Past it, the demo answers "demo limit reached" until midnight UTC |
| `MAX_TURNS_PER_CONVERSATION` | 30 | One visitor can't run a conversation forever |
| `RATE_LIMIT_IP_MESSAGES_PER_MINUTE` | 12 | Faster than any human types; slower than a script |
| `RATE_LIMIT_IP_CONVERSATIONS_PER_HOUR` | 10 | Stops one IP from flooding the inbox |
| `MAX_MESSAGE_CHARS` | 1500 | Long pastes cost tokens and are usually abuse |
| `TRUST_PROXY` | true | Render's proxy appends the client IP to `X-Forwarded-For`; the limits use that last hop |
| `WATCHTOWER_INTERVAL_S` | 300 | Score finished conversations every 5 minutes |
| `WIDGET_FRAME_ANCESTORS` | (default `*`) | Set it to your store's origin when the widget is embedded in a real site |
| `OTEL_TRACES_EXPORTER` | none | Set it to `otlp`, with `OTEL_EXPORTER_OTLP_ENDPOINT` and `_HEADERS`, to send traces to Honeycomb or Grafana |
| `METRICS_TOKEN` | generated | `/metrics` requires `Authorization: Bearer <token>`; give it to your Prometheus |

**Run exactly one instance** of the web service (`numInstances: 1`). The rate limits, the circuit
breaker and the Watchtower worker live in process memory, so a second instance would double the
effective limits and score every conversation twice. The data would stay correct, because the
scores are keyed, but the rubric would be paid for twice. Scaling out means moving those to
Redis first; see "What I'd build next" in the README.

## Email and SMS (optional)

The demo doesn't need them. To turn them on:

- **SMS:** set `SMS_PROVIDER=twilio`, `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` and
  `TWILIO_FROM_NUMBER`, and point the Twilio number's webhook at
  `https://<service>/channels/sms/inbound`. Requests are verified with Twilio's signature over
  `BATON_PUBLIC_URL`.
- **Email:** set `EMAIL_PROVIDER=resend` (or `smtp`) and its key, create an API key with
  `baton-admin create-api-key "inbound email" --scope email`, and have your inbound-email
  provider POST to `https://<service>/channels/email/inbound` with
  `Authorization: Bearer <key>`.

## Local production rehearsal

`docker compose up --build` runs the same image against Postgres on your machine, as
`http://localhost:8000` (or another port with `BATON_PORT=8080`). CI runs this stack on every
push: it builds the image, waits for every health check, logs in, and fetches `/metrics`.

## Operating it

- Dashboards, alerts and runbooks: [ops/](../ops/README.md).
- Logs: Render's **Logs** tab. Lines are JSON with a request id, and PII is redacted.
- Rollback: the service's **Events** page, then **Rollback** on the last good deploy.
- Database backups: Render takes daily snapshots of paid Postgres plans. The demo's data is
  replaced nightly anyway; users and API keys are the only lasting data.
