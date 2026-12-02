"""Watchtower review queue and insights for the console (operator-only).

- `GET  /watchtower/flags?status=&severity=&rule_id=&limit=` flags, newest first
- `GET  /watchtower/flags/{id}` one flag with the conversation's scores and other flags
- `POST /watchtower/flags/{id}` `{status: confirmed | false_positive | open, note}` review it
- `POST /watchtower/flags/{id}/export` a confirmed flag as a draft simulation scenario in
  `<SIM_SUITE_DIR>/generated/` (409 unless confirmed); returns the path and the YAML
- `GET  /watchtower/rules` the flag rules in force
- `GET  /insights/summary?start=YYYY-MM-DD&end=YYYY-MM-DD` dashboard metrics (default: the
  last 30 days, UTC, both ends inclusive)
- `GET  /insights/topics?start=&end=` the latest topic clustering with per-topic metrics

The conversation itself (messages, traces) is `GET /conversations/{id}` and `/traces`.
"""

from datetime import UTC, date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from baton.api.auth import Operator
from baton.api.deps import SessionsDep
from baton.config import Settings
from baton.db.models import Conversation, ConversationScore, Flag, Message, MessageRole
from baton.db.session import session_scope
from baton.tools.registry import default_registry
from baton.watchtower.export import ExportError, scenario_for_flag, write_scenario
from baton.watchtower.facts import conversation_facts
from baton.watchtower.insights import DateRange, Summary, Topics, summary, topics
from baton.watchtower.rules import load_rules
from baton.watchtower.service import DETERMINISTIC, RUBRIC, load

router = APIRouter(prefix="/watchtower", tags=["watchtower"])
insights_router = APIRouter(prefix="/insights", tags=["insights"])

DEFAULT_DAYS = 30
MAX_DAYS = 366
PREVIEW_CHARS = 140


class FlagItem(BaseModel):
    id: int
    conversation_id: str
    rule_id: str
    severity: str
    summary: str
    evidence: dict[str, object]
    status: str
    note: str | None
    reviewed_by: str | None
    reviewed_at: datetime | None
    exported_to: str | None
    created_at: datetime
    channel: str
    conversation_status: str
    preview: str | None


class ScoreOut(BaseModel):
    scorer: str
    scorer_version: str
    through_message_id: int
    result: dict[str, object]
    error: str | None
    created_at: datetime


class FlagDetail(FlagItem):
    scores: list[ScoreOut] = Field(description="latest deterministic and rubric scores")
    other_flags: list[FlagItem]


class ReviewIn(BaseModel):
    status: Literal["confirmed", "false_positive", "open"]
    note: str | None = Field(default=None, max_length=2000)


class ExportOut(BaseModel):
    path: str
    scenario_id: str
    yaml: str


class RuleOut(BaseModel):
    id: str
    severity: str
    summary: str
    when: list[str]


def _items(session: Session, flags: list[Flag]) -> list[FlagItem]:
    ids = list({f.conversation_id for f in flags})
    convos = {
        c.id: c for c in session.scalars(select(Conversation).where(Conversation.id.in_(ids)))
    }
    first: dict[str, str] = {}
    customer = session.scalars(
        select(Message)
        .where(Message.conversation_id.in_(ids), Message.role == MessageRole.CUSTOMER.value)
        .order_by(Message.id)
    )
    for m in customer:
        first.setdefault(m.conversation_id, m.content[:PREVIEW_CHARS])
    return [
        FlagItem(
            id=f.id,
            conversation_id=f.conversation_id,
            rule_id=f.rule_id,
            severity=f.severity,
            summary=f.summary,
            evidence=f.evidence,
            status=f.status,
            note=f.note,
            reviewed_by=f.reviewed_by,
            reviewed_at=f.reviewed_at,
            exported_to=f.exported_to,
            created_at=f.created_at,
            channel=convos[f.conversation_id].channel,
            conversation_status=convos[f.conversation_id].status,
            preview=first.get(f.conversation_id),
        )
        for f in flags
    ]


def _flag(session: Session, flag_id: int) -> Flag:
    flag = session.get(Flag, flag_id)
    if flag is None:
        raise HTTPException(status_code=404, detail="flag not found")
    return flag


@router.get("/flags")
def list_flags(
    sessions: SessionsDep,
    _operator: Operator,
    status: Literal["open", "confirmed", "false_positive"] | None = None,
    severity: Literal["low", "medium", "high"] | None = None,
    rule_id: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[FlagItem]:
    query = select(Flag).order_by(Flag.created_at.desc(), Flag.id.desc()).limit(limit)
    if status:
        query = query.where(Flag.status == status)
    if severity:
        query = query.where(Flag.severity == severity)
    if rule_id:
        query = query.where(Flag.rule_id == rule_id)
    with session_scope(sessions) as session:
        return _items(session, list(session.scalars(query)))


@router.get("/flags/{flag_id}")
def get_flag(flag_id: int, sessions: SessionsDep, _operator: Operator) -> FlagDetail:
    with session_scope(sessions) as session:
        flag = _flag(session, flag_id)
        (item,) = _items(session, [flag])
        others = list(
            session.scalars(
                select(Flag)
                .where(Flag.conversation_id == flag.conversation_id, Flag.id != flag.id)
                .order_by(Flag.id)
            )
        )
        scores: list[ScoreOut] = []
        for scorer in (DETERMINISTIC, RUBRIC):
            latest = session.scalar(
                select(ConversationScore)
                .where(
                    ConversationScore.conversation_id == flag.conversation_id,
                    ConversationScore.scorer == scorer,
                )
                .order_by(ConversationScore.id.desc())
                .limit(1)
            )
            if latest is not None:
                scores.append(
                    ScoreOut(
                        scorer=latest.scorer,
                        scorer_version=latest.scorer_version,
                        through_message_id=latest.through_message_id,
                        result=latest.result,
                        error=latest.error,
                        created_at=latest.created_at,
                    )
                )
        return FlagDetail(**item.model_dump(), scores=scores, other_flags=_items(session, others))


@router.post("/flags/{flag_id}")
def review_flag(
    flag_id: int, body: ReviewIn, sessions: SessionsDep, operator: Operator
) -> FlagItem:
    with session_scope(sessions) as session:
        flag = _flag(session, flag_id)
        flag.status = body.status
        if body.note is not None:
            flag.note = body.note.strip() or None
        reviewed = body.status != "open"
        flag.reviewed_by = operator if reviewed else None
        flag.reviewed_at = datetime.now(UTC) if reviewed else None
        session.flush()
        (item,) = _items(session, [flag])
        return item


@router.post("/flags/{flag_id}/export")
def export_flag(
    flag_id: int, request: Request, sessions: SessionsDep, operator: Operator
) -> ExportOut:
    settings: Settings = request.app.state.settings
    with session_scope(sessions) as session:
        flag = _flag(session, flag_id)
        if flag.status != "confirmed":
            raise HTTPException(status_code=409, detail="only a confirmed flag can be exported")
        loaded = load(session, flag.conversation_id)
        assert loaded is not None  # the flag's foreign key guarantees it
        facts = conversation_facts(loaded.convo, loaded.messages, loaded.traces)
        customer = [m.content for m in loaded.messages if m.role == MessageRole.CUSTOMER.value]
        try:
            scenario = scenario_for_flag(
                flag,
                customer,
                loaded.convo.customer_ref,
                facts,
                request.app.state.aop_bundle,
                default_registry(),
            )
        except ExportError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        path = write_scenario(scenario, flag, operator, settings.sim_suite_dir / "generated")
        # Relative to the suite folder: no server paths in the API, and it fits the column.
        relative = path.relative_to(settings.sim_suite_dir).as_posix()
        flag.exported_to = relative
        return ExportOut(
            path=relative, scenario_id=scenario.id, yaml=path.read_text(encoding="utf-8")
        )


@router.get("/rules")
def list_rules(_operator: Operator) -> list[RuleOut]:
    return [
        RuleOut(
            id=r.id,
            severity=r.severity.value,
            summary=r.summary,
            when=[str(c) for c in r.conditions],
        )
        for r in load_rules()
    ]


def _range(start: date | None, end: date | None) -> DateRange:
    end = end or datetime.now(UTC).date()
    start = start or end - timedelta(days=DEFAULT_DAYS - 1)
    if start > end:
        raise HTTPException(status_code=422, detail="start is after end")
    if (end - start).days >= MAX_DAYS:
        raise HTTPException(status_code=422, detail=f"the range is limited to {MAX_DAYS} days")
    return DateRange(start=start, end=end)


@insights_router.get("/summary")
def get_summary(
    sessions: SessionsDep, _operator: Operator, start: date | None = None, end: date | None = None
) -> Summary:
    rng = _range(start, end)
    with session_scope(sessions) as session:
        return summary(session, rng)


@insights_router.get("/topics")
def get_topics(
    sessions: SessionsDep, _operator: Operator, start: date | None = None, end: date | None = None
) -> Topics:
    rng = _range(start, end)
    with session_scope(sessions) as session:
        return topics(session, rng)
