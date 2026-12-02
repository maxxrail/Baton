"""Dashboard numbers on generated traffic, checked against independent SQL; topic clustering
on the same traffic with HashingEmbedder + FakeLLM naming."""

import re
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from baton.config import Settings
from baton.db import Base, make_engine, make_session_factory
from baton.llm import FakeLLM, HashingEmbedder, LLMResponse, ToolCall
from baton.watchtower.insights import DateRange, summary, topics
from baton.watchtower.topics import choose_k, cluster_topics, kmeans
from scripts.generate_traffic import TrafficReport, delete_generated, generate
from tests.dbutil import database_url, fresh_engine

NOW = datetime(2026, 11, 30, 18, 0, tzinfo=UTC)
RANGE = DateRange(start=date(2026, 11, 16), end=date(2026, 11, 30))


@pytest.fixture(scope="module")
def traffic(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[sessionmaker[Session], TrafficReport]]:
    url = database_url(tmp_path_factory.mktemp("traffic"))
    engine = make_engine(url)
    Base.metadata.create_all(engine)
    settings = Settings(database_url=url, baton_llm="fake")
    report = generate(settings, 200, 14, 7, now=NOW, topics=False)
    yield make_session_factory(engine), report
    engine.dispose()


def test_generation_scores_everything_offline(
    traffic: tuple[sessionmaker[Session], TrafficReport],
) -> None:
    _, report = traffic
    assert report.inserted == 200
    assert report.scored == 200
    assert report.rubric.startswith("skipped")
    assert report.flags > 0


def _sql(sessions: sessionmaker[Session], query: str) -> list[tuple[object, ...]]:
    """Raw SQL on SQLite or Postgres (CI runs both): JSON fields are written
    `json_extract(t.payload, '$.x')` and become `t.payload->>'x'` on Postgres."""
    with sessions() as s:
        if s.get_bind().dialect.name == "postgresql":
            query = re.sub(r"json_extract\((\w+\.\w+), '\$\.(\w+)'\)", r"(\1->>'\2')", query)
            bounds: dict[str, object] = {"start": RANGE.start_dt, "end": RANGE.end_dt}
        else:
            # Strings in SQLAlchemy's SQLite storage format (no deprecated datetime adapter).
            fmt = "%Y-%m-%d %H:%M:%S.%f"
            bounds = {"start": RANGE.start_dt.strftime(fmt), "end": RANGE.end_dt.strftime(fmt)}
        return [tuple(r) for r in s.execute(text(query), bounds)]


IN_RANGE = "c.created_at >= :start AND c.created_at < :end"
HUMAN = (
    "EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id AND m.role = 'human_agent')"
)
ESCALATED_TRACE = (
    "EXISTS (SELECT 1 FROM traces t WHERE t.conversation_id = c.id AND "
    "(json_extract(t.payload, '$.status') = 'escalated' OR "
    "json_extract(t.payload, '$.escalation_reason') IS NOT NULL))"
)


def test_dashboard_numbers_match_sql(traffic: tuple[sessionmaker[Session], TrafficReport]) -> None:
    sessions, _ = traffic
    with sessions() as s:
        result = summary(s, RANGE)
    t = result.totals

    ((n,),) = _sql(sessions, f"SELECT count(*) FROM conversations c WHERE {IN_RANGE}")
    assert t.conversations == n == 200

    ((resolved,),) = _sql(
        sessions, f"SELECT count(*) FROM conversations c WHERE {IN_RANGE} AND c.status = 'resolved'"
    )
    assert t.resolution_rate == round(resolved / n, 4)

    ((auto,),) = _sql(
        sessions,
        f"SELECT count(*) FROM conversations c WHERE {IN_RANGE} AND c.status = 'resolved' "
        f"AND NOT {HUMAN} AND NOT {ESCALATED_TRACE}",
    )
    assert t.automated_resolution_rate == round(auto / n, 4)
    assert t.automated_resolution_rate < t.resolution_rate  # teammates resolved some handoffs

    ((escalated,),) = _sql(
        sessions,
        f"SELECT count(*) FROM conversations c WHERE {IN_RANGE} "
        f"AND (c.status = 'escalated' OR {ESCALATED_TRACE})",
    )
    assert t.escalation_rate == round(escalated / n, 4)

    ((turns,),) = _sql(
        sessions,
        "SELECT count(*) FROM messages m JOIN conversations c ON c.id = m.conversation_id "
        f"WHERE {IN_RANGE} AND m.role = 'customer'",
    )
    assert t.avg_turns == round(turns / n, 4)

    by_day = _sql(
        sessions,
        f"SELECT date(c.created_at), c.channel, count(*) FROM conversations c WHERE {IN_RANGE} "
        "GROUP BY date(c.created_at), c.channel",
    )
    expected = {(str(d), ch): k for d, ch, k in by_day}
    got = {
        (d.date.isoformat(), ch): k for d in result.by_day for ch, k in d.by_channel.items() if k
    }
    assert got == expected
    assert len(result.by_day) == 15  # every day in the range, empty ones included
    assert sum(d.total for d in result.by_day) == n

    ((flags,),) = _sql(
        sessions,
        "SELECT count(*) FROM flags f JOIN conversations c ON c.id = f.conversation_id "
        f"WHERE {IN_RANGE}",
    )
    assert result.flags.total == flags
    assert sum(r.count for r in result.flags.by_rule) == flags
    assert sum(a.conversations for a in result.per_aop) == n
    assert sum(a.flags for a in result.per_aop) == flags
    assert sum(r.count for r in result.escalation_reasons) <= escalated


def test_the_date_range_filters(traffic: tuple[sessionmaker[Session], TrafficReport]) -> None:
    sessions, _ = traffic
    one_day = DateRange(start=date(2026, 11, 20), end=date(2026, 11, 20))
    ((n,),) = _sql(
        sessions, "SELECT count(*) FROM conversations c WHERE date(c.created_at) = '2026-11-20'"
    )
    with sessions() as s:
        result = summary(s, one_day)
    assert result.totals.conversations == n
    assert [d.date for d in result.by_day] == [date(2026, 11, 20)]
    with sessions() as s:
        empty = summary(s, DateRange(start=date(2025, 1, 1), end=date(2025, 1, 2)))
    assert empty.totals.conversations == 0
    assert empty.totals.resolution_rate == 0.0


def _names(k: int) -> LLMResponse:
    topics = [
        {"cluster": i, "label": f"Topic {i}", "description": f"Customers asking about {i}."}
        for i in range(k)
    ]
    return LLMResponse(
        tool_calls=[ToolCall(id="n", name="name_topics", input={"topics": topics})], model="fake"
    )


def test_topics_cluster_generated_traffic_into_named_clusters(
    traffic: tuple[sessionmaker[Session], TrafficReport],
) -> None:
    sessions, _ = traffic
    k = choose_k(200)
    llm = FakeLLM([_names(k)])
    clustered = cluster_topics(sessions, HashingEmbedder(), llm)
    assert clustered is not None
    assert len(clustered.clusters) == k == 10
    assert all(c["named_by"] == "llm" for c in clustered.clusters)
    assert [c["label"] for c in clustered.clusters] == [f"Topic {i}" for i in range(k)]
    sizes = [int(str(c["size"])) for c in clustered.clusters]
    assert sum(sizes) == 200
    assert sizes == sorted(sizes, reverse=True)  # cluster 0 is the biggest topic
    _, messages, _ = llm.calls[0]
    assert str(messages[0].content).count("<group cluster=") == k

    with sessions() as s:
        result = topics(s, RANGE)
    assert result.run_id == clustered.run_id
    assert result.clustered == 200
    assert {t.label for t in result.topics} == {f"Topic {i}" for i in range(k)}
    for topic in result.topics:
        assert 0 <= topic.resolution_rate <= 1
        assert topic.top_aops


def test_topics_without_a_model_are_named_by_keywords(
    traffic: tuple[sessionmaker[Session], TrafficReport],
) -> None:
    sessions, _ = traffic
    clustered = cluster_topics(sessions, HashingEmbedder(), None, k=4)
    assert clustered is not None
    assert all(c["named_by"] == "keywords" for c in clustered.clusters)
    assert all(c["label"] and c["label"] != "misc" for c in clustered.clusters)


def test_bad_names_fall_back_to_keywords(
    traffic: tuple[sessionmaker[Session], TrafficReport],
) -> None:
    sessions, _ = traffic
    junk = LLMResponse(
        tool_calls=[ToolCall(id="n", name="name_topics", input={"topics": "nope"})], model="fake"
    )
    clustered = cluster_topics(sessions, HashingEmbedder(), FakeLLM([junk]), k=3)
    assert clustered is not None
    assert {c["named_by"] for c in clustered.clusters} == {"keywords"}


def test_unrouted_topics_are_new_aop_candidates(tmp_path: Path) -> None:
    from baton.db.models import ConversationTopic, TopicRun
    from tests.watchtower.support import conversation, trace

    engine = fresh_engine(tmp_path, "b.db")
    sessions = make_session_factory(engine)
    start = datetime(2026, 11, 20, 9, tzinfo=UTC)
    gift = [
        conversation(
            sessions,
            [("customer", f"do you sell gift cards {i}"), ("agent", "Not sure.")],
            [trace(1, aop=None)],
            start=start,
        )
        for i in range(3)
    ]
    ret = conversation(
        sessions, [("customer", "return my mugs"), ("agent", "Sure.")], [trace(1)], start=start
    )
    with sessions() as s:
        run = TopicRun(
            params={},
            clusters=[
                {"cluster": 0, "label": "Gift cards", "size": 3},
                {"cluster": 1, "label": "Returns", "size": 1},
            ],
        )
        s.add(run)
        s.flush()
        s.add_all(ConversationTopic(run_id=run.id, conversation_id=c, cluster=0) for c in gift)
        s.add(ConversationTopic(run_id=run.id, conversation_id=ret, cluster=1))
        s.commit()
        result = topics(s, DateRange(start=date(2026, 11, 20), end=date(2026, 11, 20)))
    by_label = {t.label: t for t in result.topics}
    assert by_label["Gift cards"].new_aop_candidate
    assert by_label["Gift cards"].unrouted_share == 1.0
    assert by_label["Gift cards"].top_aops[0].reason == "(no procedure)"
    assert not by_label["Returns"].new_aop_candidate


def test_kmeans_separates_obvious_groups() -> None:
    emb = HashingEmbedder()
    texts = ["return mugs refund"] * 5 + ["pause soap subscription"] * 5
    labels = kmeans(emb.embed(texts), 2).tolist()
    assert len(set(labels[:5])) == 1
    assert len(set(labels[5:])) == 1
    assert labels[0] != labels[5]
    assert kmeans(emb.embed([]), 3).tolist() == []


def test_regenerating_replaces_only_generated_traffic(tmp_path: Path) -> None:
    from tests.watchtower.support import conversation

    url = database_url(tmp_path, "g.db")
    engine = make_engine(url)
    Base.metadata.create_all(engine)
    sessions = make_session_factory(engine)
    real = conversation(sessions, [("customer", "a real customer")], [])
    settings = Settings(database_url=url, baton_llm="fake")
    generate(settings, 20, 3, 1, now=NOW, score=False, topics=False)
    second = generate(settings, 10, 3, 2, now=NOW, score=False, topics=False)
    assert second.deleted == 20
    with engine.connect() as conn:  # closed, so no transaction is left open
        n = conn.execute(text("SELECT count(*) FROM conversations")).scalar()
    assert n == 11
    assert delete_generated(sessions) == 10
    with sessions() as s:
        assert s.execute(text("SELECT id FROM conversations")).scalars().all() == [real]
