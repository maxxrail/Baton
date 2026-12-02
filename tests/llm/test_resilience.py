"""Retries with backoff, the fallback model, and the circuit breaker (Part 07)."""

from collections.abc import Iterator

import anthropic
import httpx
import pytest

from baton.llm import FakeLLM
from baton.llm.anthropic_client import transient
from baton.llm.resilience import (
    CircuitBreaker,
    LLMTransientError,
    LLMUnavailableError,
    ResilientLLM,
)
from baton.llm.types import LLMResponse, Msg, StreamEvent, TextDelta, ToolSpec

HI = [Msg(role="user", content="hi")]


class Flaky:
    """Fails with the given errors in order, then answers."""

    def __init__(self, *errors: Exception, model: str = "primary") -> None:
        self.errors = list(errors)
        self.model = model
        self.calls = 0

    def complete(
        self,
        system: str,
        messages: list[Msg],
        tools: list[ToolSpec] | None = None,
        temperature: float = 0.0,
        max_tokens: int = 16000,
    ) -> LLMResponse:
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return LLMResponse(text=f"from {self.model}", model=self.model)

    def stream(
        self,
        system: str,
        messages: list[Msg],
        tools: list[ToolSpec] | None = None,
        max_tokens: int = 16000,
    ) -> Iterator[StreamEvent]:
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        yield TextDelta(text="from ")
        yield LLMResponse(text=f"from {self.model}", model=self.model)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _resilient(primary: object, fallback: object = None, **kw: object) -> ResilientLLM:
    sleeps: list[float] = []
    llm = ResilientLLM(
        primary,  # type: ignore[arg-type]
        fallback,  # type: ignore[arg-type]
        sleep=sleeps.append,
        rand=lambda: 1.0,
        **kw,  # type: ignore[arg-type]
    )
    llm.sleeps = sleeps  # type: ignore[attr-defined]
    return llm


def test_transient_errors_are_retried_with_exponential_backoff() -> None:
    primary = Flaky(LLMTransientError("timeout"), LLMTransientError("connection"))
    llm = _resilient(primary, retries=2, backoff_s=0.5)
    assert llm.complete("s", HI).text == "from primary"
    assert primary.calls == 3
    assert llm.sleeps == [0.5, 1.0]  # type: ignore[attr-defined]


def test_backoff_is_capped_and_jittered() -> None:
    llm = ResilientLLM(FakeLLM(), backoff_s=1, max_backoff_s=4, rand=lambda: 0.0)
    assert [llm._delay(a) for a in range(5)] == [0.5, 1.0, 2.0, 2.0, 2.0]


def test_an_overloaded_model_moves_to_the_fallback_without_waiting() -> None:
    primary = Flaky(LLMTransientError("overloaded", overloaded=True))
    fallback = Flaky(model="fallback")
    llm = _resilient(primary, fallback)
    assert llm.complete("s", HI).text == "from fallback"
    assert llm.sleeps == []  # type: ignore[attr-defined]
    assert (primary.calls, fallback.calls) == (1, 1)


def test_exhausted_retries_raise_unavailable() -> None:
    primary = Flaky(*(LLMTransientError("server_error") for _ in range(5)))
    llm = _resilient(primary, retries=2)
    with pytest.raises(LLMUnavailableError, match="server_error"):
        llm.complete("s", HI)
    assert primary.calls == 3


def test_errors_that_are_not_transient_pass_through_unretried() -> None:
    primary = Flaky(ValueError("bad request"))
    llm = _resilient(primary)
    with pytest.raises(ValueError, match="bad request"):
        llm.complete("s", HI)
    assert primary.calls == 1
    assert llm.breaker.state == "closed"


def test_the_breaker_opens_fails_fast_then_probes() -> None:
    clock = Clock()
    breaker = CircuitBreaker(failure_threshold=2, cooldown_s=30, clock=clock)
    primary = Flaky(*(LLMTransientError("timeout") for _ in range(4)))
    llm = _resilient(primary, retries=0, breaker=breaker)
    for _ in range(2):
        with pytest.raises(LLMUnavailableError):
            llm.complete("s", HI)
    assert breaker.state == "open"
    calls = primary.calls
    with pytest.raises(LLMUnavailableError, match="circuit open"):
        llm.complete("s", HI)
    assert primary.calls == calls  # failed fast: no call went out

    clock.now = 31  # cooldown over: one probe goes out; it fails, so the breaker reopens
    assert breaker.state == "half_open"
    with pytest.raises(LLMUnavailableError):
        llm.complete("s", HI)
    assert breaker.state == "open"

    clock.now = 62
    primary.errors.clear()  # the model is back
    assert llm.complete("s", HI).text == "from primary"
    assert breaker.state == "closed"


def test_only_one_probe_at_a_time_while_half_open() -> None:
    clock = Clock()
    breaker = CircuitBreaker(failure_threshold=1, cooldown_s=10, clock=clock)
    breaker.failure()
    clock.now = 11
    assert breaker.allow() is True
    assert breaker.allow() is False  # the probe is still out
    breaker.success()
    assert breaker.allow() is True


def test_a_stream_is_retried_only_before_it_yields() -> None:
    primary = Flaky(LLMTransientError("timeout"))
    llm = _resilient(primary)
    events = list(llm.stream("s", HI))
    assert isinstance(events[-1], LLMResponse)
    assert primary.calls == 2

    class Midway(Flaky):
        def stream(self, *a: object, **k: object) -> Iterator[StreamEvent]:  # type: ignore[override]
            self.calls += 1
            yield TextDelta(text="partial")
            raise LLMTransientError("connection")

    midway = Midway()
    llm = _resilient(midway)
    with pytest.raises(LLMUnavailableError):
        list(llm.stream("s", HI))
    assert midway.calls == 1  # a retry would have repeated "partial"


def test_an_abandoned_streaming_probe_releases_the_breaker() -> None:
    """Review finding: a half-open probe that is a stream the caller stops reading
    (GeneratorExit) recorded neither success nor failure, so the probe stayed held and every
    later call failed fast until a restart."""
    clock = Clock()
    breaker = CircuitBreaker(failure_threshold=1, cooldown_s=10, clock=clock)
    breaker.failure()
    clock.now = 11  # half-open: the next call is the probe
    llm = _resilient(Flaky(), breaker=breaker)
    events = llm.stream("s", HI)
    next(events)  # the caller reads one event...
    events.close()  # ...then stops (an error in its own code, a dropped socket)
    assert breaker.allow() is True  # not stuck


def _status_error(cls: type[anthropic.APIStatusError], code: int) -> anthropic.APIStatusError:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("boom", response=httpx.Response(code, request=request), body=None)


def _kind(exc: Exception) -> tuple[str, bool] | None:
    mapped = transient(exc)
    return (mapped.kind, mapped.overloaded) if mapped else None


def test_sdk_errors_map_to_transient_ones() -> None:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    assert _kind(anthropic.APITimeoutError(request=request)) == ("timeout", False)
    assert _kind(anthropic.APIConnectionError(request=request)) == ("connection", False)
    assert _kind(_status_error(anthropic.RateLimitError, 429)) == ("rate_limit", False)
    assert _kind(_status_error(anthropic.InternalServerError, 529)) == ("overloaded", True)
    assert _kind(_status_error(anthropic.InternalServerError, 503)) == ("overloaded", True)
    assert _kind(_status_error(anthropic.InternalServerError, 500)) == ("server_error", False)
    assert _kind(_status_error(anthropic.BadRequestError, 400)) is None
    assert _kind(_status_error(anthropic.AuthenticationError, 401)) is None
