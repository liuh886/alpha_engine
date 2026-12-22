from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.factor_api.app import create_app
from src.factor_api.contracts import load_allowlist
from src.factor_api.freshness import MarketSchedule
from src.factor_api.policy import (
    PolicyError,
    SlidingWindowRateLimiter,
    auth_policy_from_dict,
)
from src.factor_api.publication import publish_snapshot, record_failure
from src.factor_api.store import (
    FactorSnapshotStore,
    FileSystemBackend,
)
from src.factors.ohlcv_results import build_synthetic_factor_result

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST_PATH = ROOT / "configs/factor_api/publication_allowlist.json"
SCHEDULE_PATH = ROOT / "configs/factor_api/market_schedule.json"
FIXTURE = ROOT / "tests/fixtures/factor_api/synthetic_ret5d_us_pool.json"
FIXTURE_VOLUME = ROOT / "tests/fixtures/factor_api/synthetic_volatility_volume_us_pool.json"
FACTOR_5D = "ohlcv.momentum.ret_5d"
FACTOR_3D = "ohlcv.momentum.ret_3d"
FACTOR_VOLATILITY = "ohlcv.volatility.std_ret_20d"
FACTOR_VOLUME = "ohlcv.liquidity.volume_vs_ma_20d"
POOL = "us_selected_equities_v2"
SESSIONS_1221 = ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21"]
SESSIONS_1218 = ["2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"]


class CountingBackend(FileSystemBackend):
    def __init__(self, root: Path):
        super().__init__(root)
        self.counts = {"read": 0, "write": 0, "replace": 0, "delete": 0, "list": 0, "exists": 0}

    def read_bytes(self, key: str) -> bytes:
        self.counts["read"] += 1
        return super().read_bytes(key)

    def write_if_absent(self, key: str, data: bytes) -> bool:
        self.counts["write"] += 1
        return super().write_if_absent(key, data)

    def replace(self, key: str, data: bytes) -> None:
        self.counts["replace"] += 1
        super().replace(key, data)

    def delete(self, key: str) -> None:
        self.counts["delete"] += 1
        super().delete(key)

    def list_keys(self, prefix: str) -> list[str]:
        self.counts["list"] += 1
        return super().list_keys(prefix)

    def exists(self, key: str) -> bool:
        self.counts["exists"] += 1
        return super().exists(key)


def _allowlist():
    return load_allowlist(ALLOWLIST_PATH)


def _entry(factor_id: str):
    return next(row for row in _allowlist()["entries"] if row["factor_id"] == factor_id)


def _variant(tmp_path: Path, sessions: list[str], fixture_id: str, modify=None) -> Path:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["fixture_id"] = fixture_id
    old = data["sessions"]
    mapping = dict(zip(old, sessions))
    data["sessions"] = list(sessions)
    data["bars"] = {
        symbol: {mapping[day]: value for day, value in bars.items()}
        for symbol, bars in data["bars"].items()
    }
    if modify is not None:
        modify(data)
    path = tmp_path / f"{fixture_id}.json"
    path.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    return path


def _result(tmp_path: Path, *, as_of: str = "2026-12-21", factor_id: str = FACTOR_5D, fixture: Path | None = None):
    if fixture is None:
        sessions = SESSIONS_1221 if as_of == "2026-12-21" else SESSIONS_1218
        fixture = _variant(tmp_path, sessions, f"fx_{factor_id.replace('.', '_')}_{as_of.replace('-', '')}")
    return build_synthetic_factor_result(
        root=ROOT, factor_id=factor_id, factor_version="1.0", pool_id=POOL, market="us",
        fixture_path=fixture,
    )


def _publish(
    store: FactorSnapshotStore,
    tmp_path: Path,
    *,
    as_of: str = "2026-12-21",
    factor_id: str = FACTOR_5D,
    fixture: Path | None = None,
    correction_reason: str | None = None,
    published_at: str | None = None,
):
    result = _result(tmp_path, as_of=as_of, factor_id=factor_id, fixture=fixture)
    if as_of == "2026-12-21":
        computed, default_published = "2026-12-21T22:45:00Z", "2026-12-21T23:00:00Z"
    else:
        computed, default_published = "2026-12-18T22:45:00Z", "2026-12-18T23:00:00Z"
    return publish_snapshot(
        store,
        root=ROOT,
        entry=_entry(factor_id),
        result=result,
        schedule=MarketSchedule.from_file(SCHEDULE_PATH),
        computed_at_utc=computed,
        published_at_utc=published_at or default_published,
        correction_reason=correction_reason,
    )


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _policy(
    *,
    owner_token: str = "owner-token",
    limited_token: str = "limited-token",
    revoked_token: str = "revoked-token",
    lowrate_token: str = "lowrate-token",
    owner_revoked: bool = False,
    limited_audience_revoked: bool = False,
) -> dict:
    return {
        "schema_version": "factor_api_auth_policy_v1",
        "audiences": {
            "owner_private": {
                "allowed_factors": [
                    {"factor_id": FACTOR_5D, "factor_version": "1.0"},
                    {"factor_id": FACTOR_3D, "factor_version": "1.0"},
                    {"factor_id": FACTOR_VOLATILITY, "factor_version": "1.0"},
                    {"factor_id": FACTOR_VOLUME, "factor_version": "1.0"},
                ],
                "revoked": owner_revoked,
            },
            "limited": {
                "allowed_factors": [{"factor_id": FACTOR_5D, "factor_version": "1.0"}],
                "revoked": limited_audience_revoked,
            },
        },
        "tokens": [
            {
                "token_id": "owner",
                "token_sha256": _token_hash(owner_token),
                "audiences": ["owner_private"],
                "rate_limit_per_minute": 1000,
            },
            {
                "token_id": "limited",
                "token_sha256": _token_hash(limited_token),
                "audiences": ["limited"],
                "rate_limit_per_minute": 1000,
            },
            {
                "token_id": "revoked",
                "token_sha256": _token_hash(revoked_token),
                "audiences": ["owner_private"],
                "rate_limit_per_minute": 1000,
                "revoked": True,
            },
            {
                "token_id": "lowrate",
                "token_sha256": _token_hash(lowrate_token),
                "audiences": ["owner_private"],
                "rate_limit_per_minute": 2,
            },
        ],
    }


async def _request(
    app,
    path: str,
    query: str = "",
    *,
    token: str | None = "owner-token",
    headers: list[tuple[bytes, bytes]] | None = None,
    method: str = "GET",
) -> tuple[int, dict[str, str], dict]:
    scope_headers = list(headers or [])
    if token is not None and headers is None:
        scope_headers = [(b"authorization", f"Bearer {token}".encode())]
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": query.encode("utf-8"),
        "headers": scope_headers,
    }
    messages: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    status = messages[0]["status"]
    response_headers = {
        key.decode("latin-1").lower(): value.decode("latin-1")
        for key, value in messages[0]["headers"]
    }
    body_bytes = b"".join(
        message.get("body", b"") for message in messages if message["type"] == "http.response.body"
    )
    return status, response_headers, json.loads(body_bytes.decode("utf-8"))


class Harness:
    def __init__(self, tmp_path: Path, *, now: datetime | None = None):
        self.tmp_path = tmp_path
        self.backend = CountingBackend(tmp_path / "store")
        self.store = FactorSnapshotStore(self.backend)
        self.now = [now or datetime(2026, 12, 22, 0, 0, 0, tzinfo=timezone.utc)]
        self.policy_holder = [_policy()]
        self.policy_provider = lambda: auth_policy_from_dict(self.policy_holder[0])
        self._build()

    def _build(self, *, policy_provider=None, openapi_path: Path | None = None, rate_limiter=None):
        self.app = create_app(
            allowlist=ALLOWLIST_PATH,
            schedule=SCHEDULE_PATH,
            store=self.store,
            policy_provider=policy_provider or self.policy_provider,
            clock=lambda: self.now[0],
            rate_limiter=rate_limiter,
            openapi_path=openapi_path,
        )

    def set_policy(self, payload: dict):
        self.policy_holder[0] = payload

    def request(self, path: str, query: str = "", **kwargs):
        return asyncio.run(_request(self.app, path, query, **kwargs))


def test_http_auth_listing_visibility_and_headers(tmp_path: Path):
    h = Harness(tmp_path)
    _publish(h.store, tmp_path)
    status, headers, body = h.request("/v1/factors", token="owner-token")
    assert status == 200
    assert {row["factor_id"] for row in body["factors"]} == {
        FACTOR_5D, FACTOR_3D, FACTOR_VOLATILITY, FACTOR_VOLUME
    }
    assert headers["cache-control"] == "private, no-store"
    assert headers["x-content-type-options"] == "nosniff"
    assert "file" not in json.dumps(body).lower() and "sha256" not in json.dumps(body)

    status, _, body = h.request("/v1/factors", token="limited-token")
    assert status == 200
    assert [row["factor_id"] for row in body["factors"]] == [FACTOR_5D]

    # Unauthenticated / invalid / revoked tokens fail before any store read.
    before = dict(h.backend.counts)
    status, headers, body = h.request(
        f"/v1/factors/{FACTOR_5D}/latest", f"version=1.0&pool={POOL}", token=None
    )
    assert status == 401 and body["error"]["code"] == "authentication_required"
    assert headers.get("www-authenticate") == "Bearer"
    status, _, body = h.request("/v1/factors", token="wrong-token")
    assert status == 401 and body["error"]["code"] == "invalid_token"
    status, _, body = h.request("/v1/factors", token="revoked-token")
    assert status == 403 and body["error"]["code"] == "token_revoked"
    h.set_policy(_policy(limited_audience_revoked=True))
    status, _, body = h.request("/v1/factors", token="limited-token")
    assert status == 403 and body["error"]["code"] == "audience_revoked"
    assert h.backend.counts["read"] == before["read"]  # auth denied before store access
    assert headers["cache-control"] == "private, no-store"
    assert "owner-token" not in json.dumps(body)

    # Token in URL is rejected even before auth.
    status, _, body = h.request(
        f"/v1/factors/{FACTOR_5D}/latest", "version=1.0&pool=us_selected_equities_v2&token=abc", token=None
    )
    assert status == 400 and body["error"]["code"] == "token_in_url_forbidden"

    # Visibility/forbidden: limited token cannot read ret_3d or the new samples.
    h.set_policy(_policy())
    for forbidden_factor in (FACTOR_3D, FACTOR_VOLATILITY, FACTOR_VOLUME):
        status, _, body = h.request(
            f"/v1/factors/{forbidden_factor}/latest", f"version=1.0&pool={POOL}",
            token="limited-token",
        )
        assert status == 403 and body["error"]["code"] == "forbidden"
        assert "rows" not in body

    status, _, body = h.request("/unknown")
    assert status == 404
    status, headers, body = h.request("/v1/factors", method="POST", token="owner-token")
    assert status == 405 and headers.get("allow") == "GET"
    status, _, body = h.request("/health", token=None)
    assert status == 200 and body["status"] == "ok"
    assert "fresh" not in json.dumps(body) and "stale" not in json.dumps(body)


def test_http_latest_serves_volatility_and_volume_with_existing_route(tmp_path: Path):
    h = Harness(tmp_path)
    for factor_id, symbol, expected_value, expected_rank, expected_unit in (
        (FACTOR_VOLATILITY, "MSFT", 0.097934297244, 1, "decimal_return_std"),
        (FACTOR_VOLUME, "AAPL", 0.463414634146, 2, "decimal_ratio_delta"),
    ):
        result = build_synthetic_factor_result(
            root=ROOT, factor_id=factor_id, factor_version="1.0", pool_id=POOL,
            market="us", fixture_path=FIXTURE_VOLUME,
        )
        publish_snapshot(
            h.store,
            root=ROOT,
            entry=_entry(factor_id),
            result=result,
            schedule=MarketSchedule.from_file(SCHEDULE_PATH),
            computed_at_utc="2026-12-21T22:45:00Z",
            published_at_utc="2026-12-21T23:00:00Z",
            correction_reason=None,
        )
        status, headers, body = h.request(
            f"/v1/factors/{factor_id}/latest",
            f"version=1.0&pool={POOL}&symbol={symbol}",
        )
        assert status == 200
        assert body["factor_id"] == factor_id
        assert body["unit"] == expected_unit
        assert body["coverage"]["total"] == 87 and body["coverage"]["valid"] == 87
        assert len(body["rows"]) == 1
        assert body["rows"][0]["symbol"] == symbol
        assert body["rows"][0]["value"] == expected_value
        assert body["rows"][0]["rank_desc"] == expected_rank
        assert headers["cache-control"] == "private, no-store"


def test_http_freshness_deadline_cross_weekend_stale_and_allow_stale(tmp_path: Path):
    h = Harness(tmp_path)
    _publish(h.store, tmp_path, as_of="2026-12-18")
    latest = f"/v1/factors/{FACTOR_5D}/latest"
    query = f"version=1.0&pool={POOL}"

    # Friday after the deadline: expected 12-18, fresh.
    h.now[0] = datetime(2026, 12, 18, 23, 31, tzinfo=timezone.utc)
    status, _, body = h.request(latest, query)
    assert status == 200
    assert body["freshness"] == "fresh"
    assert body["as_of"] == body["expected_session"] == "2026-12-18"
    assert body["deadline_utc"] == "2026-12-18T23:30:00Z"
    assert body["available_at"] == "2026-12-18T22:30:00Z"
    assert body["evidence_status"] == "unvalidated_formula"
    assert body["research_only"] is True and body["trade_ready"] is False

    # Across the weekend and Monday before the deadline, 12-18 remains the expected session.
    for moment in (
        datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc),
        datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc),
        datetime(2026, 12, 21, 23, 29, tzinfo=timezone.utc),
    ):
        h.now[0] = moment
        status, _, body = h.request(latest, query)
        assert status == 200 and body["expected_session"] == "2026-12-18" and body["freshness"] == "fresh"

    # Monday after the deadline without a refresh: immediately stale, no values.
    h.now[0] = datetime(2026, 12, 21, 23, 31, tzinfo=timezone.utc)
    status, headers, body = h.request(latest, query)
    assert status == 503
    assert body["error"]["code"] == "stale"
    assert body["error"]["as_of"] == "2026-12-18"
    assert body["error"]["expected_session"] == "2026-12-21"
    assert body["error"]["deadline_utc"] == "2026-12-21T23:30:00Z"
    assert "rows" not in body and "0.025" not in json.dumps(body)
    assert headers["cache-control"] == "private, no-store"

    # Explicit allow_stale returns the last verified snapshot with stale + original date.
    status, _, body = h.request(latest, query + "&allow_stale=true&symbol=AAPL")
    assert status == 200
    assert body["freshness"] == "stale"
    assert body["as_of"] == "2026-12-18"
    assert body["expected_session"] == "2026-12-21"
    assert body["published_at"] == "2026-12-18T23:00:00Z"
    assert body["rows"][0]["symbol"] == "AAPL" and body["rows"][0]["value"] == 0.025
    assert body["rows"][0]["rank_desc"] == 2  # split-invariant, full cross-section rank
    status, _, body = h.request(latest, query + "&allow_stale=maybe")
    assert status == 422 and body["error"]["code"] == "invalid_parameter"

    # New snapshot published after deadline is fresh again.
    _publish(h.store, tmp_path, as_of="2026-12-21")
    status, _, body = h.request(latest, query + "&allow_stale=false")
    assert status == 200 and body["freshness"] == "fresh" and body["as_of"] == "2026-12-21"


def test_http_single_symbol_consistency_second_factor_and_validation(tmp_path: Path):
    h = Harness(tmp_path)
    first = _publish(h.store, tmp_path)
    latest = f"/v1/factors/{FACTOR_5D}/latest"
    query = f"version=1.0&pool={POOL}"
    status, _, full = h.request(latest, query)
    assert status == 200 and len(full["rows"]) == 87
    aapl_full = next(row for row in full["rows"] if row["symbol"] == "AAPL")
    assert aapl_full == {"symbol": "AAPL", "value": 0.025, "rank_desc": 2, "reason": None}
    status, _, single = h.request(latest, query + "&symbol=AAPL")
    assert status == 200
    assert single["rows"] == [aapl_full]
    assert single["coverage"] == full["coverage"]
    assert single["snapshot_id"] == full["snapshot_id"]
    assert set(single) == set(full)  # no extra leaks

    status, _, body = h.request(latest, query + "&symbol=NOPE")
    assert status == 404 and body["error"]["code"] == "symbol_not_found"
    status, _, body = h.request(latest, f"version=1.0&pool={POOL}&symbol=000001")
    assert status == 404 and body["error"]["code"] == "symbol_not_found"
    status, _, body = h.request(latest, "version=1.0")
    assert status == 422 and body["error"]["code"] == "missing_parameter"
    status, _, body = h.request(latest, query + "&unexpected=1")
    assert status == 400 and body["error"]["code"] == "unknown_parameter"
    status, _, body = h.request(latest, query + "&allow_stale=true&allow_stale=false")
    assert status == 400 and body["error"]["code"] == "duplicate_parameter"
    status, _, body = h.request(latest, "version=9.9&pool=us_selected_equities_v2")
    assert status == 404 and body["error"]["code"] == "not_found"
    status, _, body = h.request(
        f"/v1/factors/{FACTOR_5D}/latest", "version=1.0&pool=cn_selected_equities_v3"
    )
    assert status == 404

    # Second factor: same route and app, only allowlist reference + snapshot differs.
    second = _publish(h.store, tmp_path, factor_id=FACTOR_3D)
    assert second["status"] == "published"
    status, _, body = h.request(
        f"/v1/factors/{FACTOR_3D}/latest", f"version=1.0&pool={POOL}&symbol=AAPL"
    )
    assert status == 200
    assert body["factor_id"] == FACTOR_3D and len(body["rows"]) == 1
    assert body["snapshot_id"].startswith(f"{FACTOR_3D}__1.0__")
    # Latest ret_5d pointer untouched.
    assert h.store.read_pointer(FACTOR_5D, "1.0", POOL)["snapshot_id"] == first["snapshot_id"]


def test_http_snapshot_history_known_at_pagination_and_errors(tmp_path: Path):
    h = Harness(tmp_path)
    r1 = _publish(h.store, tmp_path, as_of="2026-12-18")
    _publish(h.store, tmp_path, as_of="2026-12-21")
    _publish(
        h.store, tmp_path, as_of="2026-12-21",
        fixture=_variant(
            tmp_path, SESSIONS_1221, "corrected_fx",
            modify=lambda data: data["bars"]["AAPL"].__setitem__("2026-12-21", 103.0),
        ),
        correction_reason="vendor revision",
        published_at="2026-12-21T23:20:00Z",
    )
    snap = f"/v1/factors/{FACTOR_5D}/snapshots/{r1['snapshot_id']}"
    status, _, body = h.request(snap)
    assert status == 200
    assert body["freshness"] == "historical" and body["revision"] == 1
    assert body["published_at"] == "2026-12-18T23:00:00Z"
    assert body["as_of"] == body["expected_session"] == "2026-12-18"
    status, _, body = h.request(f"/v1/factors/{FACTOR_5D}/snapshots/missing")
    assert status == 404
    status, _, body = h.request(f"/v1/factors/{FACTOR_3D}/snapshots/{r1['snapshot_id']}")
    assert status == 404
    status, _, body = h.request(f"/v1/factors/{FACTOR_5D}/snapshots/{r1['snapshot_id']}", "x=1")
    assert status == 400

    history = f"/v1/factors/{FACTOR_5D}/history"
    base = f"version=1.0&pool={POOL}&start=2026-12-01&end=2026-12-31"
    status, _, body = h.request(history, base + "&known_at=2026-12-18T22:59:59Z&symbol=AAPL")
    assert status == 200 and body["items"] == [] and body["empty_segment"] is True
    assert body["pagination"] == {"limit": 50, "offset": 0, "total": 0, "has_more": False}
    status, _, body = h.request(history, base + "&known_at=2026-12-21T23:10:00Z&symbol=AAPL")
    assert [item["revision"] for item in body["items"]] == [1, 1]  # 12-18 r1; 12-21 r1 before correction
    assert [item["as_of"] for item in body["items"]] == ["2026-12-18", "2026-12-21"]
    assert all(item["freshness"] == "historical" for item in body["items"])
    status, _, body = h.request(history, base + "&known_at=2026-12-21T23:25:00Z&symbol=AAPL")
    assert [item["revision"] for item in body["items"]] == [1, 1, 2]
    assert [item["as_of"] for item in body["items"]] == ["2026-12-18", "2026-12-21", "2026-12-21"]
    values_1221 = [item["value"] for item in body["items"] if item["as_of"] == "2026-12-21"]
    assert values_1221 == [0.025, 0.03]
    status, _, body = h.request(history, base + "&known_at=2026-12-21T23:25:00Z&limit=1&offset=1&symbol=AAPL")
    assert len(body["items"]) == 1 and body["pagination"]["has_more"] is True
    status, _, body = h.request(history, base + "&known_at=2026-12-21T23:10:00Z&limit=500")
    assert status == 422
    status, _, body = h.request(history, base + "&known_at=2026-12-21T23:10:00")
    assert status == 422 and body["error"]["code"] == "invalid_known_at"
    status, _, body = h.request(
        history, f"version=1.0&pool={POOL}&start=2025-01-01&end=2026-12-31&known_at=2026-12-22T00:00:00Z"
    )
    assert status == 422 and body["error"]["code"] == "range_too_large"
    status, _, body = h.request(
        history, f"version=1.0&pool={POOL}&start=2026-12-31&end=2026-12-01&known_at=2026-12-22T00:00:00Z"
    )
    assert status == 422 and body["error"]["code"] == "invalid_date_range"


def test_http_rate_limit_and_immediate_revocation_before_store_read(tmp_path: Path):
    h = Harness(tmp_path)
    _publish(h.store, tmp_path)
    latest = f"/v1/factors/{FACTOR_5D}/latest"
    query = f"version=1.0&pool={POOL}"
    limiter = SlidingWindowRateLimiter()
    h._build(rate_limiter=limiter)
    status, _, _ = h.request(latest, query, token="lowrate-token")
    status, _, _ = h.request(latest, query, token="lowrate-token")
    assert status == 200
    status, headers, body = h.request(latest, query, token="lowrate-token")
    assert status == 429 and body["error"]["code"] == "rate_limited"
    assert int(headers["retry-after"]) >= 1
    h.now[0] = datetime(2026, 12, 22, 0, 1, 1, tzinfo=timezone.utc)
    status, _, _ = h.request(latest, query, token="lowrate-token")
    assert status == 200

    # Revoke token in policy provider; next request is 403 and performs no store read.
    h.set_policy({**_policy(), "tokens": [
        {**row, "revoked": True} if row["token_id"] == "owner" else row
        for row in _policy()["tokens"]
    ]})
    before = dict(h.backend.counts)
    status, _, body = h.request(latest, query, token="owner-token")
    assert status == 403 and body["error"]["code"] == "token_revoked"
    assert h.backend.counts["read"] == before["read"]

    # Policy provider failure fails closed without touching the store.
    def broken_provider():
        raise PolicyError(503, "auth_policy_invalid", "authentication policy is unavailable")

    h._build(policy_provider=broken_provider)
    before = dict(h.backend.counts)
    status, _, body = h.request(latest, query, token="owner-token")
    assert status == 503 and body["error"]["code"] == "auth_policy_invalid"
    assert h.backend.counts["read"] == before["read"]


def test_http_integrity_failure_never_degrades_and_recovers(tmp_path: Path):
    h = Harness(tmp_path)
    published = _publish(h.store, tmp_path)
    latest = f"/v1/factors/{FACTOR_5D}/latest"
    query = f"version=1.0&pool={POOL}"
    payload_sha = published["receipt"]["payload_sha256"]
    payload_key = h.store._key("objects", "sha256", f"{payload_sha}.json")
    original = h.backend.read_bytes(payload_key)
    h.backend.replace(payload_key, original[:-1] + b"X")
    for suffix in ("", "&allow_stale=true"):
        status, _, body = h.request(latest, query + suffix)
        assert status == 503 and body["error"]["code"] == "integrity_error"
        assert "rows" not in body and "AAPL" not in json.dumps(body)
    status, _, body = h.request(f"/v1/factors/{FACTOR_5D}/snapshots/{published['snapshot_id']}")
    assert status == 503 and body["error"]["code"] == "integrity_error"
    # Restore exact bytes: read succeeds again, pointer was never moved.
    h.backend.replace(payload_key, original)
    status, _, body = h.request(latest, query)
    assert status == 200 and body["snapshot_id"] == published["snapshot_id"]
    # Corrupt manifest similarly.
    manifest_key = h.store._key("manifests", "sha256", f"{published['receipt']['manifest_sha256']}.json")
    manifest_original = h.backend.read_bytes(manifest_key)
    h.backend.replace(manifest_key, manifest_original + b" ")
    status, _, body = h.request(latest, query)
    assert status == 503 and body["error"]["code"] == "integrity_error"
    h.backend.replace(manifest_key, manifest_original)
    # Missing payload object also fails closed.
    h.backend.delete(payload_key)
    status, _, body = h.request(latest, query)
    assert status == 503 and body["error"]["code"] == "integrity_error"
    h.backend.replace(payload_key, original)
    status, _, body = h.request(latest, query)
    assert status == 200


def test_http_100_gets_do_not_compute_or_write_and_online_imports_are_light(tmp_path: Path):
    # Online API import graph must not pull pandas/Qlib/models/market SDKs.
    code = (
        "import sys; import src.factor_api.app; "
        "print(sorted(m for m in ('pandas','numpy','qlib','yfinance','sklearn','xgboost',"
        "'lightgbm','akshare','baostock','efinance','exchange_calendars','pydantic') if m in sys.modules))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "[]"

    h = Harness(tmp_path)
    _publish(h.store, tmp_path)
    for key in h.backend.counts:
        h.backend.counts[key] = 0
    statuses = []
    sizes = []
    started = time.perf_counter()
    for _ in range(100):
        status, _, body = h.request(
            f"/v1/factors/{FACTOR_5D}/latest", f"version=1.0&pool={POOL}&symbol=AAPL"
        )
        statuses.append(status)
        sizes.append(len(json.dumps(body)))
    elapsed = time.perf_counter() - started
    assert statuses == [200] * 100
    assert set(sizes) == {sizes[0]}
    assert h.backend.counts["write"] == 0
    assert h.backend.counts["replace"] == 0
    assert h.backend.counts["delete"] == 0
    assert h.backend.counts["read"] <= 100 * 8  # bounded read-only verification, no computation
    assert elapsed < 10.0


def test_http_openapi_route_window_and_path_traversal(tmp_path: Path):
    spec_path = tmp_path / "openapi.json"
    spec_path.write_text(json.dumps({"openapi": "3.1.0", "paths": {}}), encoding="utf-8")
    h = Harness(tmp_path)
    _publish(h.store, tmp_path)
    h._build(openapi_path=spec_path)
    status, _, body = h.request("/openapi.json", token=None)
    assert status == 200 and body["openapi"] == "3.1.0"
    # Bad factor/snapshot path components and traversal attempts are rejected.
    for path in (
        "/v1/factors/../etc/passwd/latest",
        f"/v1/factors/{FACTOR_5D}/snapshots/..",
        f"/v1/factors/{FACTOR_5D}/latest/extra",
        "/v1/factors/x/unknown",
    ):
        status, _, _ = h.request(path, token="owner-token")
        assert status in {400, 404}
