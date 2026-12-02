"""`baton-admin`: manage console users and API keys from the command line.

    uv run baton-admin create-user alice --role admin       # prompts for the password
    uv run baton-admin set-password alice
    uv run baton-admin disable alice | enable alice
    uv run baton-admin users
    uv run baton-admin create-api-key "email provider" --scope email   # prints the key once
    uv run baton-admin api-keys
    uv run baton-admin revoke-api-key 3

Passwords come from a prompt, or from the environment variable named by `--password-env`
(for scripts and deploy hooks), never from a command-line argument, which would end up in
shell history and process listings.
"""

import argparse
import getpass
import os
import sys
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from baton.api.auth import SCOPES, Scope, create_api_key, create_user, end_user_sessions
from baton.api.passwords import WeakPasswordError, hash_password
from baton.config import get_settings
from baton.db.models import ApiKey, User, UserRole
from baton.db.session import session_scope
from baton.runtime.factory import session_factory_for


def _password(args: argparse.Namespace) -> str:
    if args.password_env:
        value = os.environ.get(args.password_env, "")
        if not value:
            raise SystemExit(f"{args.password_env} is empty")
        return value
    first = getpass.getpass("Password: ")
    if getpass.getpass("Again: ") != first:
        raise SystemExit("passwords don't match")
    return first


def _user(session: Session, username: str) -> User:
    user = session.scalar(select(User).where(User.username == username))
    if user is None:
        raise SystemExit(f"no user {username!r}")
    return user


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="baton-admin", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("create-user")
    p.add_argument("username")
    p.add_argument("--role", choices=[r.value for r in UserRole], default="agent")
    p.add_argument("--password-env", help="read the password from this environment variable")
    p = sub.add_parser("set-password")
    p.add_argument("username")
    p.add_argument("--password-env")
    for name in ("disable", "enable"):
        sub.add_parser(name).add_argument("username")
    sub.add_parser("users")
    p = sub.add_parser("create-api-key")
    p.add_argument("name")
    p.add_argument("--scope", action="append", choices=SCOPES, required=True)
    sub.add_parser("api-keys")
    sub.add_parser("revoke-api-key").add_argument("id", type=int)
    args = parser.parse_args(argv)

    sessions = session_factory_for(get_settings())
    try:
        with session_scope(sessions) as session:
            return _run(args, session)
    except (OperationalError, ProgrammingError):
        print("The database isn't set up: run `uv run alembic upgrade head`.", file=sys.stderr)
        return 2
    except (ValueError, WeakPasswordError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _run(args: argparse.Namespace, s: Session) -> int:
    match args.command:
        case "create-user":
            password = _password(args)
            user = create_user(s, args.username, password, UserRole(args.role))
            print(f"created {user.username} ({user.role})")
        case "set-password":
            user = _user(s, args.username)
            user.password_hash = hash_password(_password(args))
            end_user_sessions(s, user.id)
            print(f"password changed for {user.username}; their sessions were ended")
        case "disable" | "enable":
            user = _user(s, args.username)
            user.disabled = args.command == "disable"
            if user.disabled:
                end_user_sessions(s, user.id)
            print(f"{user.username} {args.command}d")
        case "users":
            for u in s.scalars(select(User).order_by(User.id)):
                state = " (disabled)" if u.disabled else ""
                print(f"{u.id:>4}  {u.username:<20} {u.role:<6}{state}")
        case "create-api-key":
            scopes: list[Scope] = args.scope
            row, raw = create_api_key(s, args.name, scopes, "baton-admin")
            print(
                f"API key {row.id} ({', '.join(row.scopes)}). Store it now; it isn't shown again:"
            )
            print(raw)
        case "api-keys":
            for k in s.scalars(select(ApiKey).order_by(ApiKey.id)):
                state = " REVOKED" if k.revoked_at else ""
                print(f"{k.id:>4}  {k.prefix}...  {k.name:<24} {','.join(k.scopes)}{state}")
        case "revoke-api-key":
            key = s.get(ApiKey, args.id)
            if key is None:
                raise SystemExit(f"no API key {args.id}")
            key.revoked_at = key.revoked_at or datetime.now(UTC)
            print(f"revoked API key {args.id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
