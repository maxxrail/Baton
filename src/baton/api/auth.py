"""Operator auth: console users with roles, session cookies, and API keys for machines.

Users (`users` table) have an argon2id password hash and a role:

- `agent`: the inbox, conversations and traces, takeover/reply, Watchtower review, insights,
  AOPs, simulation reports;
- `admin`: all of that, plus managing users and API keys and anything that spends money
  (re-running a simulation calls the LLM).

Logging in (`POST /ops/login {username, password}`) creates a `user_sessions` row and sets an
HttpOnly, SameSite=Strict cookie holding a random 256-bit token. Only the token's SHA-256 is
stored, so a copy of the database holds no live sessions. Logging out deletes the row, so a
cookie can be revoked (unlike a signed cookie). Sessions expire after
`BATON_SESSION_HOURS`. The cookie also authenticates the console's WebSockets.

API keys (`api_keys` table) are for machines: `Authorization: Bearer bk_...`. Each key has
scopes: `email` (the inbound email webhook), `ops` (operator APIs, acting as an `agent`),
`admin` (acting as an `admin`). Keys are shown once when created (`baton-admin
create-api-key`) and stored as SHA-256.

Cookie-authenticated writes and the inbox WebSocket also check `Origin` against the web app
and the API's own origin. SameSite=Strict stops other *sites*, but not other origins on the
same site (another localhost port, a sibling subdomain); the Origin check covers those.
Requests without an Origin (curl, scripts) are not browsers and are let through.

Failed logins are rate limited per client IP (`baton.api.limits`).
"""

import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import urlsplit

import structlog
from fastapi import Depends, HTTPException, Request, WebSocket
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from baton.api.passwords import hash_password, needs_rehash, verify_password
from baton.config import Settings
from baton.db.models import ApiKey, User, UserRole, UserSession

log = structlog.get_logger("baton.api.auth")

COOKIE = "baton_session"
API_KEY_PREFIX = "bk_"
Scope = Literal["email", "ops", "admin"]
SCOPES: tuple[Scope, ...] = ("email", "ops", "admin")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{2,40}$")


@dataclass(frozen=True)
class Principal:
    """Who is calling: a console user, or an API key acting with its scopes."""

    name: str
    role: UserRole
    kind: Literal["user", "api_key"]

    @property
    def is_admin(self) -> bool:
        return self.role == UserRole.ADMIN


def valid_username(name: str) -> bool:
    return bool(_USERNAME_RE.match(name))


def _sha256(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


# --------------------------------------------------------------------------- users


def create_user(session: Session, username: str, password: str, role: UserRole) -> User:
    """Raises ValueError for a bad username or `WeakPasswordError` for a short password."""
    if not valid_username(username):
        raise ValueError("username: 2-40 letters, digits, '.', '_' or '-'")
    if session.scalar(select(User).where(User.username == username)) is not None:
        raise ValueError(f"user {username!r} already exists")
    user = User(username=username, password_hash=hash_password(password), role=role.value)
    session.add(user)
    session.flush()
    return user


def authenticate_user(session: Session, username: str, password: str) -> User | None:
    user = session.scalar(select(User).where(User.username == username))
    ok = verify_password(user.password_hash if user else None, password)
    if user is None or not ok or user.disabled:
        return None
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    user.last_login_at = _now()
    return user


def ensure_admin(sessions: sessionmaker[Session], settings: Settings) -> bool:
    """Create the first admin from BATON_ADMIN_USERNAME / BATON_ADMIN_PASSWORD when there are
    no users yet (a fresh deploy). Never touches an existing user. Returns True if created."""
    password = (
        settings.baton_admin_password.get_secret_value() if settings.baton_admin_password else ""
    )
    if not settings.baton_admin_username or not password:
        return False
    with sessions() as session:
        if session.scalar(select(User.id).limit(1)) is not None:
            return False
        create_user(session, settings.baton_admin_username, password, UserRole.ADMIN)
        session.commit()
    log.info("bootstrap_admin_created", username=settings.baton_admin_username)
    return True


# --------------------------------------------------------------------------- sessions


def start_session(session: Session, user: User, hours: int) -> str:
    """A new login session; returns the cookie value. Expired sessions are purged here."""
    session.execute(delete(UserSession).where(UserSession.expires_at < _now()))
    token = secrets.token_urlsafe(32)
    session.add(
        UserSession(
            token_hash=_sha256(token), user_id=user.id, expires_at=_now() + timedelta(hours=hours)
        )
    )
    return token


def end_session(session: Session, token: str) -> None:
    session.execute(delete(UserSession).where(UserSession.token_hash == _sha256(token)))


def end_user_sessions(session: Session, user_id: int) -> None:
    """Log a user out everywhere (password change, disable)."""
    session.execute(delete(UserSession).where(UserSession.user_id == user_id))


def user_for_token(session: Session, token: str) -> User | None:
    row = session.get(UserSession, _sha256(token))
    if row is None or row.expires_at <= _now():
        return None
    user = session.get(User, row.user_id)
    return None if user is None or user.disabled else user


# --------------------------------------------------------------------------- API keys


def create_api_key(
    session: Session, name: str, scopes: list[Scope], created_by: str, *, key: str | None = None
) -> tuple[ApiKey, str]:
    """Returns the row and the key (shown once). `key` lets tests use a fixed value."""
    if not scopes or any(s not in SCOPES for s in scopes):
        raise ValueError(f"scopes must be some of {', '.join(SCOPES)}")
    raw = key or API_KEY_PREFIX + secrets.token_urlsafe(32)
    if not raw.startswith(API_KEY_PREFIX):
        raise ValueError(f"API keys start with {API_KEY_PREFIX}")
    row = ApiKey(
        name=name[:80],
        prefix=raw[:10],
        key_hash=_sha256(raw),
        scopes=sorted(set(scopes)),
        created_by=created_by,
    )
    session.add(row)
    session.flush()
    return row, raw


def api_key_for(session: Session, raw: str) -> ApiKey | None:
    if not raw.startswith(API_KEY_PREFIX):
        return None
    row = session.scalar(select(ApiKey).where(ApiKey.key_hash == _sha256(raw)))
    if row is None or row.revoked_at is not None:
        return None
    row.last_used_at = _now()
    return row


def _bearer(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


def _key_principal(key: ApiKey) -> Principal | None:
    if "admin" in key.scopes:
        return Principal(f"key:{key.name}", UserRole.ADMIN, "api_key")
    if "ops" in key.scopes:
        return Principal(f"key:{key.name}", UserRole.AGENT, "api_key")
    return None  # e.g. an `email`-only key can't use operator APIs


# --------------------------------------------------------------------------- origins


def _origin(url: str) -> str | None:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower() if parts.scheme and parts.netloc else None


def origin_allowed(settings: Settings, origin: str | None, own_origin: str) -> bool:
    """A browser request's Origin must be the web app, the public API URL, or this host."""
    if origin is None:
        return True  # not a browser; cookie theft isn't the threat here
    allowed = {
        own_origin.lower(),
        _origin(settings.baton_web_url),
        _origin(settings.baton_public_url),
    }
    return origin.lower() in allowed


# --------------------------------------------------------------------------- dependencies


def _sessions(app_state: object) -> sessionmaker[Session]:
    factory: sessionmaker[Session] = app_state.session_factory()  # type: ignore[attr-defined]
    return factory


def principal_for(
    sessions: sessionmaker[Session], authorization: str | None, cookie: str | None
) -> tuple[Principal | None, bool]:
    """The caller (or None) and whether it came from the session cookie."""
    with sessions() as session:
        bearer = _bearer(authorization)
        if bearer is not None:
            key = api_key_for(session, bearer)
            principal = _key_principal(key) if key else None
            session.commit()  # last_used_at
            return principal, False
        if cookie:
            user = user_for_token(session, cookie)
            if user is not None:
                return Principal(user.username, UserRole(user.role), "user"), True
    return None, False


def require_principal(request: Request) -> Principal:
    """FastAPI dependency: any signed-in operator (user or `ops`/`admin` key), or 401/403."""
    settings: Settings = request.app.state.settings
    principal, by_cookie = principal_for(
        _sessions(request.app.state),
        request.headers.get("authorization"),
        request.cookies.get(COOKIE),
    )
    if principal is None:
        raise HTTPException(status_code=401, detail="log in to the console first")
    own = f"{request.url.scheme}://{request.url.netloc}"
    writes = request.method not in ("GET", "HEAD", "OPTIONS")
    if by_cookie and writes and not origin_allowed(settings, request.headers.get("origin"), own):
        raise HTTPException(status_code=403, detail="cross-origin request refused")
    return principal


def require_admin(principal: Annotated[Principal, Depends(require_principal)]) -> Principal:
    if not principal.is_admin:
        raise HTTPException(status_code=403, detail="admins only")
    return principal


def require_operator(principal: Annotated[Principal, Depends(require_principal)]) -> str:
    """The operator's name, for code that records who did something."""
    return principal.name


def require_api_key_scope(request: Request, scope: Scope) -> ApiKey:
    """For webhooks: a valid, unrevoked API key with `scope`, or 401/403."""
    raw = _bearer(request.headers.get("authorization")) or request.headers.get("x-baton-api-key")
    if not raw:
        raise HTTPException(status_code=401, detail="an API key is required")
    with _sessions(request.app.state)() as session:
        key = api_key_for(session, raw.strip())
        if key is None:
            raise HTTPException(status_code=401, detail="invalid API key")
        if scope not in key.scopes:
            raise HTTPException(status_code=403, detail=f"this key lacks the {scope!r} scope")
        session.commit()
        session.expunge(key)
    return key


def websocket_operator(websocket: WebSocket) -> str | None:
    settings: Settings = websocket.app.state.settings
    principal, by_cookie = principal_for(
        _sessions(websocket.app.state),
        websocket.headers.get("authorization"),
        websocket.cookies.get(COOKIE),
    )
    if principal is None:
        return None
    scheme = "https" if websocket.url.scheme == "wss" else "http"
    own = f"{scheme}://{websocket.url.netloc}"
    if by_cookie and not origin_allowed(settings, websocket.headers.get("origin"), own):
        return None
    return principal.name


def cookie_secure(settings: Settings, request_scheme: str) -> bool:
    """Mark the cookie Secure when the console is served over https, including behind a
    TLS-terminating proxy (where the request itself arrives as plain http)."""
    public = (settings.baton_web_url, settings.baton_public_url)
    return request_scheme == "https" or any(u.startswith("https://") for u in public)


Operator = Annotated[str, Depends(require_operator)]
CurrentPrincipal = Annotated[Principal, Depends(require_principal)]
Admin = Annotated[Principal, Depends(require_admin)]
