"""Application settings, read from the environment and `.env`.

Every tunable lives here so the rest of the code never touches `os.environ` directly.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_MODEL = "claude-sonnet-5-5"

# src/baton/config.py -> repo root. The package is installed editable, so this is the checkout.
REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Baton settings. Field names map to upper-case env vars (`database_url` -> DATABASE_URL)."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "sqlite:///./baton.db"

    anthropic_api_key: SecretStr | None = None
    baton_model: str = DEFAULT_MODEL
    # None means "decide from the key": anthropic if a key is set, otherwise fake.
    baton_llm: Literal["anthropic", "fake"] | None = None
    # Ask the API to retry a refused request on a fallback model (server-side fallbacks beta).
    baton_llm_fallbacks: bool = True
    # Reliability (Part 07, baton.llm.resilience). Per-request timeout; retries with backoff on
    # transient errors; on overload the next attempt uses BATON_FALLBACK_MODEL (empty = none);
    # after BATON_LLM_BREAKER_FAILURES failed calls in a row the circuit opens for the cooldown
    # and the agent hands conversations to a human with an apology.
    # 30 s: a turn makes several calls, and the worst case (timeout x attempts) must stay
    # well inside the 5-minute turn lease.
    baton_llm_timeout_s: float = Field(default=30.0, gt=0)
    baton_llm_retries: int = Field(default=2, ge=0, le=5)
    baton_fallback_model: str = "claude-haiku-5-5"
    baton_llm_breaker_failures: int = Field(default=5, ge=1)
    baton_llm_breaker_cooldown_s: float = Field(default=30.0, gt=0)

    mock_commerce_url: str = "http://localhost:8300"

    # Guardrails. Refunds up to this amount (cents) are issued automatically; larger ones, or
    # a running total above it in one conversation, are escalated to a human.
    baton_refund_auto_limit_cents: int = Field(default=10_000, ge=0)

    # Where the customer's procedures, help-center articles and our prompt files live.
    aops_dir: Path = REPO_ROOT / "aops"
    prompts_dir: Path = REPO_ROOT / "prompts"
    kb_dir: Path = REPO_ROOT / "data" / "kb"

    # Knowledge base. `hashing` is offline and needs no key; `voyage` needs VOYAGE_API_KEY.
    # Changing the embedder means re-running `baton-kb ingest` (it re-embeds everything).
    baton_embedder: Literal["hashing", "voyage"] = "hashing"
    voyage_api_key: SecretStr | None = None
    baton_embed_model: str = "voyage-3.5"
    # Re-order the top retrieval candidates with an LLM call (off by default: costs a call).
    baton_kb_rerank: bool = False
    # Where `[kb:article_id]` citations link to when a channel renders them.
    baton_kb_base_url: str = "https://help.northwind.example/articles/"

    # ---- Simulations (Part 05) ----
    # Models for the simulated customer and the judge; empty means BATON_MODEL.
    baton_sim_persona_model: str = ""
    baton_sim_judge_model: str = ""
    # Where `baton-sim run` writes `sim-<timestamp>/` (results.json + report.html).
    sim_reports_dir: Path = REPO_ROOT / "evals" / "reports"
    # The suite the console's "rerun" uses.
    sim_suite_dir: Path = REPO_ROOT / "evals" / "sims"

    # ---- Watchtower (Part 06) ----
    # Model for the QA rubric; empty means BATON_MODEL. Without a real LLM only the
    # deterministic scorer runs.
    watchtower_model: str = ""
    # A conversation with no new message for this long is scored even if it's still open.
    watchtower_idle_minutes: int = Field(default=30, ge=1)
    # How often the API's background worker looks for conversations to score; 0 turns it off.
    watchtower_interval_s: int = Field(default=60, ge=0)
    # Max conversations the worker scores per pass (rubric calls cost money).
    watchtower_batch: int = Field(default=20, ge=1)

    # ---- Channels (Part 04) ----
    # The public base URL of this API (what Twilio and email providers call), e.g.
    # https://baton.example.com. Twilio signs the URL it called, so behind a proxy the
    # signature check needs this. Empty means "use the URL of the incoming request".
    baton_public_url: str = ""
    # Where the customer-facing web app lives; SMS replies that don't fit link here.
    baton_web_url: str = "http://localhost:5173"

    # ---- Auth (Part 07) ----
    # Console users live in the database (`baton-admin create-user`). When there are none yet,
    # these create the first admin at startup, which is how a fresh deploy gets its login.
    baton_admin_username: str = ""
    baton_admin_password: SecretStr | None = None
    baton_session_hours: int = Field(default=12, ge=1, le=24 * 30)
    # Signs the "full answer" links in long SMS replies (see baton.channels.links). Unset
    # means long SMS replies are cut without a link.
    baton_link_secret: SecretStr | None = None

    # SMS via Twilio. Without an auth token the inbound webhook refuses requests (503).
    twilio_account_sid: str = ""
    twilio_auth_token: SecretStr | None = None
    twilio_from_number: str = ""
    sms_provider: Literal["console", "twilio"] = "console"

    # Email. Inbound is a generic JSON webhook authenticated with an API key (scope `email`).
    email_provider: Literal["console", "smtp", "resend"] = "console"
    email_from: str = "support@northwind.example"
    resend_api_key: SecretStr | None = None
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: SecretStr | None = None

    # ---- Abuse and cost protection (Part 07, baton.api.limits / baton.runtime.budget) ----
    # Web chat, per client IP: messages per minute and new conversations per hour.
    rate_limit_ip_messages_per_minute: int = Field(default=20, ge=0)
    rate_limit_ip_conversations_per_hour: int = Field(default=20, ge=0)
    # Messages per minute into any one conversation (all channels).
    rate_limit_conversation_messages_per_minute: int = Field(default=8, ge=0)
    # Customer messages one conversation may send the agent; 0 = no cap.
    max_turns_per_conversation: int = Field(default=40, ge=0)
    # LLM tokens (input + output) per UTC day across the agent and Watchtower; 0 = no budget.
    daily_token_budget: int = Field(default=0, ge=0)
    # Longest customer message accepted, in characters.
    max_message_chars: int = Field(default=2000, ge=100, le=20_000)
    # Trust X-Forwarded-For from the platform's proxy for the client IP.
    trust_proxy: bool = False

    # ---- Observability (Part 07) ----
    # OpenTelemetry spans: `console` (stdout), `otlp` (OTEL_EXPORTER_OTLP_ENDPOINT) or `none`.
    otel_traces_exporter: Literal["console", "otlp", "none"] = "console"
    otel_service_name: str = "baton"
    # When set, GET /metrics needs `Authorization: Bearer <token>`.
    metrics_token: SecretStr | None = None

    # ---- Web serving and security headers (Part 07) ----
    # The built web app (`npm run build`). When the folder exists the API serves it, so one
    # origin hosts the widget, the demo store, the console and the API.
    web_dist_dir: Path = REPO_ROOT / "web" / "dist"
    # Extra origins allowed to call the API cross-origin (comma-separated). Empty = same
    # origin only, which is all the bundled web app needs.
    cors_origins: str = ""
    # Who may embed the widget in an iframe (CSP frame-ancestors); the console is never framable.
    widget_frame_ancestors: str = "*"
    # How long a shutdown waits for agent turns in flight before exiting.
    shutdown_grace_s: float = Field(default=20.0, ge=0)

    # ---- Public demo (Part 07) ----
    # Token for the mock store's POST /admin/reset, used by the nightly `scripts.reset_demo`.
    mock_commerce_admin_token: SecretStr | None = None

    log_level: str = "INFO"

    @model_validator(mode="after")
    def _database_driver(self) -> "Settings":
        """Platforms hand out `postgres://` / `postgresql://` URLs, which SQLAlchemy would open
        with psycopg2; Baton ships psycopg 3, so name that driver."""
        for prefix in ("postgres://", "postgresql://"):
            if self.database_url.startswith(prefix):
                rest = self.database_url.removeprefix(prefix)
                self.database_url = f"postgresql+psycopg://{rest}"
        return self

    @model_validator(mode="after")
    def _resolve_llm(self) -> "Settings":
        if self.baton_llm is None:
            has_key = self.anthropic_api_key is not None and bool(
                self.anthropic_api_key.get_secret_value()
            )
            self.baton_llm = "anthropic" if has_key else "fake"
        return self


@lru_cache
def get_settings() -> Settings:
    """Process-wide settings. Tests construct `Settings(...)` directly instead."""
    return Settings()
