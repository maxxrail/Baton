"""Container entrypoint (the Dockerfile's CMD), one image for every process:

    python -m scripts.serve api            # migrate, index the help center, serve the API + web app
    python -m scripts.serve mock-commerce  # the Northwind mock store
    python -m scripts.serve migrate        # only `alembic upgrade head` (a pre-deploy step)

`api` migrates on start: Alembic is idempotent, and a single-instance deploy then needs no
separate step (the Render blueprint also runs `migrate` before each deploy). The help-center
index is incremental, so restarting re-embeds nothing that didn't change.

The API trusts proxy headers only with TRUST_PROXY=true (the platform terminates TLS). It runs
without uvicorn's access log (Baton logs every request itself, redacted), and with a
graceful-shutdown timeout a little longer than SHUTDOWN_GRACE_S so turns in flight can finish
(`baton.runtime.shutdown`).
"""

import argparse
import os
import sys

import uvicorn
from alembic import command
from alembic.config import Config

from baton.config import REPO_ROOT, get_settings
from baton.knowledge.cli import main as kb_main


def migrate() -> None:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    command.upgrade(cfg, "head")


def serve_api(port: int) -> None:
    migrate()
    kb_main(["ingest"])
    settings = get_settings()
    uvicorn.run(
        "baton.api.app:create_app",
        factory=True,
        host="0.0.0.0",  # inside the container; the platform routes to it
        port=port,
        # Behind the platform's proxy only (TRUST_PROXY): X-Forwarded-Proto makes the scheme
        # https. Without it, a client could set X-Forwarded-For and pick its own IP.
        proxy_headers=settings.trust_proxy,
        forwarded_allow_ips="*" if settings.trust_proxy else None,
        access_log=False,
        timeout_graceful_shutdown=int(settings.shutdown_grace_s) + 5,
    )


def serve_mock_commerce(port: int) -> None:
    uvicorn.run(
        "mock_commerce.app:create_app",
        factory=True,
        host="0.0.0.0",
        port=port,
        access_log=False,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "role", choices=["api", "mock-commerce", "migrate"], nargs="?", default="api"
    )
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    args = parser.parse_args(argv)
    if args.role == "migrate":
        migrate()
    elif args.role == "mock-commerce":
        serve_mock_commerce(args.port)
    else:
        serve_api(args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
