"""Reliability around the model: retries with backoff, a fallback model, a circuit breaker.

`ResilientLLM` wraps any `LLMClient`:

- A call that fails with `LLMTransientError` (timeout, connection error, rate limit, 5xx) is
  retried with exponential backoff and jitter, up to `retries` times.
- When the primary model is *overloaded* (529/503) and a fallback client is configured, the
  next attempt goes to the fallback model straight away (no sleep): waiting rarely helps an
  overloaded model, a different one usually answers.
- A `CircuitBreaker` counts calls that still failed after all that. After
  `failure_threshold` in a row it opens: for `cooldown_s` every call fails at once with
  `LLMUnavailableError` instead of making customers wait through timeouts. Then one probe call
  is let through (half-open); success closes the breaker, failure opens it again.

Callers see exactly two outcomes: a response, or `LLMUnavailableError`. The agent turns the
latter into an apology and a handoff to a human (`baton.runtime.agent`). Errors that are not
transient (a bad request, a bug) pass through unchanged and don't count against the breaker:
the provider answered, so it isn't down.

A stream is retried only if it failed before yielding anything; once text or a tool call has
been seen, a retry would duplicate it.

Everything takes injectable `sleep`/`clock`/`rand`, so tests run instantly and deterministically.
"""

import random
import threading
import time
from collections.abc import Callable, Iterator
from typing import Literal

import structlog

from baton.llm.client import LLMClient
from baton.llm.types import LLMResponse, Msg, StreamEvent, ToolSpec
from baton.observability import metrics

log = structlog.get_logger("baton.llm")

BreakerState = Literal["closed", "open", "half_open"]


class LLMTransientError(RuntimeError):
    """A failure worth retrying. `overloaded` means the model itself is saturated."""

    def __init__(self, kind: str, *, overloaded: bool = False) -> None:
        super().__init__(kind)
        self.kind = kind
        self.overloaded = overloaded


class LLMUnavailableError(RuntimeError):
    """The model can't be reached right now (retries exhausted, or the breaker is open)."""


class CircuitBreaker:
    """Thread-safe consecutive-failure breaker shared by every caller of one model."""

    def __init__(
        self,
        failure_threshold: int = 5,
        cooldown_s: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = max(1, failure_threshold)
        self.cooldown_s = cooldown_s
        self.clock = clock
        self._lock = threading.Lock()
        self._failures = 0
        self._opened_at: float | None = None
        self._probing = False

    @property
    def state(self) -> BreakerState:
        with self._lock:
            return self._state()

    def _state(self) -> BreakerState:
        if self._opened_at is None:
            return "closed"
        if self.clock() - self._opened_at >= self.cooldown_s:
            return "half_open"
        return "open"

    def allow(self) -> bool:
        """May a call go out now? In half-open state only one probe at a time."""
        with self._lock:
            state = self._state()
            if state == "closed":
                return True
            if state == "half_open" and not self._probing:
                self._probing = True
                return True
            return False

    def success(self) -> None:
        with self._lock:
            reopened = self._opened_at is not None
            self._failures, self._opened_at, self._probing = 0, None, False
        if reopened:
            log.info("llm_circuit_closed")
            metrics.LLM_CIRCUIT_OPEN.set(0)

    def failure(self) -> None:
        with self._lock:
            self._failures += 1
            was_probe, self._probing = self._probing, False
            trip = was_probe or self._failures >= self.failure_threshold
            if trip:
                self._opened_at = self.clock()
        if trip:
            log.warning("llm_circuit_open", failures=self._failures, cooldown_s=self.cooldown_s)
            metrics.LLM_CIRCUIT_OPEN.set(1)


class ResilientLLM:
    """An `LLMClient` with retries, a fallback model and a circuit breaker (see module doc)."""

    def __init__(
        self,
        primary: LLMClient,
        fallback: LLMClient | None = None,
        *,
        retries: int = 2,
        backoff_s: float = 0.5,
        max_backoff_s: float = 8.0,
        breaker: CircuitBreaker | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rand: Callable[[], float] = random.random,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.retries = max(0, retries)
        self.backoff_s = backoff_s
        self.max_backoff_s = max_backoff_s
        self.breaker = breaker or CircuitBreaker()
        self.sleep = sleep
        self.rand = rand

    # The model name, for code that labels calls by model (e.g. the rubric's version string).
    @property
    def model(self) -> str:
        return str(getattr(self.primary, "model", "unknown"))

    def _delay(self, attempt: int) -> float:
        """Exponential backoff with full jitter: uniform in [base/2, base]."""
        base = min(self.max_backoff_s, self.backoff_s * (2.0**attempt))
        return base / 2 + base / 2 * self.rand()

    def _next(self, client: LLMClient, exc: LLMTransientError, attempt: int) -> LLMClient | None:
        """The client for the next attempt, or None when retries are used up."""
        if attempt >= self.retries:
            return None
        if exc.overloaded and self.fallback is not None and client is self.primary:
            metrics.LLM_FALLBACKS.inc()
            log.warning("llm_fallback_model", error=exc.kind)
            return self.fallback
        metrics.LLM_RETRIES.labels(kind=exc.kind).inc()
        self.sleep(self._delay(attempt))
        return client

    def _gate(self) -> None:
        if not self.breaker.allow():
            metrics.LLM_UNAVAILABLE.labels(cause="circuit_open").inc()
            raise LLMUnavailableError("the model is unavailable (circuit open)")

    def _give_up(self, exc: LLMTransientError) -> LLMUnavailableError:
        self.breaker.failure()
        metrics.LLM_UNAVAILABLE.labels(cause=exc.kind).inc()
        log.warning("llm_unavailable", error=exc.kind)
        return LLMUnavailableError(f"the model is unavailable ({exc.kind})")

    def complete(
        self,
        system: str,
        messages: list[Msg],
        tools: list[ToolSpec] | None = None,
        temperature: float = 0.0,
        max_tokens: int = 16000,
    ) -> LLMResponse:
        self._gate()
        client: LLMClient | None = self.primary
        attempt = 0
        while client is not None:
            try:
                resp = client.complete(system, messages, tools, temperature, max_tokens)
            except LLMTransientError as exc:
                nxt = self._next(client, exc, attempt)
                if nxt is None:
                    raise self._give_up(exc) from exc
                client, attempt = nxt, attempt + 1
                continue
            except Exception:
                self.breaker.success()  # the provider answered; this isn't an outage
                raise
            self.breaker.success()
            return resp
        raise AssertionError("unreachable")  # pragma: no cover

    def stream(
        self,
        system: str,
        messages: list[Msg],
        tools: list[ToolSpec] | None = None,
        max_tokens: int = 16000,
    ) -> Iterator[StreamEvent]:
        self._gate()
        client: LLMClient | None = self.primary
        attempt = 0
        settled = False  # success() or failure() was recorded
        try:
            while client is not None:
                started = False
                try:
                    for event in client.stream(system, messages, tools, max_tokens):
                        started = True
                        yield event
                except LLMTransientError as exc:
                    nxt = None if started else self._next(client, exc, attempt)
                    if nxt is None:
                        settled = True
                        raise self._give_up(exc) from exc
                    client, attempt = nxt, attempt + 1
                    continue
                except Exception:
                    settled = True
                    self.breaker.success()
                    raise
                settled = True
                self.breaker.success()
                return
        finally:
            # The consumer stopped early (GeneratorExit, or an error in its own code between
            # events). The model was answering, so count it as reachable; above all, never
            # leave a half-open probe held, or every later call would fail fast forever.
            if not settled:
                self.breaker.success()
