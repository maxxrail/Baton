"""Rate limits for the public demo: per client IP, per conversation, and for login attempts.

`RateLimiter` is an in-memory sliding-window counter: `hit(key, limit, window_s)` records an
event and says how long to wait if the key is over its limit. In memory means per process:
with N API processes the effective limit is N times higher. The demo runs one process (see
docs/DEPLOY.md); a multi-replica deploy would move this to Redis behind the same interface.
Memory is bounded: at most `max_keys` keys are tracked, the least recently used dropped first.

The limits (all configurable, 0 turns one off):

- web chat messages per IP per minute, and new conversations per IP per hour,
- messages per conversation per minute (any channel's API path),
- console login attempts per IP and per username per 15 minutes (`LOGIN_*`), in their own
  limiter, so flooding the message limits can't evict the login counters.

The client IP is the socket peer, or with `TRUST_PROXY=true` the last address in
`X-Forwarded-For`: the one the platform's proxy appended. Earlier entries are whatever the
client sent and can't be trusted.
"""

import math
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable

from fastapi import HTTPException, Request, WebSocket

from baton.config import Settings
from baton.observability import metrics

LOGIN_ATTEMPTS = 10
LOGIN_WINDOW_S = 15 * 60


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic, max_keys: int = 50_000):
        self.clock = clock
        self.max_keys = max_keys
        self._events: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window_s: float) -> float | None:
        """Record one event. None if allowed, else the seconds until the next one would be."""
        if limit <= 0:
            return None
        now = self.clock()
        with self._lock:
            events = self._events.pop(key, None) or deque()
            while events and events[0] <= now - window_s:
                events.popleft()
            self._events[key] = events  # most recently used goes last
            while len(self._events) > self.max_keys:
                self._events.popitem(last=False)
            if len(events) >= limit:
                return max(0.0, events[0] + window_s - now)
            events.append(now)
            return None

    def peek(self, key: str, limit: int, window_s: float) -> bool:
        """True when `key` is at its limit, without recording anything."""
        if limit <= 0:
            return False
        now = self.clock()
        with self._lock:
            events = self._events.get(key) or deque()
            return sum(1 for t in events if t > now - window_s) >= limit

    def reset(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)


def client_ip(settings: Settings, request: Request | WebSocket) -> str:
    if settings.trust_proxy:
        # Every X-Forwarded-For line, in order: a proxy may add its own line instead of
        # appending to the client's, and the client's line must not win.
        forwarded = ",".join(request.headers.getlist("x-forwarded-for"))
        hops = [h.strip() for h in forwarded.split(",") if h.strip()]
        if hops:
            return hops[-1]
    return request.client.host if request.client else "unknown"


def too_many(scope: str, retry_after: float) -> HTTPException:
    metrics.RATE_LIMITED.labels(scope).inc()
    return HTTPException(
        status_code=429,
        detail="too many requests; please slow down",
        headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
    )


def check_message_limits(
    limiter: RateLimiter, settings: Settings, ip: str, conversation_id: str
) -> tuple[str, float] | None:
    """(scope, retry_after) for the first message limit hit, or None."""
    wait = limiter.hit(f"ip-msg:{ip}", settings.rate_limit_ip_messages_per_minute, 60)
    if wait is not None:
        return "ip_messages", wait
    wait = limiter.hit(
        f"conv:{conversation_id}", settings.rate_limit_conversation_messages_per_minute, 60
    )
    if wait is not None:
        return "conversation_messages", wait
    return None
