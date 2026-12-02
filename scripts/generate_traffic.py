"""Fill the Baton database with realistic demo traffic for the Watchtower and Insights pages.

    uv run python -m scripts.generate_traffic --n 200            # offline, free, deterministic
    uv run python -m scripts.generate_traffic --n 200 --days 30  # spread over 30 days
    uv run python -m scripts.generate_traffic --n 100 --live     # fresh personas (costs money)

Offline it replays real simulated conversations (`data/traffic/pool.jsonl.gz`: Part 05
personas talking to the real agent, with their traces) in a random mix. Each one is assigned a
channel (web 60%, email 25%, SMS 15%; non-English personas stay on web) and a start time on a
day in the range (more during business hours), and its turns are spaced by the recorded
latency plus customer think time. About 70% of escalated conversations get a teammate's reply
and are resolved, so the automated resolution rate differs from the resolution rate, as it
would in production.

`--live` runs the Part 05 suite with the real model instead (one run per scenario, repeated
until there are enough) and replays those: about $0.13 per conversation.

Then Watchtower scores every conversation (the LLM rubric too, if ANTHROPIC_API_KEY is set)
and the topics are clustered. Earlier generated traffic is deleted first unless `--keep`;
conversations from real chats are never touched. Uses DATABASE_URL and migrates it to head.
"""

import argparse
import math
import random
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from baton.aop.compiler import compile_aops
from baton.api.logging import configure_logging
from baton.config import REPO_ROOT, Settings, get_settings
from baton.db.models import Conversation, Message, Trace
from baton.db.session import make_engine, make_session_factory, session_scope
from baton.llm import get_embedder
from baton.sim.fixtures import FIXTURE_SPECS
from baton.watchtower.factory import build_llm, build_watchtower
from baton.watchtower.topics import cluster_topics
from scripts.traffic_pool import POOL, load_pool, records

CHANNEL_WEIGHTS = {"web": 0.60, "email": 0.25, "sms": 0.15}
TEAMMATE_RESOLVES = 0.7
TRAFFIC_MARK = "traffic"  # message meta key that marks generated conversations
TEAMMATES = ("Sam", "Priya", "Jordan", "Mei")
# Hour-of-day weights (UTC, 0-23): quiet nights, busy late morning and evening.
HOUR_WEIGHTS = [1, 1, 1, 1, 1, 2, 3, 5, 7, 9, 10, 10, 9, 9, 8, 8, 8, 9, 10, 9, 7, 5, 3, 2]


def migrate(url: str) -> None:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))  # configparser escaping
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")


def delete_generated(sessions: sessionmaker[Session]) -> int:
    with session_scope(sessions) as session:
        marked = {
            cid
            for cid, meta in session.execute(select(Message.conversation_id, Message.meta))
            if isinstance(meta, dict) and meta.get(TRAFFIC_MARK)
        }
        for cid in marked:
            session.execute(delete(Conversation).where(Conversation.id == cid))
    return len(marked)


def _start_time(rng: random.Random, first_day: date, days: int) -> datetime:
    day = first_day + timedelta(days=rng.randrange(days))
    hour = rng.choices(range(24), weights=HOUR_WEIGHTS)[0]
    return datetime(
        day.year, day.month, day.day, hour, rng.randrange(60), rng.randrange(60), tzinfo=UTC
    )


def insert_conversation(
    session: Session,
    record: dict[str, object],
    channel: str,
    start: datetime,
    rng: random.Random,
    now: datetime,
) -> str:
    turns = record["turns"]
    assert isinstance(turns, list)
    fixture = record.get("fixture")
    customer_ref = (
        FIXTURE_SPECS[fixture].customer_id
        if isinstance(fixture, str) and fixture in FIXTURE_SPECS
        else None
    )
    first_text = str(turns[0]["customer"])
    convo = Conversation(
        channel=channel,
        status=str(record["end_status"]),
        customer_ref=customer_ref,
        subject=(first_text[:60] if channel == "email" else None),
        created_at=start,
        updated_at=start,
    )
    session.add(convo)
    session.flush()
    clock = start
    last = start
    for i, turn in enumerate(turns, start=1):
        meta = {TRAFFIC_MARK: True, "source": record.get("source")} if i == 1 else None
        session.add(
            Message(
                conversation_id=convo.id,
                role="customer",
                content=turn["customer"],
                meta=meta,
                created_at=clock,
            )
        )
        trace = dict(turn["trace"])
        trace.update(conversation_id=convo.id, channel=channel, turn=i)
        latency = float(trace.get("latency_ms") or 1500.0) / 1000
        reply_at = clock + timedelta(seconds=latency)
        session.add(Trace(conversation_id=convo.id, payload=trace, created_at=reply_at))
        if turn.get("replied") and turn.get("agent"):
            session.add(
                Message(
                    conversation_id=convo.id,
                    role="agent",
                    content=turn["agent"],
                    created_at=reply_at,
                )
            )
        last = reply_at
        clock = reply_at + timedelta(seconds=rng.randint(20, 120))  # the customer reads and types

    # A teammate picks up most handoffs, unless it only just happened.
    if (
        convo.status == "escalated"
        and last < now - timedelta(hours=2)
        and rng.random() < TEAMMATE_RESOLVES
    ):
        name = rng.choice(TEAMMATES)
        last += timedelta(minutes=rng.randint(5, 90))
        text = (
            f"Hi, this is {name} from the Northwind team. "
            "I've looked into this and sorted it for you."
        )
        session.add(
            Message(
                conversation_id=convo.id,
                role="human_agent",
                content=text,
                meta={"operator": name},
                created_at=last,
            )
        )
        convo.status = "resolved"
    convo.updated_at = last
    return convo.id


@dataclass
class TrafficReport:
    inserted: int
    deleted: int
    scored: int | None = None
    flags: int = 0
    rubric: str = ""
    topics: list[str] = field(default_factory=list)
    ids: list[str] = field(default_factory=list)


def live_pool(settings: Settings, n: int) -> list[dict[str, object]]:
    from baton.sim.runner import RunOptions, run_suite
    from baton.sim.suite import load_suite

    suite = settings.sim_suite_dir
    runs = max(1, math.ceil(n / len(load_suite(suite))))
    print(f"live: running the suite {runs}x with the real model (about ${0.13 * n:.0f})...")
    with tempfile.TemporaryDirectory() as tmp:
        run, path = run_suite(settings, RunOptions(suite=suite, runs=runs, out_dir=Path(tmp)))
        print(f"live: {run.totals.conversations} conversations, ${run.totals.sim_cost_usd:.2f}")
        return list(records([path]))


def generate(
    settings: Settings,
    n: int,
    days: int,
    seed: int,
    *,
    pool_path: Path = POOL,
    keep: bool = False,
    live: bool = False,
    score: bool = True,
    topics: bool = True,
    offline: bool = False,
    now: datetime | None = None,
) -> TrafficReport:
    """`offline=True` never calls the model, even with a key: deterministic scores only and
    keyword topic names (the nightly demo reset uses it, so it costs nothing)."""
    now = now or datetime.now(UTC)
    sessions = make_session_factory(make_engine(settings.database_url))
    deleted = 0 if keep else delete_generated(sessions)
    pool = live_pool(settings, n) if live else load_pool(pool_path)
    if not pool:
        raise SystemExit("the conversation pool is empty")
    rng = random.Random(seed)
    first_day = (now - timedelta(days=days)).date()
    ids: list[str] = []
    with session_scope(sessions) as session:
        for _ in range(n):
            record = rng.choice(pool)
            channel = (
                "web"
                if record.get("language")
                else rng.choices(list(CHANNEL_WEIGHTS), weights=list(CHANNEL_WEIGHTS.values()))[0]
            )
            start = _start_time(rng, first_day, days)
            ids.append(insert_conversation(session, record, channel, start, rng, now))

    report = TrafficReport(inserted=len(ids), deleted=deleted, ids=ids)
    llm = None if offline else build_llm(settings)
    if score:
        bundle = compile_aops(settings.aops_dir, prompts_dir=settings.prompts_dir)
        watchtower = build_watchtower(
            settings, sessions, bundle, llm=llm, use_rubric=llm is not None
        )
        watchtower.clock = lambda: now
        outcomes = watchtower.score_pending(limit=len(ids) + 1000)
        report.scored = len(outcomes)
        report.rubric = "llm" if watchtower.rubric else "skipped (no ANTHROPIC_API_KEY)"
        report.flags = sum(len(o.new_flags) for o in outcomes)
    if topics:
        clustered = cluster_topics(
            sessions, get_embedder(settings), llm, prompts_dir=settings.prompts_dir
        )
        if clustered:
            report.topics = [f"{c['label']} ({c['size']})" for c in clustered.clusters]
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--n", type=int, default=200, help="conversations to generate")
    parser.add_argument("--days", type=int, default=14, help="spread over the last N days")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--keep", action="store_true", help="keep earlier generated traffic")
    parser.add_argument("--live", action="store_true", help="run fresh personas (costs money)")
    parser.add_argument("--no-score", action="store_true", help="don't run Watchtower")
    parser.add_argument("--no-topics", action="store_true", help="don't cluster topics")
    args = parser.parse_args(argv)
    if args.n < 1 or args.days < 1:
        print("--n and --days must be positive", file=sys.stderr)
        return 2
    configure_logging("WARNING")  # one line per scored conversation is noise here
    settings = get_settings()
    migrate(settings.database_url)
    report = generate(
        settings,
        args.n,
        args.days,
        args.seed,
        keep=args.keep,
        live=args.live,
        score=not args.no_score,
        topics=not args.no_topics,
    )
    print(f"deleted {report.deleted} earlier generated conversations")
    print(f"inserted {report.inserted} conversations over {args.days} days")
    if report.scored is not None:
        print(f"watchtower: scored {report.scored}, {report.flags} flags, rubric {report.rubric}")
    for topic in report.topics:
        print(f"  topic: {topic}")
    print("open http://localhost:5173/console/insights and /console/watchtower (scripts.dev)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
