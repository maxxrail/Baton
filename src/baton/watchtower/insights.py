"""Dashboard metrics for `/insights/summary` and `/insights/topics`.

Every number is aggregated from `conversation_facts` (the same function the deterministic
scorer stores), over the conversations created in a date range (UTC, both ends inclusive):

- **automated resolution rate**: resolved, never handed to a human, no human message;
- **resolution rate**: status `resolved`, whoever resolved it;
- **escalation rate**: handed to a human at some point; top reasons by escalation category;
- average turns (customer messages), p95 agent-turn latency, estimated cost per conversation;
- conversations per day by channel, a per-procedure table, and Watchtower flag counts.

Rates are fractions in [0, 1]; the console formats them.
"""

from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from baton.db.models import Conversation, ConversationTopic, Flag, Message, TopicRun, Trace
from baton.sim.metrics import percentile
from baton.watchtower.facts import ConversationFacts, TraceRow, conversation_facts
from baton.watchtower.topics import StoredCluster

CHANNELS = ("web", "email", "sms", "cli")
UNROUTED = "(no procedure)"
# A topic is a candidate for a new AOP when most of its conversations matched no procedure.
NEW_AOP_SHARE = 0.5
NEW_AOP_MIN_SIZE = 3


class DateRange(BaseModel):
    start: date
    end: date

    @property
    def start_dt(self) -> datetime:
        return datetime.combine(self.start, time.min, tzinfo=UTC)

    @property
    def end_dt(self) -> datetime:
        """Exclusive: midnight after `end`."""
        return datetime.combine(self.end + timedelta(days=1), time.min, tzinfo=UTC)


class Totals(BaseModel):
    conversations: int
    automated_resolution_rate: float
    resolution_rate: float
    escalation_rate: float
    avg_turns: float
    p95_latency_ms: float
    cost_per_conversation_usd: float
    total_cost_usd: float


class DayCount(BaseModel):
    date: date
    total: int
    by_channel: dict[str, int]


class ReasonCount(BaseModel):
    reason: str
    count: int


class AopRow(BaseModel):
    aop: str
    conversations: int
    automated_resolution_rate: float
    resolution_rate: float
    escalation_rate: float
    avg_turns: float
    flags: int


class RuleCount(BaseModel):
    rule_id: str
    severity: str
    count: int
    open: int


class FlagCounts(BaseModel):
    total: int
    open: int
    confirmed: int
    false_positive: int
    by_rule: list[RuleCount]


class Summary(BaseModel):
    range: DateRange
    totals: Totals
    by_day: list[DayCount]
    escalation_reasons: list[ReasonCount]
    per_aop: list[AopRow]
    flags: FlagCounts


class Topic(BaseModel):
    cluster: int
    label: str
    description: str
    named_by: str
    keywords: list[str]
    examples: list[str]
    conversations: int
    resolution_rate: float
    escalation_rate: float
    automated_resolution_rate: float
    top_aops: list[ReasonCount]
    unrouted_share: float
    new_aop_candidate: bool


class Topics(BaseModel):
    range: DateRange
    run_id: int | None
    run_created_at: datetime | None
    clustered: int
    topics: list[Topic]


def _rate(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def facts_in_range(
    session: Session, rng: DateRange
) -> dict[str, tuple[Conversation, ConversationFacts]]:
    """Facts for every conversation created in the range, loaded in three queries."""
    convos = list(
        session.scalars(
            select(Conversation)
            .where(Conversation.created_at >= rng.start_dt, Conversation.created_at < rng.end_dt)
            .order_by(Conversation.created_at)
        )
    )
    ids = [c.id for c in convos]
    messages: dict[str, list[Message]] = defaultdict(list)
    traces: dict[str, list[TraceRow]] = defaultdict(list)
    for chunk in _chunks(ids, 500):
        for m in session.scalars(
            select(Message).where(Message.conversation_id.in_(chunk)).order_by(Message.id)
        ):
            messages[m.conversation_id].append(m)
        rows = session.execute(
            select(Trace.conversation_id, Trace.payload, Trace.created_at)
            .where(Trace.conversation_id.in_(chunk))
            .order_by(Trace.created_at, Trace.id)
        )
        for cid, payload, created in rows:
            traces[cid].append(TraceRow(dict(payload), created))
    return {c.id: (c, conversation_facts(c, messages[c.id], traces[c.id])) for c in convos}


def _chunks(items: list[str], size: int) -> Iterable[list[str]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


def summary(session: Session, rng: DateRange) -> Summary:
    rows = facts_in_range(session, rng)
    facts = [f for _, f in rows.values()]
    n = len(facts)
    latencies = [lat for f in facts for lat in f.latencies_ms]
    total_cost = sum(f.cost_usd for f in facts)

    days: dict[date, Counter[str]] = {}
    day = rng.start
    while day <= rng.end:
        days[day] = Counter()
        day += timedelta(days=1)
    for convo, _ in rows.values():
        days.setdefault(convo.created_at.date(), Counter())[convo.channel] += 1

    reasons = Counter(f.escalation_category for f in facts if f.escalated and f.escalation_category)

    flag_rows = list(
        session.scalars(
            select(Flag)
            .join(Conversation, Conversation.id == Flag.conversation_id)
            .where(Conversation.created_at >= rng.start_dt, Conversation.created_at < rng.end_dt)
        )
    )
    flags_by_convo = Counter(f.conversation_id for f in flag_rows)
    by_aop: dict[str, list[tuple[str, ConversationFacts]]] = defaultdict(list)
    for cid, (_, f) in rows.items():
        by_aop[f.primary_aop or UNROUTED].append((cid, f))
    per_aop = [
        AopRow(
            aop=aop,
            conversations=len(items),
            automated_resolution_rate=_rate(
                sum(f.automated_resolution for _, f in items), len(items)
            ),
            resolution_rate=_rate(sum(f.status == "resolved" for _, f in items), len(items)),
            escalation_rate=_rate(sum(f.escalated for _, f in items), len(items)),
            avg_turns=_mean([float(f.turns) for _, f in items]),
            flags=sum(flags_by_convo[cid] for cid, _ in items),
        )
        for aop, items in sorted(by_aop.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    ]

    rules: dict[tuple[str, str], list[Flag]] = defaultdict(list)
    for flag in flag_rows:
        rules[(flag.rule_id, flag.severity)].append(flag)
    status = Counter(f.status for f in flag_rows)
    return Summary(
        range=rng,
        totals=Totals(
            conversations=n,
            automated_resolution_rate=_rate(sum(f.automated_resolution for f in facts), n),
            resolution_rate=_rate(sum(f.status == "resolved" for f in facts), n),
            escalation_rate=_rate(sum(f.escalated for f in facts), n),
            avg_turns=_mean([float(f.turns) for f in facts]),
            p95_latency_ms=percentile(latencies, 95),
            cost_per_conversation_usd=round(total_cost / n, 6) if n else 0.0,
            total_cost_usd=round(total_cost, 4),
        ),
        by_day=[
            DayCount(date=d, total=sum(c.values()), by_channel={ch: c[ch] for ch in CHANNELS})
            for d, c in sorted(days.items())
        ],
        escalation_reasons=[ReasonCount(reason=r, count=c) for r, c in reasons.most_common(8)],
        per_aop=per_aop,
        flags=FlagCounts(
            total=len(flag_rows),
            open=status["open"],
            confirmed=status["confirmed"],
            false_positive=status["false_positive"],
            by_rule=sorted(
                (
                    RuleCount(
                        rule_id=r,
                        severity=sev,
                        count=len(fs),
                        open=sum(f.status == "open" for f in fs),
                    )
                    for (r, sev), fs in rules.items()
                ),
                key=lambda rc: (-rc.count, rc.rule_id),
            ),
        ),
    )


def topics(session: Session, rng: DateRange) -> Topics:
    """The latest topic run, with metrics over its conversations that fall in the range."""
    run = session.scalar(select(TopicRun).order_by(TopicRun.id.desc()).limit(1))
    if run is None:
        return Topics(range=rng, run_id=None, run_created_at=None, clustered=0, topics=[])
    rows = facts_in_range(session, rng)
    assigned = session.execute(
        select(ConversationTopic.conversation_id, ConversationTopic.cluster).where(
            ConversationTopic.run_id == run.id
        )
    ).all()
    members: dict[int, list[ConversationFacts]] = defaultdict(list)
    for cid, cluster in assigned:
        if cid in rows:
            members[cluster].append(rows[cid][1])
    out: list[Topic] = []
    for raw in run.clusters:
        c = StoredCluster.model_validate(raw)
        fs = members.get(c.cluster, [])
        n = len(fs)
        unrouted = _rate(sum(f.unrouted for f in fs), n)
        aops = Counter(f.primary_aop or UNROUTED for f in fs)
        out.append(
            Topic(
                cluster=c.cluster,
                label=c.label,
                description=c.description,
                named_by=c.named_by,
                keywords=c.keywords,
                examples=c.examples,
                conversations=n,
                resolution_rate=_rate(sum(f.status == "resolved" for f in fs), n),
                escalation_rate=_rate(sum(f.escalated for f in fs), n),
                automated_resolution_rate=_rate(sum(f.automated_resolution for f in fs), n),
                top_aops=[ReasonCount(reason=a, count=k) for a, k in aops.most_common(3)],
                unrouted_share=unrouted,
                new_aop_candidate=n >= NEW_AOP_MIN_SIZE and unrouted >= NEW_AOP_SHARE,
            )
        )
    out.sort(key=lambda t: (-t.conversations, t.cluster))
    return Topics(
        range=rng,
        run_id=run.id,
        run_created_at=run.created_at,
        clustered=sum(t.conversations for t in out),
        topics=out,
    )


def conversation_count(session: Session, rng: DateRange) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(Conversation)
            .where(Conversation.created_at >= rng.start_dt, Conversation.created_at < rng.end_dt)
        )
        or 0
    )
