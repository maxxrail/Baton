"""Build Watchtower from settings (the API worker, `baton-watchtower` and the traffic generator).

The LLM rubric and topic naming need a real model. Without `ANTHROPIC_API_KEY` (or with
`BATON_LLM=fake`) Watchtower runs the deterministic scorer only and names topics by keywords;
nothing fails.
"""

from datetime import timedelta

from sqlalchemy.orm import Session, sessionmaker

from baton.aop.models import AOPBundle
from baton.config import Settings
from baton.knowledge.articles import KBFormatError, load_articles
from baton.llm import AnthropicClient, LLMClient
from baton.runtime.budget import TokenBudget
from baton.watchtower.rubric import RubricScorer
from baton.watchtower.rules import Rule, load_rules
from baton.watchtower.service import Watchtower


def rubric_model(settings: Settings) -> str:
    return settings.watchtower_model or settings.baton_model


def build_llm(settings: Settings) -> LLMClient | None:
    """The model Watchtower calls, or None when only offline scoring is possible."""
    key = settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else ""
    if settings.baton_llm == "fake" or not key:
        return None
    return AnthropicClient(
        model=rubric_model(settings), api_key=key, fallbacks=settings.baton_llm_fallbacks
    )


def build_watchtower(
    settings: Settings,
    sessions: sessionmaker[Session],
    bundle: AOPBundle,
    *,
    llm: LLMClient | None = None,
    use_rubric: bool = True,
    rules: list[Rule] | None = None,
) -> Watchtower:
    model = llm if llm is not None else (build_llm(settings) if use_rubric else None)
    rubric = (
        RubricScorer(model, rubric_model(settings), settings.prompts_dir)
        if model and use_rubric
        else None
    )
    try:
        articles = load_articles(settings.kb_dir)
    except KBFormatError:
        articles = []  # grounding is then judged without article text
    return Watchtower(
        sessions,
        bundle,
        rules if rules is not None else load_rules(),
        rubric=rubric,
        articles=articles,
        idle=timedelta(minutes=settings.watchtower_idle_minutes),
        budget=TokenBudget(sessions, settings.daily_token_budget),
    )
