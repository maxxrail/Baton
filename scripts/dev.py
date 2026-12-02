"""Run the Baton API, the Northwind mock commerce API and the web app (Vite) together.

    uv run python -m scripts.dev              # API :8000, mock store :8300, web :5173
    uv run python -m scripts.dev --keep-data  # don't reseed the mock store
    uv run python -m scripts.dev --reload     # auto-reload on code changes
    uv run python -m scripts.dev --no-web     # skip Vite (e.g. no Node installed)

Then open http://localhost:5173/demo-store.html (chat) and http://localhost:5173/console.

Channel secrets that aren't configured in .env get dev-only defaults here (Twilio auth
token, SMS link secret), injected only into these child processes; a real deployment that
forgets them gets 503s instead. On a local SQLite database that has no console users yet, the
runner also creates a dev admin (`dev` / `dev-console-password`) and a dev API key (`email` +
`ops` scopes) so the console and `scripts.simulate_inbound` work out of the box. A deployed
database gets its first admin from BATON_ADMIN_* instead (see docs/DEPLOY.md).

Works on Windows: plain subprocesses, no shell, Ctrl+C stops everything.
"""

import argparse
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import OperationalError, ProgrammingError

from baton.api.auth import api_key_for, create_api_key, create_user
from baton.config import REPO_ROOT, Settings
from baton.db.models import User, UserRole
from baton.runtime.factory import session_factory_for
from mock_commerce.db import make_session_factory
from mock_commerce.seed import reset_and_seed

BATON_PORT = 8000
MOCK_COMMERCE_PORT = 8300
WEB_PORT = 5173
WEB_DIR = REPO_ROOT / "web"

# Dev-only defaults for secrets .env doesn't set. Never used outside this runner and
# scripts.simulate_inbound.
DEV_TWILIO_TOKEN = "dev-twilio-token"
DEV_LINK_SECRET = "dev-link-secret"
DEV_USER, DEV_PASSWORD = "dev", "dev-console-password"
DEV_API_KEY = "bk_dev-local-key-not-for-production"


def dev_secrets(settings: Settings) -> dict[str, str]:
    """Env vars to add for secrets that aren't configured anywhere."""
    out: dict[str, str] = {}
    if settings.twilio_auth_token is None:
        out["TWILIO_AUTH_TOKEN"] = DEV_TWILIO_TOKEN
    if settings.baton_link_secret is None:
        out["BATON_LINK_SECRET"] = DEV_LINK_SECRET
    return out


def ensure_dev_credentials(settings: Settings) -> list[str]:
    """Dev login and API key on a local SQLite database; returns what was created. Never
    runs against Postgres (a shared or deployed database) and never touches existing users."""
    if not settings.database_url.startswith("sqlite"):
        return []
    created: list[str] = []
    try:
        with session_factory_for(settings)() as session:
            if session.scalar(select(User.id).limit(1)) is None:
                create_user(session, DEV_USER, DEV_PASSWORD, UserRole.ADMIN)
                created.append(f"console login -> {DEV_USER} / {DEV_PASSWORD} (dev only)")
            if api_key_for(session, DEV_API_KEY) is None:
                create_api_key(session, "dev", ["email", "ops"], "scripts.dev", key=DEV_API_KEY)
                created.append("dev API key for scripts.simulate_inbound")
            session.commit()
    except (OperationalError, ProgrammingError):  # SQLite and Postgres say "no table" differently
        print("database not migrated: run `uv run alembic upgrade head`", file=sys.stderr)
    return created


def find_npm() -> str | None:
    found = shutil.which("npm")
    if found:
        return found
    # Node's Windows installer doesn't always reach PATH in every shell.
    candidate = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "nodejs" / "npm.cmd"
    return str(candidate) if candidate.exists() else None


def _vite(npm: str, port: int) -> list[str]:
    return [npm, "run", "dev", "--", "--port", str(port), "--strictPort"]


def _uvicorn(target: str, port: int, reload: bool) -> list[str]:
    cmd = [sys.executable, "-m", "uvicorn", target, "--factory", "--port", str(port)]
    # No uvicorn access log: it prints raw query strings (e.g. ?email=...) without redaction.
    # Baton's middleware logs every request through the redacting structlog pipeline instead.
    cmd += ["--host", "127.0.0.1", "--no-access-log"]
    if reload:
        cmd += ["--reload", "--reload-dir", "src"]
    return cmd


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--keep-data", action="store_true", help="keep the mock store's data")
    parser.add_argument("--reload", action="store_true", help="reload on code changes")
    parser.add_argument("--baton-port", type=int, default=BATON_PORT)
    parser.add_argument("--mock-port", type=int, default=MOCK_COMMERCE_PORT)
    parser.add_argument("--web-port", type=int, default=WEB_PORT)
    parser.add_argument("--no-web", action="store_true", help="don't start the Vite dev server")
    args = parser.parse_args(argv)

    ports = [args.baton_port, args.mock_port] + ([] if args.no_web else [args.web_port])
    busy = [p for p in ports if _port_in_use(p)]
    if busy:
        print(
            f"port(s) {busy} already in use. Stop whatever is using them, or pick others with "
            "--baton-port / --mock-port / --web-port.",
            file=sys.stderr,
        )
        return 2

    npm = None if args.no_web else find_npm()
    web = npm is not None and (WEB_DIR / "node_modules").exists()
    if not args.no_web and not web:
        print(
            "web app skipped: "
            + ("npm not found" if npm is None else "run `cd web && npm install`"),
            file=sys.stderr,
        )

    if not args.keep_data:
        reset_and_seed(make_session_factory())
        print("mock commerce: reset and seeded")

    settings = Settings()
    for line in ensure_dev_credentials(settings):
        print(line)
    secrets = dev_secrets(settings)
    api_env = {**os.environ, **secrets, "BATON_WEB_URL": f"http://localhost:{args.web_port}"}
    procs = [
        subprocess.Popen(_uvicorn("mock_commerce.app:create_app", args.mock_port, args.reload)),
        subprocess.Popen(
            _uvicorn("baton.api.app:create_app", args.baton_port, args.reload), env=api_env
        ),
    ]
    if web and npm:
        web_env = {**os.environ, "BATON_API_URL": f"http://localhost:{args.baton_port}"}
        procs.append(subprocess.Popen(_vite(npm, args.web_port), cwd=WEB_DIR, env=web_env))
    print(f"baton API      -> http://localhost:{args.baton_port}/healthz")
    print(f"mock commerce  -> http://localhost:{args.mock_port}/docs")
    if web:
        print(f"demo store     -> http://localhost:{args.web_port}/demo-store.html")
        print(f"console        -> http://localhost:{args.web_port}/console")
    print("Ctrl+C to stop")
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(0.5)
        return next(p.returncode for p in procs if p.poll() is not None) or 1
    except KeyboardInterrupt:
        return 0
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    sys.exit(main())
