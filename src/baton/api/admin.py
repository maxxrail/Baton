"""Admin endpoints: console users and API keys (role `admin` only).

- `GET /ops/admin/users`, `POST /ops/admin/users` `{username, password, role}`
- `PATCH /ops/admin/users/{id}` `{role?, disabled?, password?}`: disabling or a new password
  ends that user's sessions. An admin can't disable or demote themselves (no lock-out).
- `GET /ops/admin/api-keys`, `POST /ops/admin/api-keys` `{name, scopes}` -> the key, once
- `DELETE /ops/admin/api-keys/{id}` revokes it (the row stays, for the audit trail)

The same operations are on the command line as `baton-admin` (`baton.api.admin_cli`), which is
how the first user is made when BATON_ADMIN_* isn't used.
"""

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from baton.api.auth import (
    Admin,
    Scope,
    create_api_key,
    create_user,
    end_user_sessions,
)
from baton.api.deps import SessionsDep
from baton.api.passwords import WeakPasswordError, hash_password
from baton.db.models import ApiKey, User, UserRole

router = APIRouter(prefix="/ops/admin", tags=["admin"])


class UserOut(BaseModel):
    id: int
    username: str
    role: UserRole
    disabled: bool
    created_at: datetime
    last_login_at: datetime | None


class UserIn(BaseModel):
    username: str = Field(min_length=2, max_length=40)
    password: str = Field(min_length=1, max_length=256)
    role: UserRole = UserRole.AGENT


class UserPatch(BaseModel):
    role: UserRole | None = None
    disabled: bool | None = None
    password: str | None = Field(default=None, max_length=256)


class ApiKeyOut(BaseModel):
    id: int
    name: str
    prefix: str
    scopes: list[str]
    created_by: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class ApiKeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scopes: list[Scope] = Field(min_length=1)


class NewApiKeyOut(ApiKeyOut):
    key: str = Field(description="shown once; store it now")


def _user_out(u: User) -> UserOut:
    return UserOut(
        id=u.id,
        username=u.username,
        role=UserRole(u.role),
        disabled=u.disabled,
        created_at=u.created_at,
        last_login_at=u.last_login_at,
    )


def _key_out(k: ApiKey) -> ApiKeyOut:
    return ApiKeyOut(
        id=k.id,
        name=k.name,
        prefix=k.prefix,
        scopes=list(k.scopes),
        created_by=k.created_by,
        created_at=k.created_at,
        last_used_at=k.last_used_at,
        revoked_at=k.revoked_at,
    )


@router.get("/users")
def list_users(admin: Admin, sessions: SessionsDep) -> list[UserOut]:
    del admin
    with sessions() as session:
        return [_user_out(u) for u in session.scalars(select(User).order_by(User.id))]


@router.post("/users", status_code=201)
def add_user(body: UserIn, admin: Admin, sessions: SessionsDep) -> UserOut:
    del admin
    with sessions() as session:
        try:
            user = create_user(session, body.username.strip(), body.password, body.role)
        except (ValueError, WeakPasswordError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        session.commit()
        return _user_out(user)


@router.patch("/users/{user_id}")
def update_user(user_id: int, body: UserPatch, admin: Admin, sessions: SessionsDep) -> UserOut:
    with sessions() as session:
        user = session.get(User, user_id)
        if user is None:
            raise HTTPException(status_code=404, detail="user not found")
        self_edit = admin.kind == "user" and user.username == admin.name
        if self_edit and (body.disabled or body.role == UserRole.AGENT):
            raise HTTPException(status_code=409, detail="you can't disable or demote yourself")
        if body.role is not None:
            user.role = body.role.value
        if body.password is not None:
            try:
                user.password_hash = hash_password(body.password)
            except WeakPasswordError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from None
        if body.disabled is not None:
            user.disabled = body.disabled
        if body.disabled or body.password is not None:
            end_user_sessions(session, user.id)
        session.commit()
        return _user_out(user)


@router.get("/api-keys")
def list_keys(admin: Admin, sessions: SessionsDep) -> list[ApiKeyOut]:
    del admin
    with sessions() as session:
        return [_key_out(k) for k in session.scalars(select(ApiKey).order_by(ApiKey.id))]


@router.post("/api-keys", status_code=201)
def add_key(body: ApiKeyIn, admin: Admin, sessions: SessionsDep) -> NewApiKeyOut:
    with sessions() as session:
        row, raw = create_api_key(session, body.name, list(body.scopes), admin.name)
        session.commit()
        return NewApiKeyOut(**_key_out(row).model_dump(), key=raw)


@router.delete("/api-keys/{key_id}", status_code=204)
def revoke_key(key_id: int, admin: Admin, sessions: SessionsDep) -> None:
    del admin
    with sessions() as session:
        row = session.get(ApiKey, key_id)
        if row is None:
            raise HTTPException(status_code=404, detail="API key not found")
        if row.revoked_at is None:
            row.revoked_at = datetime.now(UTC)
            session.commit()
