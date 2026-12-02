"""The daily LLM token budget for the public demo (`DAILY_TOKEN_BUDGET`, 0 = none).

Every agent turn and every Watchtower rubric call adds its tokens to today's row in
`daily_usage` (UTC days). Once today's total reaches the budget, new agent turns get a polite
"demo limit reached" message without calling the model, and Watchtower skips the rubric
(deterministic scoring still runs). The budget resets at midnight UTC.

The check happens before a turn and the tokens are added after, so concurrent turns can
overshoot by about one turn each; for a cost guard on a demo that's fine, and it needs no
lock across processes. The counter itself is an atomic `UPDATE ... SET tokens = tokens + n`,
so it never loses an increment.
"""

from collections.abc import Callable
from datetime import UTC, date, datetime

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from baton.db.models import DailyUsage
from baton.observability import metrics


def utc_today() -> date:
    return datetime.now(UTC).date()


class TokenBudget:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        daily_limit: int,
        today: Callable[[], date] = utc_today,
    ) -> None:
        self.sessions = sessions
        self.daily_limit = daily_limit
        self.today = today

    @property
    def enabled(self) -> bool:
        return self.daily_limit > 0

    def used(self) -> int:
        with self.sessions() as session:
            tokens = session.scalar(select(DailyUsage.tokens).where(DailyUsage.day == self.today()))
        return int(tokens or 0)

    def exhausted(self) -> bool:
        if not self.enabled:
            return False
        used = self.used()
        metrics.DAILY_TOKENS.set(used)
        return used >= self.daily_limit

    def add(self, tokens: int) -> None:
        """Add to today's total (always recorded, budget or not: it's the cost history)."""
        if tokens <= 0:
            return
        day = self.today()
        for _ in range(2):  # a lost insert race becomes an update on the second pass
            with self.sessions() as session:
                stmt = (
                    update(DailyUsage)
                    .where(DailyUsage.day == day)
                    .values(tokens=DailyUsage.tokens + tokens)
                )
                if session.execute(stmt).rowcount:  # type: ignore[attr-defined]
                    session.commit()
                    return
                session.add(DailyUsage(day=day, tokens=tokens))
                try:
                    session.commit()
                    return
                except IntegrityError:
                    session.rollback()
