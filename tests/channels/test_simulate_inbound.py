"""`scripts.simulate_inbound` signs requests the way the real webhooks expect."""

import pytest

from baton.config import Settings
from scripts import simulate_inbound
from tests.auth_support import ADMIN_KEY
from tests.channels.conftest import AVA_EMAIL, TWILIO_TOKEN, Harness
from tests.runtime.support import say


@pytest.fixture(autouse=True)
def _api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BATON_API_KEY", ADMIN_KEY)


def _settings() -> Settings:
    return Settings(_env_file=None, twilio_auth_token=TWILIO_TOKEN)  # type: ignore[call-arg]


def test_simulated_sms_passes_the_signature_check_and_gets_a_reply(harness: Harness) -> None:
    harness.llm.route_to = "none"
    harness.llm.push(say("Hi from Northwind!"))
    settings = _settings()
    before = simulate_inbound.last_message_id(harness.client, settings, "+15555550123")  # type: ignore[arg-type]
    resp = simulate_inbound.send_sms(harness.client, settings, "+15555550123", "hello")  # type: ignore[arg-type]
    assert resp.status_code == 200
    reply = simulate_inbound.wait_for_reply(
        harness.client,  # type: ignore[arg-type]
        settings,
        "+15555550123",
        before,
        timeout_s=2,
    )
    assert reply == "Hi from Northwind!"


def test_simulated_email_carries_the_api_key(harness: Harness) -> None:
    harness.llm.route_to = "none"
    harness.llm.push(say("Hello Ava."))
    resp = simulate_inbound.send_email(
        harness.client,  # type: ignore[arg-type]
        _settings(),
        AVA_EMAIL,
        "Hi",
        "hello",
        None,
    )
    assert resp.status_code == 202
    assert harness.email.sent[0].to == AVA_EMAIL
