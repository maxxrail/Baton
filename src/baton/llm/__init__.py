"""LLM and embedding interfaces. Import from here: `from baton.llm import LLMClient, FakeLLM`."""

from baton.config import Settings, get_settings
from baton.llm.anthropic_client import AnthropicClient, is_account_error
from baton.llm.client import LLMClient
from baton.llm.embedder import Embedder, HashingEmbedder
from baton.llm.fake import FakeLLM, FakeLLMExhaustedError
from baton.llm.resilience import (
    CircuitBreaker,
    LLMTransientError,
    LLMUnavailableError,
    ResilientLLM,
)
from baton.llm.types import (
    ContentBlock,
    LLMResponse,
    Msg,
    RedactedThinkingBlock,
    StopReason,
    StreamEvent,
    TextBlock,
    TextDelta,
    ThinkingBlock,
    ToolCall,
    ToolResultBlock,
    ToolSpec,
    ToolStart,
    ToolUseBlock,
    Usage,
)
from baton.llm.voyage import DEFAULT_VOYAGE_MODEL, EmbeddingError, VoyageEmbedder


class LLMConfigError(RuntimeError):
    pass


def get_llm(settings: Settings | None = None) -> LLMClient:
    """Build the configured LLM client. `BATON_LLM=fake` gives an empty `FakeLLM`.

    The real client is wrapped in `ResilientLLM`: our retries (the SDK's are off, so every
    retry is counted), the fallback model on overload, and the circuit breaker.
    """
    settings = settings or get_settings()
    if settings.baton_llm == "fake":
        return FakeLLM()
    if settings.anthropic_api_key is None or not settings.anthropic_api_key.get_secret_value():
        raise LLMConfigError("BATON_LLM=anthropic requires ANTHROPIC_API_KEY to be set")
    key = settings.anthropic_api_key.get_secret_value()

    def client(model: str) -> AnthropicClient:
        return AnthropicClient(
            model=model,
            api_key=key,
            fallbacks=settings.baton_llm_fallbacks,
            timeout_s=settings.baton_llm_timeout_s,
            max_retries=0,
        )

    fallback_model = settings.baton_fallback_model.strip()
    use_fallback = fallback_model and fallback_model != settings.baton_model
    return ResilientLLM(
        client(settings.baton_model),
        client(fallback_model) if use_fallback else None,
        retries=settings.baton_llm_retries,
        breaker=CircuitBreaker(
            settings.baton_llm_breaker_failures, settings.baton_llm_breaker_cooldown_s
        ),
    )


def get_embedder(settings: Settings | None = None) -> Embedder:
    """The configured embedder: offline hashing by default, Voyage with `BATON_EMBEDDER=voyage`."""
    settings = settings or get_settings()
    if settings.baton_embedder == "hashing":
        return HashingEmbedder()
    key = settings.voyage_api_key.get_secret_value() if settings.voyage_api_key else ""
    if not key:
        raise LLMConfigError("BATON_EMBEDDER=voyage requires VOYAGE_API_KEY to be set")
    return VoyageEmbedder(key, model=settings.baton_embed_model)


__all__ = [
    "DEFAULT_VOYAGE_MODEL",
    "AnthropicClient",
    "CircuitBreaker",
    "ContentBlock",
    "Embedder",
    "EmbeddingError",
    "FakeLLM",
    "FakeLLMExhaustedError",
    "HashingEmbedder",
    "LLMClient",
    "LLMConfigError",
    "LLMResponse",
    "LLMTransientError",
    "LLMUnavailableError",
    "Msg",
    "RedactedThinkingBlock",
    "ResilientLLM",
    "StopReason",
    "StreamEvent",
    "TextBlock",
    "TextDelta",
    "ThinkingBlock",
    "ToolCall",
    "ToolResultBlock",
    "ToolSpec",
    "ToolStart",
    "ToolUseBlock",
    "Usage",
    "VoyageEmbedder",
    "get_embedder",
    "get_llm",
    "is_account_error",
]
