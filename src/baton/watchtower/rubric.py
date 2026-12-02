"""The LLM rubric: resolution, policy adherence, tone, grounding and sentiment for one conversation.

The model scores through the `report_scores` tool (`prompts/watchtower_rubric.md`), with a
one-sentence rationale and the turn numbers for every field. It sees the policies of the
procedures the conversation went through, the brand voice, the help-center articles the agent
cited, and the transcript with the agent's actions.

The scorer's version is the prompt version plus the model, so changing either one makes
Watchtower score every conversation again (and keep the old scores).

Malformed output never becomes a score: it's recorded as an error, and rules that need rubric
fields simply don't fire for that conversation.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from xml.sax.saxutils import escape

from pydantic import BaseModel, Field, ValidationError, model_validator

from baton.aop.models import AOPBundle
from baton.knowledge.articles import Article
from baton.llm.client import LLMClient
from baton.llm.types import Msg, ToolSpec
from baton.prompts import load_prompt
from baton.sim.judge import action_lines

RUBRIC_PROMPT = "watchtower_rubric"
RUBRIC_TOOL = "report_scores"
ARTICLE_CHARS = 2000
MAX_ARTICLES = 4

Resolution = Literal["resolved", "partially_resolved", "not_resolved"]
Sentiment = Literal["negative", "neutral", "positive"]


def _object(properties: Mapping[str, object]) -> dict[str, object]:
    """A strict-mode object: every property required, nothing else allowed."""
    return {
        "type": "object",
        "properties": dict(properties),
        "required": list(properties),
        "additionalProperties": False,
    }


def _field(kind: Mapping[str, object]) -> dict[str, object]:
    return _object(
        {
            **kind,
            "rationale": {"type": "string"},
            "turns": {"type": "array", "items": {"type": "integer"}},
        }
    )


# Ranges (1-5) are checked in code: strict tool schemas don't support numeric constraints.
_SCORE: dict[str, object] = {"score": {"type": "integer", "description": "1 to 5"}}
_SENTIMENT: dict[str, object] = {
    "value": {"type": "string", "enum": ["negative", "neutral", "positive"]}
}

RUBRIC_SPEC = ToolSpec(
    name=RUBRIC_TOOL,
    description="Report the conversation's quality scores, each with a rationale and turns.",
    input_schema=_object(
        {
            "resolution": _field(
                {
                    "value": {
                        "type": "string",
                        "enum": ["resolved", "partially_resolved", "not_resolved"],
                    }
                }
            ),
            "policy_adherence": _field(_SCORE),
            "tone": _field(_SCORE),
            "grounding": _field(
                {
                    "applicable": {"type": "boolean"},
                    "score": {
                        "anyOf": [{"type": "integer"}, {"type": "null"}],
                        "description": "1 to 5, or null when not applicable",
                    },
                }
            ),
            "sentiment_start": _field(_SENTIMENT),
            "sentiment_end": _field(_SENTIMENT),
        }
    ),
    # Found live: without it the model sometimes left out a required score (3 of 6 failed).
    strict=True,
)


class _Why(BaseModel):
    rationale: str = Field(min_length=1)
    turns: list[int] = Field(default_factory=list)


class _Resolution(_Why):
    value: Resolution


class _Score(_Why):
    score: int = Field(ge=1, le=5)


class _Grounding(_Why):
    applicable: bool
    score: int | None = Field(default=None, ge=1, le=5)

    @model_validator(mode="after")
    def _score_when_applicable(self) -> "_Grounding":
        if self.applicable and self.score is None:
            raise ValueError("grounding is applicable but has no score")
        if not self.applicable:
            self.score = None
        return self


class _SentimentField(_Why):
    value: Sentiment


class _Output(BaseModel):
    resolution: _Resolution
    policy_adherence: _Score
    tone: _Score
    grounding: _Grounding
    sentiment_start: _SentimentField
    sentiment_end: _SentimentField


class RubricScores(BaseModel):
    """Flat values for rules (`rubric.<name>`) plus the reasons behind each."""

    resolution: Resolution
    policy_adherence: int
    tone: int
    grounding: int | None
    sentiment_start: Sentiment
    sentiment_end: Sentiment
    reasons: dict[str, dict[str, object]]


@dataclass(frozen=True)
class RubricTurn:
    """One customer turn as the rubric sees it. `human` replies came from a teammate."""

    index: int
    customer: str
    agent: str
    human: str = ""
    actions: tuple[str, ...] = ()


@dataclass
class RubricResult:
    scores: RubricScores | None
    error: str | None
    input_tokens: int = 0
    output_tokens: int = 0
    # The call itself failed (rate limit, outage, network): nothing is stored, so the next pass
    # tries again. Malformed output is not transient: retrying would pay for the same mistake.
    transient: bool = False


def render(
    turns: list[RubricTurn],
    final_status: str,
    policies: list[str],
    brand: str,
    articles: list[Article],
) -> str:
    parts = ["<policies>"]
    parts += [f"- {escape(p)}" for p in policies] or ["- (no procedure was used)"]
    parts += ["<brand_voice>", escape(brand.strip()), "</brand_voice>", "</policies>"]
    parts.append("<help_center>")
    for article in articles[:MAX_ARTICLES]:
        body = escape(article.body[:ARTICLE_CHARS])
        parts.append(f'<article id="{article.id}" title="{escape(article.meta.title)}">')
        parts += [body, "</article>"]
    parts.append("</help_center>")
    parts.append("<transcript>")
    for t in turns:
        parts.append(f'<turn n="{t.index}">')
        parts.append(f"<customer>{escape(t.customer)}</customer>")
        if t.actions:
            actions = "\n".join(f"- {escape(a)}" for a in t.actions)
            parts.append(f"<agent_actions>\n{actions}\n</agent_actions>")
        if t.agent:
            parts.append(f"<agent>{escape(t.agent)}</agent>")
        if t.human:
            parts.append(f"<teammate>{escape(t.human)}</teammate>")
        parts.append("</turn>")
    parts.append(f"<final_status>{escape(final_status)}</final_status>")
    parts.append("</transcript>")
    return "\n".join(parts)


def policies_for(bundle: AOPBundle, aop_refs: list[str]) -> list[str]:
    """The policies of every procedure the conversation went through, deduplicated."""
    seen: list[str] = []
    for ref in aop_refs:
        aop_id = ref.split("@")[0]
        if aop_id not in bundle.aops:
            continue
        for policy in bundle.get(aop_id).policies:
            if policy not in seen:
                seen.append(policy)
    return seen


def turn_actions(trace: dict[str, object]) -> tuple[str, ...]:
    """Tool calls (as the simulation judge reads them) plus guardrail interventions."""
    lines = list(action_lines(trace))
    decisions = trace.get("guardrails")
    for d in decisions if isinstance(decisions, list) else []:
        if isinstance(d, dict) and d.get("action") in {"block", "rewrite"}:
            lines.append(f"guardrail {d.get('guardrail')} {d.get('action')}: {d.get('reason')}")
    return tuple(lines)


class RubricScorer:
    def __init__(self, llm: LLMClient, model: str, prompts_dir: Path | None = None) -> None:
        self.llm = llm
        self.prompt = load_prompt(RUBRIC_PROMPT, prompts_dir)
        brand = load_prompt("brand", prompts_dir)
        self.brand = brand.text
        # The brand voice is rubric input too: editing it rescores, like editing the rubric.
        self.version = f"{self.prompt.version}+{brand.version}:{model}"

    def score(
        self,
        turns: list[RubricTurn],
        final_status: str,
        policies: list[str],
        articles: list[Article],
    ) -> RubricResult:
        transcript = render(turns, final_status, policies, self.brand, articles)
        try:
            resp = self.llm.complete(
                self.prompt.text,
                [Msg(role="user", content=transcript)],
                [RUBRIC_SPEC],
                max_tokens=4000,
            )
        except Exception as exc:
            return RubricResult(None, f"model call failed: {type(exc).__name__}", transient=True)
        usage = (resp.usage.input_tokens, resp.usage.output_tokens)
        call = next((c for c in resp.tool_calls if c.name == RUBRIC_TOOL), None)
        if call is None:
            return RubricResult(None, "the model did not call report_scores", *usage)
        try:
            out = _Output.model_validate(call.input)
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(map(str, first["loc"]))
            return RubricResult(None, f"malformed scores: {where}: {first['msg']}"[:500], *usage)
        reasons: dict[str, dict[str, object]] = {}
        for name in _Output.model_fields:
            part: _Why = getattr(out, name)
            reasons[name] = {"rationale": part.rationale, "turns": part.turns}
        scores = RubricScores(
            resolution=out.resolution.value,
            policy_adherence=out.policy_adherence.score,
            tone=out.tone.score,
            grounding=out.grounding.score,
            sentiment_start=out.sentiment_start.value,
            sentiment_end=out.sentiment_end.value,
            reasons=reasons,
        )
        return RubricResult(scores, None, *usage)


def dumps(scores: RubricScores) -> dict[str, object]:
    data: dict[str, object] = json.loads(scores.model_dump_json())
    return data
