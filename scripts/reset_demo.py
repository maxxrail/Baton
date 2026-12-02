"""Reset the public demo to a clean slate (run nightly by the platform's cron job).

    uv run python -m scripts.reset_demo                 # store + conversations + fresh traffic
    uv run python -m scripts.reset_demo --traffic 0     # leave the dashboards empty

1. The mock store goes back to its seed data (`POST /admin/reset` with
   MOCK_COMMERCE_ADMIN_TOKEN), undoing whatever refunds and cancellations visitors made.
2. Every conversation is deleted, with its messages, traces, scores, flags and topics
   (foreign keys cascade). Console users, API keys and the token-usage history stay.
3. Demo traffic is generated again (`scripts.generate_traffic`, offline: no model calls),
   so the Insights and Watchtower pages have something to show the next visitor.

Exits non-zero if a step fails, so the platform marks the job as failed.
"""

import argparse
import sys

import httpx
from sqlalchemy import delete, func, select

from baton.config import Settings, get_settings
from baton.db.models import Conversation, TopicRun
from baton.db.session import session_scope
from baton.runtime.factory import session_factory_for
from baton.tools.client import normalize_base_url
from scripts.generate_traffic import generate

DEFAULT_TRAFFIC = 200


def reset_store(settings: Settings, http: httpx.Client | None = None) -> str:
    token = (
        settings.mock_commerce_admin_token.get_secret_value()
        if settings.mock_commerce_admin_token
        else ""
    )
    if not token:
        return "store: skipped (MOCK_COMMERCE_ADMIN_TOKEN not set)"
    base = normalize_base_url(settings.mock_commerce_url)
    client = http or httpx.Client(base_url=base, timeout=30)
    resp = client.post("/admin/reset", headers={"X-Admin-Token": token})
    resp.raise_for_status()
    return "store: reset to seed data"


def clear_conversations(settings: Settings) -> int:
    with session_scope(session_factory_for(settings)) as session:
        count = session.scalar(select(func.count()).select_from(Conversation)) or 0
        session.execute(delete(TopicRun))
        session.execute(delete(Conversation))
    return int(count)


def main(argv: list[str] | None = None, *, http: httpx.Client | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--traffic", type=int, default=DEFAULT_TRAFFIC, help="conversations")
    parser.add_argument("--days", type=int, default=14)
    args = parser.parse_args(argv)
    settings = get_settings()
    try:
        print(reset_store(settings, http))
        print(f"conversations: deleted {clear_conversations(settings)}")
        if args.traffic > 0:
            report = generate(settings, args.traffic, args.days, seed=7, offline=True)
            print(f"traffic: {report.inserted} conversations, {report.flags} flags")
    except Exception as exc:  # the job's log says what failed; no stack of secrets
        print(f"demo reset failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
