"""Scoring conversations and raising flags.

`Watchtower.score_pending` finds conversations that are ready to score (resolved, escalated,
or idle for `idle` with no new message) and haven't been scored as of their latest message by
the current scorer versions. For each it:

1. computes the deterministic facts (no model call) and stores them;
2. asks the LLM rubric, if one is configured, and stores that (or the error);
3. evaluates the rules on both and adds a flag for each rule that fires.

Every step is idempotent. Scores are keyed on (conversation, scorer, scorer version, last
message id), so running twice does nothing and a prompt change adds new rows next to the old
ones. A flag is keyed on (conversation, rule) and never loses its review when re-scored.

The API runs this in a background thread (`Worker`); `baton-watchtower score` and the traffic
generator call it directly.
"""

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import Select, and_, exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from baton.aop.models import AOPBundle
from baton.db.models import (
    Conversation,
    ConversationScore,
    Flag,
    Message,
    MessageRole,
    Trace,
)
from baton.db.session import session_scope
from baton.knowledge.articles import Article
from baton.runtime.budget import TokenBudget
from baton.runtime.redact import redact
from baton.watchtower.facts import ConversationFacts, TraceRow, conversation_facts
from baton.watchtower.rubric import (
    RubricScorer,
    RubricScores,
    RubricTurn,
    dumps,
    policies_for,
    turn_actions,
)
from baton.watchtower.rules import Rule, evaluate, record_for

log = structlog.get_logger("baton.watchtower")

DETERMINISTIC = "deterministic"
RUBRIC = "rubric"
# Bump when `conversation_facts` changes meaning, so every conversation is scored again.
DETERMINISTIC_VERSION = "facts@2"  # @2: injection_suspected (Part 07)


@dataclass
class Loaded:
    convo: Conversation
    messages: list[Message]
    traces: list[TraceRow]

    @property
    def last_message_id(self) -> int:
        return self.messages[-1].id if self.messages else 0


@dataclass
class ScoreOutcome:
    conversation_id: str
    facts: ConversationFacts | None = None
    rubric: RubricScores | None = None
    rubric_error: str | None = None
    new_scores: list[str] = field(default_factory=list)
    new_flags: list[str] = field(default_factory=list)


def load(session: Session, conversation_id: str) -> Loaded | None:
    convo = session.get(Conversation, conversation_id)
    if convo is None:
        return None
    messages = list(
        session.scalars(
            select(Message).where(Message.conversation_id == conversation_id).order_by(Message.id)
        )
    )
    rows = session.execute(
        select(Trace.payload, Trace.created_at)
        .where(Trace.conversation_id == conversation_id)
        .order_by(Trace.created_at, Trace.id)
    ).all()
    return Loaded(convo, messages, [TraceRow(dict(p), c) for p, c in rows])


def rubric_turns(loaded: Loaded) -> list[RubricTurn]:
    """Group messages into turns (each customer message starts one) and attach each turn's
    trace by its `turn` number. Messages before the first customer message are skipped."""
    by_turn = {t.payload.get("turn"): t.payload for t in loaded.traces}
    turns: list[RubricTurn] = []
    agent: list[str] = []
    human: list[str] = []
    customer: str | None = None

    def close() -> None:
        if customer is None:
            return
        n = len(turns) + 1
        trace = by_turn.get(n)
        turns.append(
            RubricTurn(
                index=n,
                customer=customer,
                agent="\n\n".join(agent),
                human="\n\n".join(human),
                actions=turn_actions(trace) if trace else (),
            )
        )

    for m in loaded.messages:
        if m.role == MessageRole.CUSTOMER.value:
            close()
            customer, agent, human = m.content, [], []
        elif m.role == MessageRole.AGENT.value:
            agent.append(m.content)
        elif m.role == MessageRole.HUMAN_AGENT.value:
            human.append(m.content)
    close()
    return turns


def cited_articles(loaded: Loaded, articles: dict[str, Article]) -> list[Article]:
    ids: list[str] = []
    for t in loaded.traces:
        cited = t.payload.get("citations")
        for article_id in cited if isinstance(cited, list) else []:
            if isinstance(article_id, str) and article_id not in ids:
                ids.append(article_id)
    return [articles[i] for i in ids if i in articles]


def _scored(scorer: str, version: str) -> Select[int]:
    """Correlated subquery: this conversation has a `scorer` score as of its last message.

    Both levels correlate to the outer `conversations` row explicitly: left to auto-correlation,
    the inner `max(messages.id)` (two levels down) took the max over every conversation.
    """
    last = (
        select(func.max(Message.id))
        .where(Message.conversation_id == Conversation.id)
        .correlate(Conversation)
        .scalar_subquery()
    )
    return (
        select(ConversationScore.id)
        .where(
            ConversationScore.conversation_id == Conversation.id,
            ConversationScore.scorer == scorer,
            ConversationScore.scorer_version == version,
            ConversationScore.through_message_id == last,
        )
        .correlate(Conversation)
    )


class Watchtower:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        bundle: AOPBundle,
        rules: list[Rule],
        *,
        rubric: RubricScorer | None = None,
        articles: Sequence[Article] = (),
        idle: timedelta = timedelta(minutes=30),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        budget: TokenBudget | None = None,
    ) -> None:
        """`budget`: the daily token budget shared with the agent. While it's used up the
        rubric is skipped (and not recorded, so it runs once the budget resets)."""
        self.sessions = sessions
        self.budget = budget
        self.bundle = bundle
        self.rules = rules
        self.rubric = rubric
        self.articles = {a.id: a for a in articles}
        self.idle = idle
        self.clock = clock
        self._failed: set[str] = set()

    def _rubric_on(self) -> bool:
        if self.rubric is None:
            return False
        return self.budget is None or not self.budget.exhausted()

    # ------------------------------------------------------------------ which conversations

    def pending(self, limit: int = 100) -> list[str]:
        """Conversations that are done and not yet scored as of their last message by every
        configured scorer, oldest activity first. "Done" is resolved, or quiet for `idle`
        (an escalated conversation is still being handled by a teammate: scoring every message
        of the handoff would pay for a rubric call each time). Conversations whose scoring
        raised in this process are skipped, so a few broken ones can't starve the rest."""
        ready = or_(
            Conversation.status == "resolved",
            Conversation.updated_at <= self.clock() - self.idle,
        )
        has_messages = exists().where(Message.conversation_id == Conversation.id)
        missing = [~exists(_scored(DETERMINISTIC, DETERMINISTIC_VERSION))]
        if self._rubric_on():
            assert self.rubric is not None
            missing.append(~exists(_scored(RUBRIC, self.rubric.version)))
        query = (
            select(Conversation.id)
            .where(ready, has_messages, or_(*missing))
            .order_by(Conversation.updated_at)
            .limit(limit)
        )
        if self._failed:
            query = query.where(Conversation.id.not_in(sorted(self._failed)))
        with session_scope(self.sessions) as session:
            return list(session.scalars(query))

    def score_pending(self, limit: int = 100) -> list[ScoreOutcome]:
        outcomes = []
        for conversation_id in self.pending(limit):
            try:
                outcomes.append(self.score(conversation_id))
            except Exception as exc:
                self._failed.add(conversation_id)  # retried after a restart, not every pass
                log.error(
                    "watchtower_score_failed",
                    conversation_id=conversation_id,
                    error=redact(str(exc))[:300],
                )
        return outcomes

    # ------------------------------------------------------------------ one conversation

    def score(self, conversation_id: str) -> ScoreOutcome:
        outcome = ScoreOutcome(conversation_id)
        with session_scope(self.sessions) as session:
            loaded = load(session, conversation_id)
        if loaded is None or not loaded.messages:
            return outcome
        through = loaded.last_message_id
        facts = conversation_facts(loaded.convo, loaded.messages, loaded.traces)
        outcome.facts = facts
        if self._add_score(
            conversation_id,
            DETERMINISTIC,
            DETERMINISTIC_VERSION,
            through,
            facts.model_dump(mode="json"),
        ):
            outcome.new_scores.append(DETERMINISTIC)

        if self.rubric is not None and self._rubric_on():
            existing = self._existing(conversation_id, RUBRIC, self.rubric.version, through)
            if existing is not None:
                if existing.error is None:
                    outcome.rubric = RubricScores.model_validate(existing.result)
                outcome.rubric_error = existing.error
            else:
                result = self.rubric.score(
                    rubric_turns(loaded),
                    loaded.convo.status,
                    policies_for(self.bundle, facts.aop_refs),
                    cited_articles(loaded, self.articles),
                )
                outcome.rubric, outcome.rubric_error = result.scores, result.error
                if self.budget is not None:
                    self.budget.add(result.input_tokens + result.output_tokens)
                payload = dumps(result.scores) if result.scores else {}
                if result.transient:
                    log.warning(
                        "watchtower_rubric_unavailable",
                        conversation_id=conversation_id,
                        error=result.error,
                    )
                elif self._add_score(
                    conversation_id, RUBRIC, self.rubric.version, through, payload, result.error
                ):
                    outcome.new_scores.append(RUBRIC)

        record = record_for(facts, outcome.rubric, loaded.convo.status, loaded.convo.channel)
        for rule in evaluate(self.rules, record):
            if self._add_flag(conversation_id, rule, record):
                outcome.new_flags.append(rule.id)
        log.info(
            "watchtower_scored",
            conversation_id=conversation_id,
            new_scores=outcome.new_scores,
            new_flags=outcome.new_flags,
            rubric_error=outcome.rubric_error,
        )
        return outcome

    def _existing(
        self, conversation_id: str, scorer: str, version: str, through: int
    ) -> ConversationScore | None:
        with session_scope(self.sessions) as session:
            return session.scalar(
                select(ConversationScore).where(
                    and_(
                        ConversationScore.conversation_id == conversation_id,
                        ConversationScore.scorer == scorer,
                        ConversationScore.scorer_version == version,
                        ConversationScore.through_message_id == through,
                    )
                )
            )

    def _add_score(
        self,
        conversation_id: str,
        scorer: str,
        version: str,
        through: int,
        result: dict[str, object],
        error: str | None = None,
    ) -> bool:
        """Insert a score unless this exact one exists. Returns True if it was new."""
        if self._existing(conversation_id, scorer, version, through) is not None:
            return False
        try:
            with session_scope(self.sessions) as session:
                session.add(
                    ConversationScore(
                        conversation_id=conversation_id,
                        scorer=scorer,
                        scorer_version=version,
                        through_message_id=through,
                        result=result,
                        error=redact(error)[:500] if error else None,
                        created_at=self.clock(),
                    )
                )
        except IntegrityError:  # another worker got there first
            return False
        return True

    def _add_flag(self, conversation_id: str, rule: Rule, record: dict[str, object]) -> bool:
        try:
            with session_scope(self.sessions) as session:
                if session.scalar(
                    select(Flag.id).where(
                        Flag.conversation_id == conversation_id, Flag.rule_id == rule.id
                    )
                ):
                    return False
                now = self.clock()
                session.add(
                    Flag(
                        conversation_id=conversation_id,
                        rule_id=rule.id,
                        severity=rule.severity.value,
                        summary=rule.summary,
                        evidence=rule.evidence(record),
                        created_at=now,
                        updated_at=now,
                    )
                )
        except IntegrityError:
            return False
        return True


class Worker:
    """Scores pending conversations every `interval_s` in a daemon thread (the API's)."""

    def __init__(
        self, watchtower: Callable[[], Watchtower | None], interval_s: float, batch: int
    ) -> None:
        self._watchtower = watchtower
        self.interval_s = interval_s
        self.batch = batch
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="watchtower", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.wait(self.interval_s):
            try:
                watchtower = self._watchtower()
                if watchtower is not None:
                    watchtower.score_pending(self.batch)
            except Exception as exc:
                log.error("watchtower_worker_failed", error=redact(str(exc))[:300])
