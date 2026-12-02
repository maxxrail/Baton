"""HTTP client for the Northwind store API (the mock commerce app).

- Every request has a timeout (default 5 s).
- GETs are retried once on a 5xx, a timeout or a connection error.
- A POST is retried only when it carries an `Idempotency-Key` (the agent sends one on every
  side-effecting tool call, see `baton.runtime.agent`): a POST that failed may already have
  been applied (a 5xx after the refund committed), and only the key lets the store recognise
  the retry and answer it from the first attempt instead of refunding twice. A POST without a
  key is never retried; a failed one is reported as `SERVICE_UNAVAILABLE`.
- Error responses become `ToolError(code, customer_safe_message)`. The store's machine-readable
  `error.code` is kept; its free-text message is not passed on (it isn't written for customers).

Tests pass an `httpx.Client` that talks to the mock app in-process (Starlette's `TestClient`),
so no sockets are opened.
"""

from typing import cast
from urllib.parse import quote

import httpx

from baton.tools.errors import ToolError

JsonObject = dict[str, object]
DEFAULT_TIMEOUT_S = 5.0


def normalize_base_url(url: str) -> str:
    """`host:port` (how platforms like Render hand out private-service addresses) becomes
    `http://host:port`; a URL with a scheme is kept as is."""
    url = url.strip().rstrip("/")
    return url if "://" in url else f"http://{url}"


def path_part(value: str) -> str:
    """Quote a user-supplied id for use in a URL path (`../customers` can't escape)."""
    return quote(value.strip(), safe="")


class CommerceClient:
    def __init__(self, http: httpx.Client, *, retries: int = 1) -> None:
        self.http = http
        self.retries = retries

    @classmethod
    def from_url(cls, base_url: str, timeout_s: float = DEFAULT_TIMEOUT_S) -> "CommerceClient":
        return cls(httpx.Client(base_url=normalize_base_url(base_url), timeout=timeout_s))

    def close(self) -> None:
        self.http.close()

    def get(self, path: str, params: dict[str, str] | None = None) -> JsonObject:
        return self._request("GET", path, params=params)

    def post(
        self, path: str, body: JsonObject | None = None, *, idempotency_key: str | None = None
    ) -> JsonObject:
        return self._request("POST", path, body=body, idempotency_key=idempotency_key)

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        body: JsonObject | None = None,
        idempotency_key: str | None = None,
    ) -> JsonObject:
        safe_to_retry = method == "GET" or idempotency_key is not None
        attempts = 1 + (self.retries if safe_to_retry else 0)
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        for attempt in range(attempts):
            last = attempt == attempts - 1
            try:
                resp = self.http.request(method, path, params=params, json=body, headers=headers)
            except httpx.TransportError as exc:  # timeouts are TransportErrors too
                if not last:
                    continue
                raise ToolError("SERVICE_UNAVAILABLE") from exc
            if resp.status_code >= 500:
                if not last:
                    continue
                raise ToolError("SERVICE_UNAVAILABLE")
            return _parse(resp)
        raise AssertionError("unreachable")  # pragma: no cover


def _parse(resp: httpx.Response) -> JsonObject:
    try:
        data = resp.json()
    except ValueError:
        data = None
    if resp.is_success and isinstance(data, dict):
        return cast(JsonObject, data)
    code = _error_code(data)
    if code is None:
        code = {404: "NOT_FOUND", 422: "INVALID_INPUT"}.get(resp.status_code, "UNKNOWN_ERROR")
    raise ToolError(code)


def _error_code(data: object) -> str | None:
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict) and isinstance(error.get("code"), str):
            return str(error["code"])
    return None
