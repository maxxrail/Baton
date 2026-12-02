"""Console auth (Part 07): users with argon2 passwords, revocable session cookies, roles,
API keys, login rate limiting and the first-admin bootstrap."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from baton.api.auth import COOKIE, ensure_admin
from baton.api.passwords import WeakPasswordError, hash_password, verify_password
from baton.config import Settings
from baton.db.models import User, UserSession
from tests.auth_support import (
    ADMIN_PASSWORD,
    ADMIN_USER,
    AGENT_OPS,
    AGENT_PASSWORD,
    AGENT_USER,
    EMAIL_HEADERS,
    OPS,
)
from tests.channels.conftest import Harness


@pytest.fixture(autouse=True)
def _http_console(harness: Harness) -> None:
    """The harness's web URL is https, which marks the cookie Secure; the test client is http."""
    harness.client.app.state.settings.baton_web_url = "http://localhost:5173"  # type: ignore[attr-defined]


def _login(c: TestClient, user: str = AGENT_USER, password: str = AGENT_PASSWORD) -> int:
    return c.post("/ops/login", json={"username": user, "password": password}).status_code


def test_passwords_are_argon2_hashes() -> None:
    stored = hash_password("a long enough password")
    assert stored.startswith("$argon2id$")
    assert "a long enough password" not in stored
    assert verify_password(stored, "a long enough password")
    assert not verify_password(stored, "a long enough passwordX")
    assert not verify_password(None, "anything")  # unknown user: same work, still False
    assert not verify_password("not-a-hash", "x")
    with pytest.raises(WeakPasswordError):
        hash_password("short")


def test_login_sets_an_httponly_strict_cookie_and_logout_revokes_it(harness: Harness) -> None:
    c = harness.client
    assert c.get("/ops/me").status_code == 401
    assert _login(c, password="wrong password") == 401
    assert _login(c, user="nobody") == 401  # same answer: usernames can't be probed
    resp = c.post("/ops/login", json={"username": AGENT_USER, "password": AGENT_PASSWORD})
    assert resp.status_code == 204
    cookie = resp.headers["set-cookie"]
    assert "HttpOnly" in cookie
    assert "SameSite=strict" in cookie
    assert AGENT_PASSWORD not in cookie
    assert c.get("/ops/me").json() == {"name": AGENT_USER, "role": "agent"}
    token = c.cookies.get(COOKIE)
    with harness.sessions() as s:  # only a hash of the token is stored
        stored = s.scalars(select(UserSession.token_hash)).all()
    assert token not in stored
    c.post("/ops/logout")
    # The session row is gone, so replaying the old cookie no longer works.
    c.cookies.set(COOKIE, token or "")
    assert c.get("/ops/me").status_code == 401


def test_expired_sessions_and_disabled_users_are_logged_out(harness: Harness) -> None:
    c = harness.client
    assert _login(c) == 204
    with harness.sessions() as s:
        for row in s.scalars(select(UserSession)):
            row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        s.commit()
    assert c.get("/ops/me").status_code == 401
    assert _login(c) == 204
    with harness.sessions() as s:
        user = s.scalar(select(User).where(User.username == AGENT_USER))
        assert user is not None
        user.disabled = True
        s.commit()
    assert c.get("/ops/me").status_code == 401
    assert _login(c) == 401


def test_repeated_failed_logins_are_rate_limited(harness: Harness) -> None:
    c = harness.client
    for _ in range(10):
        assert _login(c, password="guessing wrong") == 401
    resp = c.post("/ops/login", json={"username": AGENT_USER, "password": AGENT_PASSWORD})
    assert resp.status_code == 429  # even the right password, until the window passes
    assert int(resp.headers["retry-after"]) > 0


def test_a_username_is_limited_across_ips_and_success_does_not_reset(
    harness: Harness,
) -> None:
    """Review finding: the count was per IP and reset on success, so logging into your own
    account between guesses (or rotating IPs) allowed unlimited guesses at someone else's."""
    c = harness.client
    c.app.state.settings.trust_proxy = True  # type: ignore[attr-defined]
    for i in range(10):
        ip = {"X-Forwarded-For": f"198.51.100.{i}"}  # a new address every time
        resp = c.post("/ops/login", json={"username": ADMIN_USER, "password": "guess"}, headers=ip)
        assert resp.status_code == 401
    fresh = {"X-Forwarded-For": "198.51.100.99"}
    good = {"username": ADMIN_USER, "password": ADMIN_PASSWORD}
    assert c.post("/ops/login", json=good, headers=fresh).status_code == 429


def test_the_inbox_socket_ends_when_the_session_does(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    from starlette.websockets import WebSocketDisconnect

    import baton.api.console as console

    monkeypatch.setattr(console, "SESSION_RECHECK_S", 0.05)
    c = harness.client
    assert _login(c) == 204
    token = c.cookies.get(COOKIE) or ""
    assert token
    with c.websocket_connect("/ws/ops") as ws:
        with harness.sessions() as s:  # logged out elsewhere: the session row is gone
            for row in s.scalars(select(UserSession)):
                s.delete(row)
            s.commit()
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 4401


def test_agents_cannot_manage_users_or_keys(harness: Harness) -> None:
    c = harness.client
    assert c.get("/ops/admin/users", headers=AGENT_OPS).status_code == 403
    assert c.get("/ops/conversations", headers=AGENT_OPS).status_code == 200
    assert _login(c) == 204
    assert c.get("/ops/admin/api-keys").status_code == 403
    body = {"username": "eve", "password": "a long enough password", "role": "admin"}
    assert c.post("/ops/admin/users", json=body).status_code == 403


def test_an_email_only_key_cannot_use_operator_apis(harness: Harness) -> None:
    assert harness.client.get("/ops/conversations", headers=EMAIL_HEADERS).status_code == 401


def test_admins_manage_users_and_keys(harness: Harness) -> None:
    c = harness.client
    assert _login(c, ADMIN_USER, ADMIN_PASSWORD) == 204
    weak = {"username": "eve", "password": "short", "role": "agent"}
    assert c.post("/ops/admin/users", json=weak).status_code == 422
    body = {"username": "eve", "password": "a long enough password", "role": "agent"}
    eve = c.post("/ops/admin/users", json=body).json()
    assert eve["role"] == "agent"
    assert c.post("/ops/admin/users", json=body).status_code == 422  # duplicate
    # An admin can't lock themselves out.
    me = next(u for u in c.get("/ops/admin/users").json() if u["username"] == ADMIN_USER)
    assert c.patch(f"/ops/admin/users/{me['id']}", json={"disabled": True}).status_code == 409

    key = c.post("/ops/admin/api-keys", json={"name": "zapier", "scopes": ["email"]}).json()
    assert key["key"].startswith("bk_")
    listed = c.get("/ops/admin/api-keys").json()
    assert all("key" not in k for k in listed)  # shown once, never listed
    payload = {"from": "x@example.com", "text": "hi", "message_id": "<k@m>"}
    headers = {"Authorization": f"Bearer {key['key']}"}
    harness.llm.route_to = "none"
    assert c.post("/channels/email/inbound", json=payload, headers=headers).status_code == 202
    assert c.delete(f"/ops/admin/api-keys/{key['id']}").status_code == 204
    payload["message_id"] = "<k2@m>"
    assert c.post("/channels/email/inbound", json=payload, headers=headers).status_code == 401


def test_changing_a_password_ends_that_users_sessions(harness: Harness) -> None:
    c = harness.client
    assert _login(c) == 204
    users = c.get("/ops/admin/users", headers=OPS).json()
    sam = next(u for u in users if u["username"] == AGENT_USER)
    new = {"password": "a brand new password"}
    assert c.patch(f"/ops/admin/users/{sam['id']}", json=new, headers=OPS).status_code == 200
    assert c.get("/ops/me").status_code == 401
    assert _login(c, AGENT_USER, "a brand new password") == 204


def test_the_first_admin_comes_from_the_environment_once(harness: Harness) -> None:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None, baton_admin_username="root", baton_admin_password="bootstrap password 1"
    )
    # The harness database already has users, so nothing is created or changed.
    assert ensure_admin(harness.sessions, settings) is False
    with harness.sessions() as s:
        for user in s.scalars(select(User)):
            s.delete(user)
        s.commit()
    assert ensure_admin(harness.sessions, settings) is True
    assert ensure_admin(harness.sessions, settings) is False
    assert _login(harness.client, "root", "bootstrap password 1") == 204
    assert harness.client.get("/ops/me").json() == {"name": "root", "role": "admin"}
