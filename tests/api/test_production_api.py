"""Part 07 API concerns: rate limits, /metrics, /readyz, security headers, CORS, the built web
app, and graceful shutdown."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from baton.aop.compiler import compile_aops
from baton.api.app import create_app
from baton.api.limits import RateLimiter, client_ip
from baton.config import Settings
from baton.db import make_session_factory
from baton.runtime.agent import Agent
from baton.runtime.shutdown import InFlight, ShuttingDownError
from baton.tools.client import CommerceClient
from baton.tools.northwind import NorthwindTools
from tests.auth_support import OPS, seed_auth
from tests.dbutil import fresh_engine
from tests.runtime.support import REPO, ScriptedLLM, say

METRICS = [
    "baton_http_requests_total",
    "baton_http_request_duration_seconds",
    "baton_agent_turns_total",
    "baton_llm_call_duration_seconds",
    "baton_llm_tokens_total",
    "baton_tool_calls_total",
    "baton_tool_errors_total",
    "baton_escalations_total",
    "baton_llm_circuit_open",
    "baton_rate_limited_total",
]


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = fresh_engine(tmp_path)
    factory = make_session_factory(engine)
    seed_auth(factory)
    yield factory
    engine.dispose()


@pytest.fixture
def llm() -> ScriptedLLM:
    return ScriptedLLM()


def _client(
    sessions: sessionmaker[Session], llm: ScriptedLLM, commerce: CommerceClient, **kw: object
) -> TestClient:
    bundle = compile_aops(REPO / "aops", prompts_dir=REPO / "prompts")
    agent = Agent(bundle, llm, NorthwindTools(commerce), sessions, prompts_dir=REPO / "prompts")
    settings = Settings(_env_file=None, baton_llm="fake", **kw)  # type: ignore[call-arg]
    return TestClient(create_app(settings, bundle, agent=agent))


# ---------------------------------------------------------------- rate limits


def test_the_limiter_is_a_sliding_window() -> None:
    now = {"t": 0.0}
    limiter = RateLimiter(clock=lambda: now["t"])
    assert [limiter.hit("k", 2, 60) for _ in range(2)] == [None, None]
    assert limiter.hit("k", 2, 60) == 60  # wait until the first event leaves the window
    now["t"] = 61
    assert limiter.hit("k", 2, 60) is None
    assert limiter.hit("other", 2, 60) is None  # keys are independent
    assert limiter.hit("k", 0, 60) is None  # 0 = no limit


def test_the_limiter_memory_is_bounded() -> None:
    limiter = RateLimiter(max_keys=3)
    for i in range(10):
        limiter.hit(f"ip-{i}", 5, 60)
    assert len(limiter._events) == 3


def test_new_conversations_per_ip_are_limited(
    sessions: sessionmaker[Session], llm: ScriptedLLM, commerce: CommerceClient
) -> None:
    client = _client(sessions, llm, commerce, rate_limit_ip_conversations_per_hour=2)
    assert [client.post("/conversations", json={}).status_code for _ in range(2)] == [201, 201]
    resp = client.post("/conversations", json={})
    assert resp.status_code == 429
    assert int(resp.headers["retry-after"]) > 0


def test_messages_per_ip_and_per_conversation_are_limited(
    sessions: sessionmaker[Session], llm: ScriptedLLM, commerce: CommerceClient
) -> None:
    client = _client(
        sessions,
        llm,
        commerce,
        rate_limit_conversation_messages_per_minute=2,
        rate_limit_ip_messages_per_minute=4,
    )
    llm.push(*(say("ok") for _ in range(10)))
    a = client.post("/conversations", json={}).json()["id"]
    b = client.post("/conversations", json={}).json()["id"]
    send = lambda cid: client.post(f"/conversations/{cid}/messages", json={"text": "hi"})  # noqa: E731
    assert [send(a).status_code for _ in range(3)] == [200, 200, 429]  # per conversation
    assert send(b).status_code == 200
    assert send(b).status_code == 429  # per IP: 4 messages a minute in total


def test_the_chat_socket_has_the_same_limits_and_length_cap(
    sessions: sessionmaker[Session], llm: ScriptedLLM, commerce: CommerceClient
) -> None:
    client = _client(
        sessions,
        llm,
        commerce,
        rate_limit_conversation_messages_per_minute=1,
        max_message_chars=100,
    )
    llm.push(say("ok"))
    cid = client.post("/conversations", json={}).json()["id"]
    with client.websocket_connect(f"/ws/chat/{cid}") as ws:
        ws.send_json({"type": "message", "text": "x" * 101})
        assert ws.receive_json()["code"] == "invalid"
        ws.send_json({"type": "message", "text": "hi"})
        while ws.receive_json()["type"] != "message":
            pass
        ws.send_json({"type": "message", "text": "again"})
        event = ws.receive_json()
        while event["type"] != "error":
            event = ws.receive_json()
        assert event["code"] == "rate_limited"


def test_long_messages_are_refused_over_http(
    sessions: sessionmaker[Session], llm: ScriptedLLM, commerce: CommerceClient
) -> None:
    client = _client(sessions, llm, commerce, max_message_chars=100)
    cid = client.post("/conversations", json={}).json()["id"]
    resp = client.post(f"/conversations/{cid}/messages", json={"text": "x" * 101})
    assert resp.status_code == 422
    assert "too long" in resp.json()["detail"]


def test_the_client_ip_trusts_only_the_proxys_own_hop() -> None:
    from types import SimpleNamespace

    from starlette.datastructures import Headers

    def request(*xff: str) -> object:
        raw = [(b"x-forwarded-for", v.encode()) for v in xff]
        return SimpleNamespace(client=SimpleNamespace(host="10.0.0.2"), headers=Headers(raw=raw))

    direct = Settings(_env_file=None)  # type: ignore[call-arg]
    proxied = Settings(_env_file=None, trust_proxy=True)  # type: ignore[call-arg]
    # The client sent a spoofed first hop; the platform's proxy appended the real address.
    spoofed = request("6.6.6.6, 203.0.113.7")
    assert client_ip(direct, spoofed) == "10.0.0.2"  # type: ignore[arg-type]
    assert client_ip(proxied, spoofed) == "203.0.113.7"  # type: ignore[arg-type]
    # A proxy that adds its own header line instead of appending: its line (last) still wins.
    assert client_ip(proxied, request("6.6.6.6", "203.0.113.7")) == "203.0.113.7"  # type: ignore[arg-type]


def test_the_container_trusts_proxy_headers_only_when_told_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review finding: with proxy headers always on, uvicorn takes the client IP from a
    client-controlled X-Forwarded-For and every per-IP limit can be dodged."""
    import scripts.serve as serve
    from baton.config import get_settings

    calls: list[dict[str, object]] = []
    monkeypatch.setattr(serve, "migrate", lambda: None)
    monkeypatch.setattr(serve, "kb_main", lambda argv: 0)
    monkeypatch.setattr(serve.uvicorn, "run", lambda *a, **k: calls.append(k))
    for trust in ("false", "true"):
        monkeypatch.setenv("TRUST_PROXY", trust)
        get_settings.cache_clear()
        serve.serve_api(8000)
    get_settings.cache_clear()
    assert (calls[0]["proxy_headers"], calls[0]["forwarded_allow_ips"]) == (False, None)
    assert (calls[1]["proxy_headers"], calls[1]["forwarded_allow_ips"]) == (True, "*")


# ---------------------------------------------------------------- metrics, health


def test_metrics_exposes_the_listed_series(
    sessions: sessionmaker[Session], llm: ScriptedLLM, commerce: CommerceClient
) -> None:
    client = _client(sessions, llm, commerce)
    llm.push(say("Hi there!"))
    cid = client.post("/conversations", json={}).json()["id"]
    client.post(f"/conversations/{cid}/messages", json={"text": "hello"})
    client.post(f"/conversations/{cid}/messages", json={"text": "let me speak to a person"})
    body = client.get("/metrics").text
    for name in METRICS:
        assert f"# TYPE {name}" in body, name
    assert 'baton_escalations_total{category="human_request"}' in body
    assert 'route="/conversations/{conversation_id}/messages"' in body  # templates, not ids
    assert cid not in body


def test_metrics_can_require_a_token(
    sessions: sessionmaker[Session], llm: ScriptedLLM, commerce: CommerceClient
) -> None:
    client = _client(sessions, llm, commerce, metrics_token="scrape-me")
    assert client.get("/metrics").status_code == 401
    ok = client.get("/metrics", headers={"Authorization": "Bearer scrape-me"})
    assert ok.status_code == 200


def test_readyz_checks_the_database(
    sessions: sessionmaker[Session], llm: ScriptedLLM, commerce: CommerceClient, tmp_path: Path
) -> None:
    assert _client(sessions, llm, commerce).get("/readyz").json() == {"status": "ready"}
    broken = Settings(  # type: ignore[call-arg]
        _env_file=None, baton_llm="fake", database_url="sqlite:///" + str(tmp_path / "no/such.db")
    )
    assert TestClient(create_app(broken)).get("/readyz").status_code == 503


# ---------------------------------------------------------------- security headers, CORS


def test_security_headers(
    sessions: sessionmaker[Session], llm: ScriptedLLM, commerce: CommerceClient
) -> None:
    client = _client(sessions, llm, commerce, baton_web_url="https://chat.example")
    console = client.get("/ops/conversations", headers=OPS).headers
    assert "script-src 'self'" in console["content-security-policy"]
    assert "frame-ancestors 'none'" in console["content-security-policy"]
    assert console["x-frame-options"] == "DENY"
    assert console["x-content-type-options"] == "nosniff"
    assert console["cache-control"] == "no-store"
    assert console["strict-transport-security"].startswith("max-age=")


def test_the_widget_can_be_framed_only_where_configured(tmp_path: Path) -> None:
    dist = _dist(tmp_path)
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None, web_dist_dir=dist, widget_frame_ancestors="https://shop.example"
    )
    client = TestClient(create_app(settings))
    widget = client.get("/widget").headers
    assert "frame-ancestors https://shop.example" in widget["content-security-policy"]
    assert "x-frame-options" not in widget
    assert client.get("/console").headers["x-frame-options"] == "DENY"


def test_cors_is_off_unless_origins_are_configured(
    sessions: sessionmaker[Session], llm: ScriptedLLM, commerce: CommerceClient
) -> None:
    preflight = {"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"}
    closed = _client(sessions, llm, commerce)
    resp = closed.options("/conversations", headers=preflight)
    assert "access-control-allow-origin" not in resp.headers
    opened = _client(sessions, llm, commerce, cors_origins="https://shop.example")
    good = {**preflight, "Origin": "https://shop.example"}
    resp = opened.options("/conversations", headers=good)
    assert resp.headers["access-control-allow-origin"] == "https://shop.example"
    resp = opened.options("/conversations", headers=preflight)
    assert "access-control-allow-origin" not in resp.headers


# ---------------------------------------------------------------- the built web app


def _dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<div id=root></div>", encoding="utf-8")
    (dist / "demo-store.html").write_text("store", encoding="utf-8")
    (dist / "assets" / "app-1234.js").write_text("console.log(1)", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    return dist


def test_the_api_serves_the_built_web_app(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, web_dist_dir=_dist(tmp_path))  # type: ignore[call-arg]
    client = TestClient(create_app(settings))
    assert client.get("/").text == "<div id=root></div>"
    assert client.get("/console/insights").text == "<div id=root></div>"  # client-side route
    assert client.get("/widget").status_code == 200
    assert client.get("/demo-store.html").text == "store"
    asset = client.get("/assets/app-1234.js")
    assert "immutable" in asset.headers["cache-control"]
    assert client.get("/healthz").json()["status"] == "ok"  # API routes still win
    assert client.get("/nope").status_code == 404
    assert client.get("/%2e%2e/secret.txt").status_code == 404  # no escaping dist
    assert client.get("/%5c%5cevil-host%5cshare%5cx").status_code == 404  # UNC on Windows
    assert client.get("/C:%5cWindows%5cwin.ini").status_code == 404


def test_without_a_build_nothing_is_mounted(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, web_dist_dir=tmp_path / "missing")  # type: ignore[call-arg]
    assert TestClient(create_app(settings)).get("/").status_code == 404


# ---------------------------------------------------------------- graceful shutdown


def test_draining_waits_for_turns_and_refuses_new_ones() -> None:
    import threading

    inflight = InFlight()
    entered, release = threading.Event(), threading.Event()

    def turn() -> None:
        with inflight.track():
            entered.set()
            release.wait(5)

    worker = threading.Thread(target=turn)
    worker.start()
    entered.wait(5)
    assert inflight.drain(0.05) is False  # still running after the grace period
    with pytest.raises(ShuttingDownError), inflight.track():
        pass
    release.set()
    worker.join(5)
    assert inflight.drain(1) is True
    assert inflight.count == 0


def test_a_draining_server_answers_503_and_isnt_ready(
    sessions: sessionmaker[Session], llm: ScriptedLLM, commerce: CommerceClient
) -> None:
    client = _client(sessions, llm, commerce)
    cid = client.post("/conversations", json={}).json()["id"]
    client.app.state.inflight.drain(0)  # type: ignore[attr-defined]
    resp = client.post(f"/conversations/{cid}/messages", json={"text": "hello"})
    assert resp.status_code == 503
    assert resp.headers["retry-after"] == "5"
    assert client.get("/readyz").status_code == 503
