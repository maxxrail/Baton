# Security

## Reporting a vulnerability

Please don't open a public issue. Use GitHub's private vulnerability reporting (the repo's
**Security** tab, then **Report a vulnerability**), with steps to reproduce. You'll get an
answer within a week. This is a portfolio project, not a hosted product, but reports are taken
seriously and fixed in the open once they're resolved.

## Threat model

The public demo has three kinds of visitors:

- **anonymous customers**, who can use the chat widget;
- **operators**, who log in to the console;
- **machines**, which call webhooks with an API key or a Twilio signature.

The assets worth protecting are the operator console, other customers' data in the store, money
(refunds), the LLM budget, and operators' credentials.

| Threat | Control | Where it's tested |
|---|---|---|
| A customer talks the agent into a refund, an account change or someone else's data | Guardrails in code: per-step tool allow-lists, an identity gate, refund caps, scoping to the verified customer, reply checks. The model can't change what the runtime allows | `tests/runtime/test_agent_adversarial.py`, scripted CI simulations |
| Prompt injection in customer messages, or in transcripts Watchtower scores | The same structural controls. Watchtower's rubric treats transcripts as data (escaped, with explicit instructions). Suspicious messages are flagged for review | `tests/runtime/test_production.py`, `tests/watchtower/test_service.py` |
| Operator credential theft or brute force | argon2id hashes; failed logins limited to 10 per IP per 15 minutes; the same response for an unknown user and a wrong password, at equal cost | `tests/channels/test_auth.py` |
| Session hijacking | A random 256-bit session token in an HttpOnly, SameSite=Strict cookie, Secure over https; only its SHA-256 is stored; logout, a password change or disabling the user revokes it | `tests/channels/test_auth.py` |
| CSRF and cross-origin use of the console | SameSite=Strict, plus an `Origin` check on cookie-authenticated writes and on the inbox WebSocket; CORS is closed unless `CORS_ORIGINS` is set | `tests/channels/test_review_fixes.py`, `tests/api/test_production_api.py` |
| Privilege escalation | Roles checked server-side: only admins manage users and keys or start paid simulation reruns; API keys carry scopes | `tests/channels/test_auth.py`, `tests/api/test_sims.py` |
| Forged webhooks | Twilio signature validation over the public URL; the email webhook needs an API key with the `email` scope; revoked keys stop working at once | `tests/channels/test_sms.py`, `tests/channels/test_email.py` |
| Clickjacking and XSS | A CSP with `script-src 'self'` (no inline scripts); `frame-ancestors 'none'` everywhere except the widget, whose embedding origins are configurable; `X-Frame-Options: DENY`; replies rendered as escaped markdown | `tests/api/test_production_api.py`, `web/src/lib/markdown.test.tsx` |
| Cost abuse and denial of wallet | Rate limits per IP and per conversation, a cap on turns per conversation, a message length cap, a daily token budget | `tests/api/test_production_api.py`, `tests/runtime/test_production.py` |
| Double side effects on retries | An `Idempotency-Key` on every store write; the store replays the stored response | `tests/mock_commerce/test_idempotency.py`, `tests/tools/test_northwind.py` |
| PII in logs, traces and metrics | `redact()` masks emails, phone numbers and card numbers in logs and stored traces; verification fields (`zip`, street address) are replaced; OpenTelemetry spans pass through a redacting exporter; metric labels never carry ids or text | `tests/api/test_app.py`, `tests/observability/test_tracing.py`, `tests/api/test_production_api.py` |
| Path traversal in static files | Paths are resolved and must stay inside `web/dist` | `tests/api/test_production_api.py` |
| Leaked secrets | Secrets only come from the environment; `.env` is git- and docker-ignored; gitleaks runs in pre-commit and in CI | CI `secret scan` job |
| Vulnerable dependencies | `pip-audit` on the locked runtime dependencies and `npm audit` on what ships to browsers, in CI | CI `dependency audits` job |

## Known limitations

- Rate limits and the circuit breaker are per process, so the deployment runs a single
  instance. See [docs/DEPLOY.md](docs/DEPLOY.md).
- `redact()` masks emails, phone numbers and card numbers. It doesn't mask names or street
  addresses in free text. Watchtower's exported simulation drafts quote customer messages for
  that reason; they carry a review warning and are gitignored.
- The demo is open to anyone. Its store data is fake and reset nightly, and anything typed into
  it should be treated as public.
- `npm audit` reports a low-severity advisory in KaTeX, which mermaid pulls in. Baton never
  renders math, and the fix requires a major mermaid upgrade, so it's accepted for now. CI fails
  only on high and critical advisories.
