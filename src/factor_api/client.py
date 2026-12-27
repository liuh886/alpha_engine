"""Minimal stdlib client for the read-only Factor Results API v1."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Mapping


class FactorApiError(Exception):
    def __init__(self, status: int, code: str, body: Any):
        self.status = status
        self.code = code
        self.body = body
        super().__init__(f"factor API error {status} {code}")


class FactorApiClient:
    def __init__(self, base_url: str, token: str, *, timeout: float = 10.0):
        if not str(token).strip():
            raise ValueError("token is required")
        self.base_url = str(base_url).rstrip("/")
        origin = urllib.parse.urlsplit(self.base_url)
        loopback = origin.scheme == "http" and origin.hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            not origin.hostname
            or origin.username is not None
            or origin.query
            or origin.fragment
            or (origin.scheme != "https" and not loopback)
        ):
            raise ValueError("use an HTTPS API base URL or HTTP on loopback")
        self._token = str(token)
        self.timeout = float(timeout)

    def _request(self, path: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        query = {
            str(key): str(value).lower() if isinstance(value, bool) else str(value)
            for key, value in (params or {}).items()
            if value is not None
        }
        url = self.base_url + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "AlphaEngine-FactorResults/1.0", "Accept": "application/json"},
            method="GET",
        )
        # A redirect must never forward the bearer credential.
        request.add_unredirected_header("Authorization", f"Bearer {self._token}")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                status = response.status
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = exc.code
        except urllib.error.URLError as exc:
            raise FactorApiError(0, "connection_error", {"reason": str(exc.reason)}) from None
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            body = {"error": {"code": "invalid_response", "message": "non-JSON response"}}
        if status >= 400:
            error = body.get("error") if isinstance(body, dict) else {}
            code = str((error or {}).get("code") or "http_error")
            raise FactorApiError(status, code, body)
        if not isinstance(body, dict):
            raise FactorApiError(status, "invalid_response", body)
        return body

    def list_factors(self) -> dict[str, Any]:
        return self._request("/v1/factors")

    def latest(
        self,
        factor_id: str,
        *,
        version: str,
        pool: str,
        symbol: str | None = None,
        allow_stale: bool = False,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"version": version, "pool": pool}
        if symbol is not None:
            params["symbol"] = symbol
        if allow_stale:
            params["allow_stale"] = "true"
        return self._request(
            f"/v1/factors/{urllib.parse.quote(factor_id, safe='._-')}/latest", params
        )

    def snapshot(self, factor_id: str, snapshot_id: str) -> dict[str, Any]:
        return self._request(
            f"/v1/factors/{urllib.parse.quote(factor_id, safe='._-')}/snapshots/"
            f"{urllib.parse.quote(snapshot_id, safe='._-')}"
        )

    def history(
        self,
        factor_id: str,
        *,
        version: str,
        pool: str,
        start: str,
        end: str,
        symbol: str | None = None,
        known_at: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "version": version,
            "pool": pool,
            "start": start,
            "end": end,
        }
        for key, value in (
            ("symbol", symbol),
            ("known_at", known_at),
            ("limit", limit),
            ("offset", offset),
        ):
            if value is not None:
                params[key] = value
        return self._request(
            f"/v1/factors/{urllib.parse.quote(factor_id, safe='._-')}/history", params
        )
