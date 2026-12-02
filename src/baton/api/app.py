"""Baton's HTTP API: health, AOPs, conversations, web chat, channel webhooks, the console and
Watchtower; plus, in production, the built web app (`baton.api.web`).

Run with `uv run uvicorn baton.api.app:app --port 8000`, or via `scripts/dev.py`.

Production concerns live here too (Part 07):
- every response gets a request id, Prometheus request metrics and security headers;
- `GET /metrics` (Prometheus) and `GET /readyz` (the database answers) next to `/healthz`;
- the lifespan configures OpenTelemetry, creates the first admin from BATON_ADMIN_* on a
  fresh database, runs the Watchtower worker, and on shutdown drains agent turns in flight
  (`baton.runtime.shutdown`).
"""

import asyncio
import hmac
import re
import threading
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from baton import __version__
from baton.aop.compiler import compile_aops
from baton.aop.models import AOPBundle
from baton.api import admin, aops, channels, chat, console, conversations, sims, watchtower
from baton.api.auth import cookie_secure, ensure_admin
from baton.api.limits import RateLimiter
from baton.api.logging import configure_logging
from baton.api.security import cors_origins, security_headers
from baton.api.web import web_router
from baton.channels.email import EmailSender, build_email_sender
from baton.channels.events import EventHub
from baton.channels.service import ConversationService
from baton.channels.sms import SmsSender, build_sms_sender
from baton.config import Settings, get_settings
from baton.observability import metrics
from baton.observability.tracing import configure_tracing, span
from baton.runtime.agent import Agent
from baton.runtime.factory import build_agent, session_factory_for
from baton.runtime.shutdown import InFlight, ShuttingDownError
from baton.watchtower.factory import build_watchtower
from baton.watchtower.rules import load_rules
from baton.watchtower.service import Watchtower, Worker

REQUEST_ID_HEADER = "X-Request-ID"
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

log = structlog.get_logger("baton.api")


def _request_id(incoming: str | None) -> str:
    """Reuse a caller's request ID if it's well-formed, otherwise mint one."""
    if incoming and _SAFE_REQUEST_ID.match(incoming):
        return incoming
    return uuid.uuid4().hex


def create_app(
    settings: Settings | None = None,
    aop_bundle: AOPBundle | None = None,
    *,
    agent: Agent | None = None,
    session_factory: sessionmaker[Session] | None = None,
    email_sender: EmailSender | None = None,
    sms_sender: SmsSender | None = None,
    hub: EventHub | None = None,
) -> FastAPI:
    """Build the app. AOPs compile here, so invalid AOPs stop startup with the diagnostics.

    The agent and the database engine are created on first use, so importing or starting the
    app needs neither an API key nor a database. Tests inject both.
    """
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    configure_tracing(settings)
    inflight = InFlight()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:  # a fresh deploy gets its first login; never touches existing users
            await asyncio.to_thread(ensure_admin, app.state.session_factory(), settings)
        except Exception as exc:  # e.g. not migrated yet: the API still starts
            log.warning("bootstrap_admin_skipped", error=type(exc).__name__)
        # Watchtower scores finished conversations in the background (WATCHTOWER_INTERVAL_S;
        # 0 turns it off, as tests do). Built on first use, like the agent.
        worker = None
        if settings.watchtower_interval_s > 0:
            worker = Worker(
                app.state.get_watchtower, settings.watchtower_interval_s, settings.watchtower_batch
            )
            worker.start()
        try:
            yield
        finally:
            running = inflight.count
            drained = await asyncio.to_thread(inflight.drain, settings.shutdown_grace_s)
            log.info("shutdown", turns_in_flight=running, drained=drained)
            if worker is not None:
                worker.stop()

    app = FastAPI(title="Baton", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.limiter = RateLimiter()
    app.state.login_limiter = RateLimiter()  # separate: message floods can't evict login counts
    app.state.inflight = inflight
    bundle = aop_bundle or compile_aops(settings.aops_dir, prompts_dir=settings.prompts_dir)
    app.state.aop_bundle = bundle
    # Like the AOPs: a broken rules.yaml stops startup with the error, not a later worker pass.
    rules = load_rules()
    app.include_router(aops.router)
    app.include_router(conversations.router)
    app.include_router(chat.router)
    app.include_router(channels.router)
    app.include_router(console.router)
    app.include_router(console.socket_router)
    app.include_router(sims.router)
    app.include_router(watchtower.router)
    app.include_router(watchtower.insights_router)
    app.include_router(admin.router)
    sims.install(app.state)

    lock = threading.Lock()
    lazy: dict[str, object] = {}

    def get_session_factory() -> sessionmaker[Session]:
        with lock:
            if "sessions" not in lazy:
                lazy["sessions"] = session_factory or (
                    agent.sessions if agent else session_factory_for(settings)
                )
            factory = lazy["sessions"]
        assert isinstance(factory, sessionmaker)
        return factory

    def get_agent() -> Agent:
        if agent is not None:
            return agent
        sessions = get_session_factory()
        with lock:
            if "agent" not in lazy:
                lazy["agent"] = build_agent(settings, bundle, sessions)
            built = lazy["agent"]
        assert isinstance(built, Agent)
        return built

    app.state.session_factory = get_session_factory
    app.state.get_agent = get_agent
    app.state.hub = hub or EventHub()

    def get_service() -> ConversationService:
        """Built on first use (like the agent), so starting the app needs neither a database
        nor channel credentials. A bad channel config raises `ValueError` here."""
        sessions = get_session_factory()
        with lock:
            if "service" not in lazy:
                link = settings.baton_link_secret
                lazy["service"] = ConversationService(
                    get_agent,
                    sessions,
                    app.state.hub,
                    email_sender or build_email_sender(settings),
                    sms_sender or build_sms_sender(settings),
                    web_url=settings.baton_web_url,
                    link_secret=link.get_secret_value() if link else None,
                    inflight=inflight,
                )
            built = lazy["service"]
        assert isinstance(built, ConversationService)
        return built

    app.state.get_service = get_service

    def get_watchtower() -> Watchtower | None:
        """Built on first use. If building fails, the worker logs it and tries next pass."""
        sessions = get_session_factory()  # before taking the (non-reentrant) lock
        with lock:
            if "watchtower" not in lazy:
                lazy["watchtower"] = build_watchtower(settings, sessions, bundle, rules=rules)
            built = lazy["watchtower"]
        return built if isinstance(built, Watchtower) else None

    app.state.get_watchtower = get_watchtower

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = _request_id(request.headers.get(REQUEST_ID_HEADER))
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        start = time.perf_counter()
        path = request.url.path
        with span("http.request", **{"http.method": request.method, "request_id": request_id}):
            try:
                response = await call_next(request)
            except Exception:
                log.exception("request_failed", method=request.method, path=path)
                raise
        elapsed = time.perf_counter() - start
        # The route template (`/conversations/{conversation_id}`), not the path: bounded labels.
        route = getattr(request.scope.get("route"), "path", "unmatched")
        metrics.HTTP_REQUESTS.labels(request.method, route, str(response.status_code)).inc()
        metrics.HTTP_LATENCY.labels(request.method, route).observe(elapsed)
        response.headers[REQUEST_ID_HEADER] = request_id
        https = cookie_secure(settings, request.url.scheme)
        for name, value in security_headers(settings, path, https).items():
            response.headers.setdefault(name, value)
        if path not in ("/healthz", "/readyz", "/metrics"):  # probes run every few seconds
            log.info(
                "request",
                method=request.method,
                path=path,
                status=response.status_code,
                duration_ms=round(elapsed * 1000, 1),
            )
        return response

    origins = cors_origins(settings)
    if origins:  # the bundled web app is same-origin and needs none of this
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_methods=["GET", "POST"],
            allow_headers=["content-type", "authorization"],
            allow_credentials=False,
        )

    @app.exception_handler(ShuttingDownError)
    async def _draining(_request: Request, _exc: ShuttingDownError) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"detail": "the server is restarting; please retry"},
            headers={"Retry-After": "5"},
        )

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        """Liveness: the process answers (no dependencies checked)."""
        return {"status": "ok", "version": __version__, "llm": str(settings.baton_llm)}

    @app.get("/readyz")
    def readyz() -> dict[str, str]:
        """Readiness: the database answers and the process isn't draining."""
        if inflight.draining:
            raise HTTPException(status_code=503, detail="shutting down")
        try:
            with get_session_factory()() as session:
                session.execute(text("SELECT 1"))
        except Exception as exc:
            raise HTTPException(status_code=503, detail="database unavailable") from exc
        return {"status": "ready"}

    @app.get("/metrics", include_in_schema=False)
    def prometheus(request: Request) -> Response:
        token = settings.metrics_token.get_secret_value() if settings.metrics_token else ""
        given = request.headers.get("authorization") or ""
        if token and not hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
            raise HTTPException(status_code=401, detail="metrics token required")
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    web = web_router(settings.web_dist_dir)
    if web is not None:  # last, so every API route wins over the catch-all
        app.include_router(web)

    return app


def __getattr__(name: str) -> FastAPI:
    # Lazily built so importing this module (e.g. in tests) has no side effects.
    if name == "app":
        return create_app()
    raise AttributeError(name)
