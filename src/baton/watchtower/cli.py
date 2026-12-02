"""Watchtower from the command line.

uv run baton-watchtower score                  # score finished/idle conversations not yet scored
uv run baton-watchtower score --no-rubric      # deterministic scorer only (no model calls)
uv run baton-watchtower topics --days 30       # cluster the last 30 days' first messages
uv run baton-watchtower flags --status open    # list flags
uv run baton-watchtower rules                  # check rules.yaml and print the rules

The API also scores in the background every WATCHTOWER_INTERVAL_S seconds. The LLM rubric and
topic naming run only with ANTHROPIC_API_KEY; without it Watchtower stays offline.
Exit codes: 0 ok, 2 bad input or configuration (e.g. the database isn't migrated).
"""

import argparse
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import OperationalError, ProgrammingError

from baton.aop.compiler import compile_aops
from baton.api.logging import configure_logging
from baton.config import Settings, get_settings
from baton.db.models import Flag
from baton.db.session import make_engine, make_session_factory, session_scope
from baton.llm import get_embedder
from baton.watchtower.factory import build_llm, build_watchtower
from baton.watchtower.rules import RulesError, load_rules
from baton.watchtower.topics import cluster_topics

NOT_MIGRATED = "the database isn't migrated: run `uv run alembic upgrade head`"


def cmd_score(args: argparse.Namespace, settings: Settings) -> int:
    sessions = make_session_factory(make_engine(settings.database_url))
    bundle = compile_aops(settings.aops_dir, prompts_dir=settings.prompts_dir)
    watchtower = build_watchtower(settings, sessions, bundle, use_rubric=not args.no_rubric)
    if watchtower.rubric is None and not args.no_rubric:
        print("rubric: skipped (no ANTHROPIC_API_KEY); deterministic scores only")
    outcomes = watchtower.score_pending(args.limit)
    flags = [rule for o in outcomes for rule in o.new_flags]
    errors = sum(o.rubric_error is not None for o in outcomes)
    print(f"scored {len(outcomes)} conversations, {len(flags)} new flags, {errors} rubric errors")
    for rule in sorted(set(flags)):
        print(f"  {rule}: {flags.count(rule)}")
    return 0


def cmd_topics(args: argparse.Namespace, settings: Settings) -> int:
    sessions = make_session_factory(make_engine(settings.database_url))
    start = datetime.now(UTC) - timedelta(days=args.days)
    clustered = cluster_topics(
        sessions,
        get_embedder(settings),
        build_llm(settings),
        start=start,
        k=args.k,
        prompts_dir=settings.prompts_dir,
    )
    if clustered is None:
        print(f"no conversations in the last {args.days} days")
        return 0
    print(f"topic run {clustered.run_id}:")
    for c in clustered.clusters:
        print(f"  {c['size']:>4}  {c['label']}  ({c['named_by']})")
    return 0


def cmd_flags(args: argparse.Namespace, settings: Settings) -> int:
    sessions = make_session_factory(make_engine(settings.database_url))
    query = select(Flag).order_by(Flag.created_at.desc()).limit(args.limit)
    if args.status:
        query = query.where(Flag.status == args.status)
    with session_scope(sessions) as session:
        flags = list(session.scalars(query))
        for f in flags:
            print(
                f"{f.id:>5}  {f.severity:<6}  {f.status:<14}  {f.rule_id:<20}  {f.conversation_id}"
            )
    if not flags:
        print("no flags")
    return 0


def cmd_rules(_args: argparse.Namespace, _settings: Settings) -> int:
    for rule in load_rules():
        when = " and ".join(str(c) for c in rule.conditions)
        print(f"{rule.id:<22} {rule.severity.value:<6}  {when}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="baton-watchtower", description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("score", help="score conversations that are ready and not yet scored")
    s.add_argument("--limit", type=int, default=500)
    s.add_argument("--no-rubric", action="store_true", help="skip the LLM rubric")
    t = sub.add_parser("topics", help="cluster and name the topics of recent conversations")
    t.add_argument("--days", type=int, default=30)
    t.add_argument("--k", type=int, help="number of topics (default: about sqrt(n/2))")
    f = sub.add_parser("flags", help="list flags")
    f.add_argument("--status", choices=["open", "confirmed", "false_positive"])
    f.add_argument("--limit", type=int, default=50)
    sub.add_parser("rules", help="check rules.yaml and print the rules")
    return parser


COMMANDS = {"score": cmd_score, "topics": cmd_topics, "flags": cmd_flags, "rules": cmd_rules}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging("WARNING")
    try:
        return COMMANDS[args.command](args, get_settings())
    except RulesError as exc:
        print(f"baton-watchtower: rules.yaml: {exc}", file=sys.stderr)
        return 2
    except (OperationalError, ProgrammingError):  # SQLite and Postgres say "no table" differently
        print(f"baton-watchtower: {NOT_MIGRATED}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
