"""Graceful shutdown: let agent turns in flight finish, refuse new ones.

On SIGTERM (a deploy, a scale-down) uvicorn stops accepting connections and runs the app's
lifespan shutdown. A turn can still be running in a worker thread at that point: a web
reply, or an email/SMS turn in a background task that no HTTP request is waiting on. Killing
it mid-turn would leave the conversation's turn lease held and the customer's message
unanswered.

`InFlight` counts turns. The lifespan calls `drain(grace_s)`: from then on new turns get
`ShuttingDownError` (the API answers 503, and a webhook's provider retries later), and the
shutdown waits up to `SHUTDOWN_GRACE_S` for the running ones to save their reply.

The order matters. Uvicorn first stops accepting connections and waits for open HTTP requests
(`--timeout-graceful-shutdown`), and only then runs the lifespan shutdown. So the drain's real
job is the work no request is waiting on any more: a WebSocket turn whose socket uvicorn has
closed, or an email/SMS turn in a background task. Refusing new turns (and `/readyz` answering
503) mostly matters for calls made from inside the process, such as the Watchtower worker or a
background task starting a second turn, since new connections are already refused by then.
"""

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager


class ShuttingDownError(RuntimeError):
    """The process is draining; try again (another instance will take it)."""


class InFlight:
    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._count = 0
        self.draining = False

    @property
    def count(self) -> int:
        with self._cond:
            return self._count

    @contextmanager
    def track(self) -> Iterator[None]:
        with self._cond:
            if self.draining:
                raise ShuttingDownError("shutting down")
            self._count += 1
        try:
            yield
        finally:
            with self._cond:
                self._count -= 1
                self._cond.notify_all()

    def drain(self, grace_s: float) -> bool:
        """Refuse new turns and wait for running ones. True if all finished in time."""
        deadline = time.monotonic() + grace_s
        with self._cond:
            self.draining = True
            while self._count > 0:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._cond.wait(left)
        return True
