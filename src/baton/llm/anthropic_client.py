"""`AnthropicClient`: the `LLMClient` backed by the official Anthropic Python SDK.

All SDK-specific shapes stay in this file. The rest of Baton only sees `baton.llm.types`.

Notes on the current Claude API:
- Sampling parameters (`temperature`, ...) are no longer accepted, so `temperature` is ignored.
- Thinking blocks come back in `content` and must be sent back unchanged on the next turn;
  we keep them as `ThinkingBlock` / `RedactedThinkingBlock` for exactly that reason.
- A safety classifier may stop a turn with `stop_reason == "refusal"`. With fallbacks enabled
  the API retries on a fallback model server-side before giving up.
- Every request has a timeout (`timeout_s`). Transient failures (timeout, connection error,
  rate limit, 5xx, overloaded) are raised as `LLMTransientError`, so `ResilientLLM` can retry
  them, move to a fallback model, or open its circuit breaker. `max_retries` is the SDK's own
  retry count: 0 when `ResilientLLM` does the retrying (the agent), the SDK default elsewhere.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import anthropic
from anthropic.types.beta import (
    BetaAssistantMessageParam,
    BetaContentBlockParam,
    BetaMessage,
    BetaMessageParam,
    BetaToolParam,
    BetaUserMessageParam,
)

from baton.llm.resilience import LLMTransientError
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

FALLBACK_BETA = "server-side-fallback-2026-07-01"
DEFAULT_TIMEOUT_S = 60.0
SDK_DEFAULT_RETRIES = 2
_STOP_REASONS: dict[str, StopReason] = {
    "end_turn": "end_turn",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "stop_sequence": "stop_sequence",
    "refusal": "refusal",
}


def is_account_error(exc: BaseException) -> bool:
    """The API refused the account itself (bad key, no access, no credit), so every later call
    will fail the same way. Callers running many calls (simulations) should stop, not retry."""
    if isinstance(exc, anthropic.AuthenticationError | anthropic.PermissionDeniedError):
        return True
    return isinstance(exc, anthropic.BadRequestError) and "credit balance" in str(exc).lower()


def transient(exc: BaseException) -> LLMTransientError | None:
    """The `LLMTransientError` for an SDK error worth retrying, or None."""
    if isinstance(exc, anthropic.APITimeoutError):
        return LLMTransientError("timeout")
    if isinstance(exc, anthropic.APIConnectionError):
        return LLMTransientError("connection")
    if isinstance(exc, anthropic.RateLimitError):
        return LLMTransientError("rate_limit")
    if isinstance(exc, anthropic.APIStatusError):
        if exc.status_code in (503, 529):
            return LLMTransientError("overloaded", overloaded=True)
        if exc.status_code >= 500:
            return LLMTransientError("server_error")
    return None


@contextmanager
def _translated() -> Iterator[None]:
    try:
        yield
    except anthropic.APIError as exc:
        mapped = transient(exc)
        if mapped is None:
            raise
        raise mapped from exc


class AnthropicClient:
    """Calls Claude through `client.beta.messages.create`.

    Pass `client` to inject a pre-configured SDK client (tests use one with a mock transport).
    """

    def __init__(
        self,
        model: str,
        api_key: str | None = None,
        *,
        client: anthropic.Anthropic | None = None,
        fallbacks: bool = True,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_retries: int = SDK_DEFAULT_RETRIES,
    ) -> None:
        self.model = model
        self.fallbacks = fallbacks
        self._client = client or anthropic.Anthropic(
            api_key=api_key, timeout=timeout_s, max_retries=max_retries
        )

    def _request(
        self, system: str, messages: list[Msg], tools: list[ToolSpec] | None, max_tokens: int
    ) -> dict[str, Any]:
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [_to_wire_message(m) for m in messages],
            "tools": [_to_wire_tool(t) for t in tools] if tools else anthropic.omit,
        }
        if self.fallbacks:
            request.update(betas=[FALLBACK_BETA], fallbacks="default")
        return request

    def complete(
        self,
        system: str,
        messages: list[Msg],
        tools: list[ToolSpec] | None = None,
        temperature: float = 0.0,
        max_tokens: int = 16000,
    ) -> LLMResponse:
        del temperature  # not accepted by the current API; see module docstring
        with _translated():
            response = self._client.beta.messages.create(
                **self._request(system, messages, tools, max_tokens)
            )
        return _from_wire_response(response)

    def stream(
        self,
        system: str,
        messages: list[Msg],
        tools: list[ToolSpec] | None = None,
        max_tokens: int = 16000,
    ) -> Iterator[StreamEvent]:
        """Stream one turn with the SDK's stream helper; the last item is the full response."""
        request = self._request(system, messages, tools, max_tokens)
        with _translated(), self._client.beta.messages.stream(**request) as stream:
            for event in stream:
                if event.type == "text":
                    yield TextDelta(text=event.text)
                elif event.type == "content_block_start" and event.content_block.type == "tool_use":
                    yield ToolStart(name=event.content_block.name)
            final = stream.get_final_message()
        yield _from_wire_response(final)


def _to_wire_tool(tool: ToolSpec) -> BetaToolParam:
    wire: BetaToolParam = {
        "name": tool.name,
        "description": tool.description,
        "input_schema": {"type": "object", **tool.input_schema},
    }
    if tool.strict:
        wire["strict"] = True
    return wire


def _to_wire_message(msg: Msg) -> BetaMessageParam:
    content: str | list[BetaContentBlockParam] = (
        msg.content if isinstance(msg.content, str) else [_to_wire_block(b) for b in msg.content]
    )
    if msg.role == "user":
        return BetaUserMessageParam(role="user", content=content)
    return BetaAssistantMessageParam(role="assistant", content=content)


def _to_wire_block(block: ContentBlock) -> BetaContentBlockParam:
    match block:
        case TextBlock():
            return {"type": "text", "text": block.text}
        case ToolUseBlock():
            return {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
        case ToolResultBlock():
            return {
                "type": "tool_result",
                "tool_use_id": block.tool_use_id,
                "content": block.content,
                "is_error": block.is_error,
            }
        case ThinkingBlock():
            return {"type": "thinking", "thinking": block.thinking, "signature": block.signature}
        case RedactedThinkingBlock():
            return {"type": "redacted_thinking", "data": block.data}


def _from_wire_response(response: BetaMessage) -> LLMResponse:
    content: list[ContentBlock] = []
    for block in response.content:
        if block.type == "text":
            content.append(TextBlock(text=block.text))
        elif block.type == "tool_use":
            content.append(ToolUseBlock(id=block.id, name=block.name, input=dict(block.input)))
        elif block.type == "thinking":
            content.append(ThinkingBlock(thinking=block.thinking, signature=block.signature))
        elif block.type == "redacted_thinking":
            content.append(RedactedThinkingBlock(data=block.data))
        # Server-tool blocks are not used by Baton; they are dropped.

    texts = [b.text for b in content if isinstance(b, TextBlock)]
    calls = [
        ToolCall(id=b.id, name=b.name, input=b.input)
        for b in content
        if isinstance(b, ToolUseBlock)
    ]
    stop = _STOP_REASONS.get(response.stop_reason or "end_turn", "other")
    return LLMResponse(
        text="".join(texts),
        tool_calls=calls,
        usage=Usage(
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
        ),
        stop_reason=stop,
        content=content,
        model=response.model,
    )
