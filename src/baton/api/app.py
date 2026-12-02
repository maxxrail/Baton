"""Baton's HTTP API: health, AOPs, conversations, web chat, channel webhooks, the console and
Watchtower.

Run with `uv run uvicorn baton.api.app:app --port 8000`, or via `scripts/dev.py`.
"""

import re
import threading
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request, Response
from sqlalchemy.orm import Session, sessionmaker

from baton import __version__
from baton.aop.compiler import compile_aops
from baton.aop.models import AOPBundle
from baton.api import aops, channels, chat, console, conversations, sims, watchtower
from baton.api.logging import configure_logging
from baton.channels.email import EmailSender, build_email_sender
from baton.channels.events import EventHub
from baton.channels.service import ConversationService
from baton.channels.sms import SmsSender, build_sms_sender
from baton.config import Settings, get_settings
from baton.runtime.agent import Agent
from baton.runtime.factory import build_agent, session_factory_for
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

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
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
            if worker is not None:
                worker.stop()

    app = FastAPI(title="Baton", version=__version__, lifespan=lifespan)
    app.state.settings = settings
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
        try:
            response = await call_next(request)
        except Exception:
            log.exception("request_failed", method=request.method, path=request.url.path)
            raise
        response.headers[REQUEST_ID_HEADER] = request_id
        log.info(
            "request",
            method=request.method,
            path=request.url.path,
            status=response.status_code,
            duration_ms=round((time.perf_counter() - start) * 1000, 1),
        )
        return response

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "llm": str(settings.baton_llm)}

    return app


def __getattr__(name: str) -> FastAPI:
    # Lazily built so importing this module (e.g. in tests) has no side effects.
    if name == "app":
        return create_app()
    raise AttributeError(name)
