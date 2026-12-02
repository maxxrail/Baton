"""The recorded conversation pool the traffic generator replays (`data/traffic/pool.jsonl.gz`).

Each record is one real simulated conversation from a Part 05 live run: the persona's messages,
the agent's replies, and each turn's trace slimmed to what Watchtower and the dashboard read
(model calls and tokens, tool calls without arguments or results, guardrail decisions,
procedure, latency, status, escalation reason, citations). Text was already redacted when the
run was written.

Rebuild it from your own live runs (`evals/reports/sim-*`):

    uv run python -m scripts.traffic_pool --runs sim-20261201-225408 sim-20261201-231742
"""

import argparse
import gzip
import json
import sys
from collections.abc import Iterator
from pathlib import Path

from baton.sim.suite import load_suite

REPO = Path(__file__).resolve().parents[1]
POOL = REPO / "data" / "traffic" / "pool.jsonl.gz"
REPORTS = REPO / "evals" / "reports"
SUITE = REPO / "evals" / "sims"

TRACE_KEYS = (
    "turn",
    "aop_ref",
    "step_before",
    "step_after",
    "latency_ms",
    "status",
    "escalation_reason",
    "reply_source",
    "citations",
    "input_tokens",
    "output_tokens",
    "error",
)
LLM_KEYS = ("purpose", "model", "input_tokens", "output_tokens", "latency_ms", "stop_reason")
TOOL_KEYS = ("name", "ok", "error_code", "blocked_by", "source")
GUARDRAIL_KEYS = ("guardrail", "action", "reason", "tool")


def _pick(d: object, keys: tuple[str, ...]) -> dict[str, object]:
    return {k: d[k] for k in keys if isinstance(d, dict) and k in d}


def _items(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else []


def slim_trace(trace: dict[str, object]) -> dict[str, object]:
    out = _pick(trace, TRACE_KEYS)
    route = trace.get("route")
    out["route"] = {"aop_id": route.get("aop_id")} if isinstance(route, dict) else None
    out["llm_calls"] = [_pick(c, LLM_KEYS) for c in _items(trace.get("llm_calls"))]
    # Arguments and results are dropped: the dashboard and rules need only what ran and how.
    out["tool_calls"] = [
        _pick(c, TOOL_KEYS) | {"args": {}} for c in _items(trace.get("tool_calls"))
    ]
    # "allow" decisions are the bulk of a trace and say nothing; keep what intervened.
    out["guardrails"] = [
        _pick(d, GUARDRAIL_KEYS)
        for d in _items(trace.get("guardrails"))
        if isinstance(d, dict) and d.get("action") != "allow"
    ]
    return out


def records(run_dirs: list[Path]) -> Iterator[dict[str, object]]:
    scenarios = {sc.id: sc for sc in load_suite(SUITE)}
    for run_dir in run_dirs:
        data = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
        if data.get("mode") != "live":
            continue
        for convo in data["conversations"]:
            if convo.get("error") or not convo.get("turns"):
                continue
            sc = scenarios.get(convo["scenario_id"])
            yield {
                "source": f"{run_dir.name}/{convo['scenario_id']}#{convo['run']}",
                "scenario_id": convo["scenario_id"],
                "fixture": sc.persona.fixture if sc else None,
                "language": sc.persona.language if sc else None,
                "end_status": convo["end_status"],
                "turns": [
                    {
                        "customer": t["customer"],
                        "agent": t["agent"],
                        "replied": t["replied"],
                        "trace": slim_trace(t.get("trace") or {}),
                    }
                    for t in convo["turns"]
                ],
            }


def load_pool(path: Path = POOL) -> list[dict[str, object]]:
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--runs", nargs="+", required=True, help="run ids in evals/reports")
    parser.add_argument("--out", default=str(POOL))
    args = parser.parse_args(argv)
    dirs = [REPORTS / r for r in args.runs]
    missing = [d.name for d in dirs if not (d / "results.json").is_file()]
    if missing:
        print(f"not found in {REPORTS}: {', '.join(missing)}", file=sys.stderr)
        return 2
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    # mtime=0: the same input gives byte-identical output, so a rebuild is a clean diff.
    with open(out, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
        for record in records(dirs):
            gz.write(
                (json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
            )
            count += 1
    print(f"{count} conversations -> {out} ({out.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
