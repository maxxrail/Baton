"""SQLAlchemy models for Baton's own data: conversations, messages, traces and AOP versions.

Only portable column types are used so the same schema works on SQLite (dev/tests) and
Postgres (production). Enums are stored as plain strings with a CHECK constraint.
"""

import enum
import uuid
from datetime import UTC, date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Dialect,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return uuid.uuid4().hex


class UTCDateTime(TypeDecorator[datetime]):
    """A timezone-aware UTC datetime on every database.

    Postgres returns aware datetimes but SQLite returns naive ones; this makes both aware, so
    comparisons never break on only one of them. Naive inputs are rejected.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime; use an aware UTC datetime")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Base(DeclarativeBase):
    pass


class ConversationStatus(enum.StrEnum):
    OPEN = "open"
    ESCALATED = "escalated"
    RESOLVED = "resolved"


class MessageRole(enum.StrEnum):
    CUSTOMER = "customer"
    AGENT = "agent"
    HUMAN_AGENT = "human_agent"
    SYSTEM = "system"


def _in_check(column: str, values: type[enum.StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        CheckConstraint(_in_check("status", ConversationStatus), name="ck_conversations_status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    channel: Mapped[str] = mapped_column(String(32))
    customer_ref: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(16), default=ConversationStatus.OPEN.value)
    # The runtime's `ConversationState` as JSON (see baton.runtime.state). None until first turn.
    state: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    # Set while a turn is running so two turns on one conversation can't interleave
    # (see baton.runtime.state.acquire_turn). Expires so a crashed turn can't wedge it.
    turn_lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # Where replies go on channels we push to: the customer's email address or phone number
    # (None for web, which pulls over its WebSocket). `subject` is the email thread's subject.
    contact: Mapped[str | None] = mapped_column(String(254), nullable=True, index=True)
    subject: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation", order_by="Message.id", cascade="all, delete-orphan"
    )
    traces: Mapped[list["Trace"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan"
    )


class Message(Base):
    """A message in a conversation.

    The integer id is the message order. Timestamps can't be used for that because several
    messages in one turn can share a clock tick (Windows ticks every ~15 ms).
    """

    __tablename__ = "messages"
    __table_args__ = (CheckConstraint(_in_check("role", MessageRole), name="ck_messages_role"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    # Channel details, e.g. {"citations": [...]} on agent replies, the email Message-ID, or
    # the operator who wrote a human_agent message.
    meta: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class Trace(Base):
    """One agent turn's debug record. `payload` shape is defined by the runtime (Part 02)."""

    __tablename__ = "traces"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    message_id: Mapped[int | None] = mapped_column(
        ForeignKey("messages.id", ondelete="SET NULL"), nullable=True
    )
    payload: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    conversation: Mapped[Conversation] = relationship(back_populates="traces")


class AOPVersion(Base):
    """One distinct compiled version of an AOP.

    A row is added only when an AOP's source hash or the step-prompt template version is new,
    so recompiling unchanged files writes nothing. `version` is the author's frontmatter
    version; `source_hash` tells apart edits made without bumping it. `compiled` is the full
    `CompiledAOP` as JSON (step prompts included), so a trace's (aop_id, source_hash,
    step_prompt_version) replays against exactly what the agent saw.
    """

    __tablename__ = "aop_versions"
    __table_args__ = (
        UniqueConstraint(
            "aop_id", "source_hash", "step_prompt_version", name="uq_aop_versions_compiled"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    aop_id: Mapped[str] = mapped_column(String(64), index=True)
    version: Mapped[int] = mapped_column(Integer)
    source_hash: Mapped[str] = mapped_column(String(64))
    step_prompt_version: Mapped[str] = mapped_column(String(80))
    compiled: Mapped[dict[str, object]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class KBChunk(Base):
    """One chunk of a help-center article, with its embedding (see baton.knowledge.ingest).

    `content_hash` covers everything that goes into the embedding (heading path, text and the
    embedder's name), so re-ingesting skips chunks whose hash is unchanged. `embedding` is the
    raw float32 vector bytes; `embedder` says which model produced it.
    """

    __tablename__ = "kb_chunks"
    # Never reuse ids (SQLite reuses rowids without AUTOINCREMENT): conversation state keeps
    # chunk ids between turns, and a re-ingest must not make an old id point at new text.
    __table_args__ = ({"sqlite_autoincrement": True},)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    article_id: Mapped[str] = mapped_column(String(100), index=True)
    chunk_index: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(50))
    heading_path: Mapped[list[str]] = mapped_column(JSON)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[bytes] = mapped_column(LargeBinary)
    embedder: Mapped[str] = mapped_column(String(100))
    content_hash: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class ChannelThread(Base):
    """An external thread id that maps to a conversation, so a reply lands in the same one.

    Email stores every Message-ID it sees or sends (`in_reply_to` is looked up here). Keys are
    unique per channel; a conversation can have many.
    """

    __tablename__ = "channel_threads"
    __table_args__ = (UniqueConstraint("channel", "thread_key", name="uq_channel_threads_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    channel: Mapped[str] = mapped_column(String(32))
    thread_key: Mapped[str] = mapped_column(String(300))
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class SmsOptOut(Base):
    """A phone number that texted STOP. Nothing is sent to it until it texts START."""

    __tablename__ = "sms_opt_outs"

    phone: Mapped[str] = mapped_column(String(32), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


# ---------------------------------------------------------------- Watchtower (Part 06)


class FlagStatus(enum.StrEnum):
    OPEN = "open"
    CONFIRMED = "confirmed"
    FALSE_POSITIVE = "false_positive"


class FlagSeverity(enum.StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ConversationScore(Base):
    """One scorer's result for one conversation, as of one message.

    Scoring is idempotent: the unique key is (conversation, scorer, scorer version, last
    message scored). Scoring the same conversation again with the same scorer version is a
    no-op; a new prompt version (or new messages) adds a row and keeps the old ones, so scores
    from before and after a prompt change can be compared.
    """

    __tablename__ = "conversation_scores"
    __table_args__ = (
        UniqueConstraint(
            "conversation_id",
            "scorer",
            "scorer_version",
            "through_message_id",
            name="uq_conversation_scores_version",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    scorer: Mapped[str] = mapped_column(String(32))  # "deterministic" | "rubric"
    scorer_version: Mapped[str] = mapped_column(String(120))
    through_message_id: Mapped[int] = mapped_column(Integer)
    result: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    # Set when the scorer couldn't produce a result (e.g. malformed model output). The row
    # still counts as "scored" so a broken conversation isn't retried forever.
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class Flag(Base):
    """A Watchtower rule that fired on a conversation, and its review.

    One flag per (conversation, rule): re-scoring re-evaluates the rule but never duplicates
    the flag or loses its review.
    """

    __tablename__ = "flags"
    __table_args__ = (
        UniqueConstraint("conversation_id", "rule_id", name="uq_flags_rule"),
        CheckConstraint(_in_check("status", FlagStatus), name="ck_flags_status"),
        CheckConstraint(_in_check("severity", FlagSeverity), name="ck_flags_severity"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    rule_id: Mapped[str] = mapped_column(String(64), index=True)
    severity: Mapped[str] = mapped_column(String(16))
    summary: Mapped[str] = mapped_column(String(500))
    # The field values that made the rule fire, e.g. {"rubric.policy_adherence": 2}.
    evidence: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default=FlagStatus.OPEN.value, index=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    exported_to: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class TopicRun(Base):
    """One clustering of first customer messages (see baton.watchtower.topics).

    `clusters` is a list of {cluster, label, named_by, keywords, size, examples}; which
    conversation went where is in `conversation_topics`.
    """

    __tablename__ = "topic_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    params: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    clusters: Mapped[list[dict[str, object]]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class ConversationTopic(Base):
    __tablename__ = "conversation_topics"
    __table_args__ = (
        UniqueConstraint("run_id", "conversation_id", name="uq_conversation_topics_run"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("topic_runs.id", ondelete="CASCADE"), index=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    cluster: Mapped[int] = mapped_column(Integer)


# --------------------------------------------------------------------------- Part 07: auth, usage


class UserRole(enum.StrEnum):
    ADMIN = "admin"  # everything, plus users, API keys and paid actions (simulation reruns)
    AGENT = "agent"  # the inbox, conversations, traces, Watchtower review, insights


class User(Base):
    """A console user. Passwords are argon2id hashes (`baton.api.passwords`)."""

    __tablename__ = "users"
    __table_args__ = (CheckConstraint(_in_check("role", UserRole), name="ck_users_role"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(40), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), default=UserRole.AGENT.value)
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class UserSession(Base):
    """A console login. The cookie holds a random token; only its SHA-256 is stored, so a
    database leak doesn't hand out live sessions. Logging out deletes the row."""

    __tablename__ = "user_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)


class ApiKey(Base):
    """A key for machine callers (channel webhooks, scripts). Shown once at creation; stored
    as SHA-256 (the key is 32 random bytes, so a slow hash adds nothing). `scopes` lists what
    it may do: `email` (the inbound email webhook), `ops` (operator APIs, as role `agent`)."""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80))
    prefix: Mapped[str] = mapped_column(String(16))  # shown in listings, e.g. "bk_3f9a1c"
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    scopes: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_by: Mapped[str] = mapped_column(String(120))  # a user, or key:<name>
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class DailyUsage(Base):
    """LLM tokens used per UTC day, against `DAILY_TOKEN_BUDGET` (`baton.runtime.budget`)."""

    __tablename__ = "daily_usage"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    tokens: Mapped[int] = mapped_column(BigInteger, default=0)
