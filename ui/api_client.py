"""Small client for the recommendation API, used by the Streamlit app.

Turns every failure into an ApiError with a message that can be shown to the user
(E5-01, E5-02, E5-06). Accepts an injected httpx.Client so tests can pass FastAPI's
TestClient and run without a network.
"""

from __future__ import annotations

from typing import Any, Optional

import httpx


class ApiError(Exception):
    """A user-facing error. `kind` is one of: unavailable, timeout, invalid, server."""

    def __init__(self, message: str, kind: str, details: Optional[list[str]] = None):
        super().__init__(message)
        self.message = message
        self.kind = kind
        self.details = details or []


def _validation_messages(payload: Any) -> list[str]:
    """Readable messages from a FastAPI 422 body: {"detail": [{"loc": [...], "msg": ...}]}."""
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if isinstance(detail, str):
        return [detail]
    messages = []
    for err in detail or []:
        if not isinstance(err, dict):
            continue
        if err.get("type") == "unknown_location":
            messages.append(str(err.get("msg")))
            continue
        field = ".".join(str(p) for p in err.get("loc", []) if p != "body")
        msg = str(err.get("msg", "invalid value"))
        messages.append(f"{field}: {msg}" if field else msg)
    return messages


class ApiClient:
    def __init__(self, base_url: str, timeout: float = 90.0, client: Optional[httpx.Client] = None):
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(base_url=self.base_url, timeout=timeout)

    def _request(self, method: str, path: str, **kwargs) -> Any:
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx.TimeoutException as exc:
            raise ApiError("The server took too long to answer. Please try again.", "timeout") from exc
        except httpx.HTTPError as exc:  # connection refused, DNS, etc.
            raise ApiError(
                f"Can't reach the recommendation API at {self.base_url}. "
                "Start it with `uvicorn api.main:app` and try again.",
                "unavailable",
            ) from exc

        if response.status_code == 422:
            try:
                details = _validation_messages(response.json())
            except ValueError:
                details = []
            raise ApiError("Some preferences aren't valid.", "invalid", details)
        if response.status_code == 413:
            raise ApiError("The request is too large. Shorten the additional preferences.", "invalid")
        if response.status_code >= 400:
            raise ApiError(f"The server had a problem (HTTP {response.status_code}). Please try again.",
                           "server")
        try:
            return response.json()
        except ValueError as exc:
            raise ApiError("The server sent an unreadable response.", "server") from exc

    def health(self) -> dict:
        return self._request("GET", "/health")

    def metadata(self) -> dict:
        return self._request("GET", "/metadata")

    def recommend(self, preferences: dict) -> dict:
        return self._request("POST", "/recommendations", json=preferences)
