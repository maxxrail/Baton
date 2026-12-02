"""Topic insights: what customers contact support about.

Each conversation's first customer message is embedded (stopwords and numbers dropped, since
the default hashing embedder is bag-of-words), clustered with k-means (k-means++ start, fixed
seed, so the same data gives the same clusters), and each cluster is named:

- by the LLM (`prompts/topic_namer.md`, one `name_topics` call for all clusters), when one is
  configured; or
- by its most distinctive words, offline.

A run is stored as a `TopicRun` plus one `ConversationTopic` row per conversation. The insights
API adds volume, resolution and escalation rates per topic, and marks topics where most
conversations matched no procedure as candidates for a new AOP.
"""

import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import numpy.typing as npt
import structlog
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from baton.db.models import Conversation, ConversationTopic, Message, MessageRole, TopicRun
from baton.db.session import session_scope
from baton.llm.client import LLMClient
from baton.llm.embedder import Embedder, tokenize
from baton.llm.types import Msg, ToolSpec
from baton.prompts import load_prompt
from baton.runtime.redact import redact

log = structlog.get_logger("baton.watchtower")

NAMER_PROMPT = "topic_namer"
NAMER_TOOL = "name_topics"
EXAMPLES_PER_CLUSTER = 6
EXAMPLE_CHARS = 200
MAX_K = 12
SEED = 7

# Words that say nothing about the topic (English plus the suite's Spanish and French), and
# "nw" from order numbers.
_STOPWORDS_TEXT = """
a about after again all am an and any are as at be been but by can could did do does for from
get got had has have hello hey hi how i i'm if im in is it it's its just me my no not of on or
our please so some than thank thanks that the their them then there this to up us was we what
when where which who why will with would yes you your hola bonjour el la de que en mi y je le
les mon ma pour un une est
need want wanted like help trying try know find out something anything wondering could
question quick also really one ok okay sure nw com example buenas tardes dias puedes ayudar
quisiera
"""
STOPWORDS = frozenset(_STOPWORDS_TEXT.split())

NAMER_SPEC = ToolSpec(
    name=NAMER_TOOL,
    description="Name every group of customer messages.",
    input_schema={
        "type": "object",
        "properties": {
            "topics": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "cluster": {"type": "integer"},
                        "label": {"type": "string"},
                        "description": {"type": "string"},
                    },
                    "required": ["cluster", "label", "description"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["topics"],
        "additionalProperties": False,
    },
    strict=True,
)

Matrix = npt.NDArray[np.float32]


def content_words(text: str) -> list[str]:
    return [t for t in tokenize(text) if t not in STOPWORDS and not t.isdigit() and len(t) > 1]


def choose_k(n: int) -> int:
    """About sqrt(n/2) clusters: 200 conversations -> 10."""
    if n < 4:
        return 1
    return max(2, min(MAX_K, round(math.sqrt(n / 2))))


def kmeans(x: Matrix, k: int, seed: int = SEED, iterations: int = 50) -> npt.NDArray[np.int64]:
    """Cluster rows of `x` (L2-normalised) by cosine similarity. Returns a label per row."""
    n = x.shape[0]
    if n == 0:
        return np.zeros(0, dtype=np.int64)
    k = max(1, min(k, n))
    rng = np.random.default_rng(seed)
    # k-means++: each next centre is picked with probability ~ squared distance to the nearest.
    centres = [x[rng.integers(n)]]
    for _ in range(1, k):
        sims = np.max(x @ np.stack(centres).T, axis=1)
        dist = np.clip(1.0 - sims, 0.0, None) ** 2
        total = float(dist.sum())
        pick = int(rng.integers(n)) if total == 0 else int(rng.choice(n, p=dist / total))
        centres.append(x[pick])
    c = np.stack(centres)
    labels = np.zeros(n, dtype=np.int64)
    for i in range(iterations):
        new = np.argmax(x @ c.T, axis=1).astype(np.int64)
        if i > 0 and np.array_equal(new, labels):
            break
        labels = new
        for j in range(k):
            members = x[labels == j]
            if len(members):
                centre = members.mean(axis=0)
                norm = float(np.linalg.norm(centre))
                c[j] = centre / norm if norm > 0 else centre
    return labels


def keyword_label(
    texts: Sequence[str], corpus: Counter[str], corpus_docs: int
) -> tuple[str, list[str]]:
    """The cluster's most distinctive words (frequent here, rarer elsewhere)."""
    local: Counter[str] = Counter()
    for t in texts:
        local.update(set(content_words(t)))
    scored = sorted(
        local,
        key=lambda w: (-(local[w] / len(texts) - corpus[w] / corpus_docs), w),
    )
    words = scored[:3]
    return (" / ".join(words) if words else "misc"), scored[:6]


class StoredCluster(BaseModel):
    """One entry of `TopicRun.clusters`."""

    cluster: int
    label: str
    description: str = ""
    named_by: str = ""
    keywords: list[str] = Field(default_factory=list)
    size: int = 0
    examples: list[str] = Field(default_factory=list)


class _Named(BaseModel):
    cluster: int
    label: str = Field(min_length=1, max_length=60)
    description: str = ""


class _Names(BaseModel):
    topics: list[_Named]


def name_with_llm(
    llm: LLMClient, examples: dict[int, list[str]], prompts_dir: Path | None
) -> dict[int, _Named]:
    """One call names every cluster. Missing or malformed names fall back to keywords."""
    prompt = load_prompt(NAMER_PROMPT, prompts_dir)
    groups = []
    for cluster, texts in examples.items():
        lines = "\n".join(f"- {redact(t)[:EXAMPLE_CHARS]}" for t in texts)
        groups.append(f'<group cluster="{cluster}">\n{lines}\n</group>')
    try:
        resp = llm.complete(
            prompt.text,
            [Msg(role="user", content="\n".join(groups))],
            [NAMER_SPEC],
            max_tokens=4000,
        )
        call = next((c for c in resp.tool_calls if c.name == NAMER_TOOL), None)
        names = _Names.model_validate(call.input if call else {})
    except Exception as exc:
        log.warning("topic_naming_failed", error=redact(str(exc))[:300])
        return {}
    return {n.cluster: n for n in names.topics if n.cluster in examples}


@dataclass
class Clustered:
    run_id: int
    clusters: list[dict[str, object]]


def first_messages(
    session: Session, start: datetime | None, end: datetime | None
) -> list[tuple[str, str]]:
    """(conversation id, first customer message) for conversations created in [start, end)."""
    first = (
        select(Message.conversation_id, func.min(Message.id).label("first_id"))
        .where(Message.role == MessageRole.CUSTOMER.value)
        .group_by(Message.conversation_id)
        .subquery()
    )
    query = (
        select(Conversation.id, Message.content)
        .join(first, first.c.conversation_id == Conversation.id)
        .join(Message, Message.id == first.c.first_id)
        .order_by(Conversation.created_at, Conversation.id)
    )
    if start is not None:
        query = query.where(Conversation.created_at >= start)
    if end is not None:
        query = query.where(Conversation.created_at < end)
    return [(cid, text) for cid, text in session.execute(query).all()]


def cluster_topics(
    sessions: sessionmaker[Session],
    embedder: Embedder,
    llm: LLMClient | None = None,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    k: int | None = None,
    prompts_dir: Path | None = None,
) -> Clustered | None:
    """Cluster, name and store. None when there are no conversations to cluster."""
    with session_scope(sessions) as session:
        rows = first_messages(session, start, end)
    if not rows:
        return None
    ids = [cid for cid, _ in rows]
    # Redacted first: keywords and examples are stored and shown, and must not carry PII.
    texts = [redact(text) for _, text in rows]
    cleaned = [" ".join(content_words(t)) or t for t in texts]
    k = k or choose_k(len(rows))
    labels = kmeans(embedder.embed(cleaned), k)

    corpus: Counter[str] = Counter()
    for t in texts:
        corpus.update(set(content_words(t)))
    members: dict[int, list[int]] = {}
    for i, label in enumerate(labels.tolist()):
        members.setdefault(int(label), []).append(i)
    # Number clusters by size, largest first, so cluster 0 is the top topic.
    ordered = sorted(members.values(), key=lambda m: (-len(m), m[0]))
    examples = {c: [texts[i] for i in m[:EXAMPLES_PER_CLUSTER]] for c, m in enumerate(ordered)}
    named = name_with_llm(llm, examples, prompts_dir) if llm is not None else {}

    clusters: list[dict[str, object]] = []
    for c, m in enumerate(ordered):
        fallback, keywords = keyword_label([texts[i] for i in m], corpus, len(texts))
        name = named.get(c)
        clusters.append(
            {
                "cluster": c,
                "label": name.label if name else fallback,
                "description": name.description if name else "",
                "named_by": "llm" if name else "keywords",
                "keywords": keywords,
                "size": len(m),
                "examples": [redact(texts[i])[:EXAMPLE_CHARS] for i in m[:3]],
            }
        )
    with session_scope(sessions) as session:
        run = TopicRun(
            params={
                "k": k,
                "embedder": embedder.name,
                "start": start.isoformat() if start else None,
                "end": end.isoformat() if end else None,
                "conversations": len(rows),
            },
            clusters=clusters,
        )
        session.add(run)
        session.flush()
        for c, m in enumerate(ordered):
            session.add_all(
                ConversationTopic(run_id=run.id, conversation_id=ids[i], cluster=c) for i in m
            )
        run_id = run.id
    return Clustered(run_id, clusters)
