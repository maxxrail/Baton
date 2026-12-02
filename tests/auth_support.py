"""Test credentials: fixed API keys and users, seeded into a test database.

`OPS` (an `ops`+`admin`+`email` key) is what most API tests send; `AGENT_OPS` is an `ops`-only key
(acts as role `agent`); `EMAIL_KEY` may only post to the email webhook.
"""

from sqlalchemy.orm import Session, sessionmaker

from baton.api.auth import create_api_key, create_user
from baton.db.models import UserRole

ADMIN_KEY = "bk_test-admin-key-0000000000000000000000"
AGENT_KEY = "bk_test-agent-key-0000000000000000000000"
EMAIL_KEY = "bk_test-email-key-0000000000000000000000"
OPS = {"Authorization": f"Bearer {ADMIN_KEY}"}
AGENT_OPS = {"Authorization": f"Bearer {AGENT_KEY}"}
EMAIL_HEADERS = {"Authorization": f"Bearer {EMAIL_KEY}"}

ADMIN_USER, ADMIN_PASSWORD = "ada", "correct horse battery"
AGENT_USER, AGENT_PASSWORD = "sam", "staple paper clip 42"


def seed_auth(sessions: sessionmaker[Session]) -> None:
    with sessions() as session:
        create_api_key(session, "test admin", ["ops", "admin", "email"], "tests", key=ADMIN_KEY)
        create_api_key(session, "test agent", ["ops"], "tests", key=AGENT_KEY)
        create_api_key(session, "test email", ["email"], "tests", key=EMAIL_KEY)
        create_user(session, ADMIN_USER, ADMIN_PASSWORD, UserRole.ADMIN)
        create_user(session, AGENT_USER, AGENT_PASSWORD, UserRole.AGENT)
        session.commit()
