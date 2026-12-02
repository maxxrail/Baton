"""The store's Idempotency-Key handling and the demo reset endpoint (Part 07)."""

import pytest
from fastapi.testclient import TestClient

REFUND = {"amount_cents": 500, "reason": "damaged"}


def test_a_repeated_key_replays_the_first_response(client: TestClient) -> None:
    headers = {"Idempotency-Key": "k-1"}
    first = client.post("/orders/NW-10002/refund", json=REFUND, headers=headers)
    assert first.status_code == 201
    again = client.post("/orders/NW-10002/refund", json=REFUND, headers=headers)
    assert again.status_code == 201
    assert again.json() == first.json()
    assert again.headers["idempotent-replayed"] == "true"
    assert client.get("/orders/NW-10002").json()["refunded_cents"] == 500  # refunded once


def test_without_a_key_each_post_runs(client: TestClient) -> None:
    client.post("/orders/NW-10002/refund", json=REFUND)
    client.post("/orders/NW-10002/refund", json=REFUND)
    assert client.get("/orders/NW-10002").json()["refunded_cents"] == 1000


def test_reusing_a_key_for_another_request_is_refused(client: TestClient) -> None:
    headers = {"Idempotency-Key": "k-2"}
    client.post("/orders/NW-10002/refund", json=REFUND, headers=headers)
    other = client.post(
        "/orders/NW-10002/refund", json={**REFUND, "amount_cents": 600}, headers=headers
    )
    assert other.status_code == 422
    assert other.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_errors_are_replayed_too(client: TestClient) -> None:
    """A 4xx is a real answer (the business rule said no), so the retry gets the same one."""
    headers = {"Idempotency-Key": "k-3"}
    too_much = {"amount_cents": 10_000_000, "reason": "x"}
    first = client.post("/orders/NW-10002/refund", json=too_much, headers=headers)
    assert first.status_code == 409
    again = client.post("/orders/NW-10002/refund", json=too_much, headers=headers)
    assert (again.status_code, again.json()) == (409, first.json())


def test_the_admin_reset_needs_its_token(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert client.post("/admin/reset").status_code == 404  # off without a token configured
    monkeypatch.setenv("MOCK_COMMERCE_ADMIN_TOKEN", "reset-me")
    assert client.post("/admin/reset", headers={"X-Admin-Token": "wrong"}).status_code == 403
    client.post("/orders/NW-10002/refund", json=REFUND)
    assert client.get("/orders/NW-10002").json()["refunded_cents"] == 500
    assert client.post("/admin/reset", headers={"X-Admin-Token": "reset-me"}).status_code == 200
    assert client.get("/orders/NW-10002").json()["refunded_cents"] == 0


def test_a_retry_while_the_first_attempt_runs_is_refused_not_run_twice(
    client: TestClient,
) -> None:
    """The race the key exists for: the client timed out and retried while the store was
    still working on the first attempt. The claim is taken before the write runs."""
    import hashlib
    import json
    from datetime import UTC, datetime

    from mock_commerce.models import IdempotencyRecord

    body = json.dumps(REFUND).encode()
    digest = hashlib.sha256(b"/orders/NW-10002/refund\n" + body).hexdigest()
    factory = client.app.state.session_factory  # type: ignore[attr-defined]
    with factory() as s:  # the first attempt has claimed the key and is still running
        s.add(
            IdempotencyRecord(
                key="k-race",
                request_hash=digest,
                status_code=0,
                body="",
                created_at=datetime.now(UTC),
            )
        )
        s.commit()
    retry = client.post(
        "/orders/NW-10002/refund",
        content=body,
        headers={"Idempotency-Key": "k-race", "content-type": "application/json"},
    )
    assert retry.status_code == 409
    assert retry.json()["error"]["code"] == "IDEMPOTENCY_IN_PROGRESS"
    assert client.get("/orders/NW-10002").json()["refunded_cents"] == 0  # not run


def test_a_failed_attempt_frees_the_key(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mock_commerce.app as store

    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("database went away")

    headers = {"Idempotency-Key": "k-5xx"}
    monkeypatch.setattr(store, "_order", boom)
    failing = TestClient(client.app, raise_server_exceptions=False)
    assert failing.post("/orders/NW-10002/refund", json=REFUND, headers=headers).status_code == 500
    monkeypatch.undo()
    ok = client.post("/orders/NW-10002/refund", json=REFUND, headers=headers)
    assert ok.status_code == 201  # the retry ran, once
    assert client.get("/orders/NW-10002").json()["refunded_cents"] == 500
