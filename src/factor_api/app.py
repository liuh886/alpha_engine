"""Dependency-free ASGI router for private read-only Factor Results API v1.

Only the Python standard library is imported here.  No pandas, Qlib, model,
market SDK, research credential or computation helper is loaded by the online
process.  Authentication runs before any store read; responses are whitelisted
and carry ``Cache-Control: private, no-store``.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, unquote

from src.factor_api.contracts import (
    API_VERSION,
    FactorContractError,
    canonical_json_bytes,
    entry_index,
    load_allowlist,
    loads_strict,
    validate_allowlist,
)
from src.factor_api.freshness import (
    FactorScheduleError,
    MarketSchedule,
    evaluate_freshness,
    iso_z,
    parse_utc,
)
from src.factor_api.policy import (
    AuthPolicy,
    PolicyError,
    SlidingWindowRateLimiter,
    authenticate,
    factor_allowed,
    visible_entries,
)
from src.factor_api.store import (
    FactorSnapshotStore,
    StoreError,
    StoreIntegrityError,
    StoreNotFoundError,
)

ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_HISTORY_RANGE_DAYS = 366
DEFAULT_HISTORY_LIMIT = 50
MAX_HISTORY_LIMIT = 200
TOKEN_QUERY_KEYS = {"token", "access_token", "api_key", "apikey", "authorization"}


class ApiError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        extra: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ):
        self.status = status
        self.code = code
        self.message = message
        self.extra = dict(extra or {})
        self.headers = dict(headers or {})
        super().__init__(message)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _error_body(code: str, message: str, extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"error": {"code": code, "message": message}}
    if extra:
        body["error"].update(extra)
    return body


async def _send_json(
    send: Callable[..., Any],
    status: int,
    body: Mapping[str, Any],
    *,
    headers: Mapping[str, str] | None = None,
) -> None:
    data = canonical_json_bytes(dict(body))
    response_headers = [
        (b"content-type", b"application/json; charset=utf-8"),
        (b"content-length", str(len(data)).encode("ascii")),
        (b"cache-control", b"private, no-store"),
        (b"x-content-type-options", b"nosniff"),
    ]
    for name, value in (headers or {}).items():
        response_headers.append((str(name).lower().encode("latin-1"), str(value).encode("latin-1")))
    await send({"type": "http.response.start", "status": int(status), "headers": response_headers})
    await send({"type": "http.response.body", "body": data})


def _parse_query(scope: Mapping[str, Any]) -> dict[str, list[str]]:
    raw = scope.get("query_string") or b""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ApiError(400, "malformed_query", "query string is not UTF-8") from exc
    try:
        parsed = parse_qs(text, keep_blank_values=True, strict_parsing=bool(text))
    except ValueError as exc:
        raise ApiError(400, "malformed_query", "query string is malformed") from exc
    for key in parsed:
        if key.lower() in TOKEN_QUERY_KEYS:
            raise ApiError(400, "token_in_url_forbidden", "tokens must not be sent in the URL")
    return parsed


def _single_params(scope: Mapping[str, Any], allowed: set[str]) -> dict[str, str]:
    parsed = _parse_query(scope)
    for key, values in parsed.items():
        if len(values) != 1:
            raise ApiError(400, "duplicate_parameter", "each query parameter must appear once")
        if key not in allowed:
            raise ApiError(400, "unknown_parameter", "query parameter is not supported")
    return {key: values[0].strip() for key, values in parsed.items()}


def _require_nonempty(params: Mapping[str, str], field: str) -> str:
    value = params.get(field, "").strip()
    if not value:
        raise ApiError(422, "missing_parameter", f"{field} is required")
    return value


def _parse_bool(value: str | None, field: str) -> bool:
    if value is None:
        return False
    lowered = value.strip().lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise ApiError(422, "invalid_parameter", f"{field} must be true or false")


def _parse_iso_date(value: str, field: str) -> date:
    if not DATE_PATTERN.fullmatch(value):
        raise ApiError(422, "invalid_date", f"{field} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ApiError(422, "invalid_date", f"{field} is not a valid date") from exc


def _parse_known_at(value: str | None, now: datetime) -> datetime:
    if value is None:
        return now
    text = value.strip()
    if "T" not in text or not (text.endswith("Z") or re.search(r"[+-]\d{2}:\d{2}$", text)):
        raise ApiError(422, "invalid_known_at", "known_at must be a timezone-qualified UTC timestamp")
    try:
        return parse_utc(text)
    except FactorScheduleError as exc:
        raise ApiError(422, "invalid_known_at", "known_at is not a valid timestamp") from exc


def _parse_int(value: str | None, field: str, *, default: int, minimum: int, maximum: int) -> int:
    if value is None:
        return default
    if not re.fullmatch(r"\d+", value.strip()):
        raise ApiError(422, "invalid_parameter", f"{field} must be an integer")
    number = int(value.strip())
    if number < minimum or number > maximum:
        raise ApiError(422, "invalid_parameter", f"{field} must be between {minimum} and {maximum}")
    return number


def _row_for_symbol(payload: Mapping[str, Any], symbol: str) -> dict[str, Any]:
    for row in payload["rows"]:
        if row["symbol"] == symbol:
            return dict(row)
    raise ApiError(404, "symbol_not_found", "symbol is not a member of this snapshot pool")


def _response_from_snapshot(
    *,
    payload: Mapping[str, Any],
    receipt: Mapping[str, Any],
    entry: Mapping[str, Any],
    schedule: MarketSchedule,
    freshness: str,
    expected_session: str,
    deadline_utc: str,
    symbol: str | None = None,
) -> dict[str, Any]:
    rows = [dict(row) for row in payload["rows"]]
    if symbol is not None:
        rows = [_row_for_symbol(payload, symbol)]
    return {
        "factor_id": payload["factor_id"],
        "factor_version": payload["factor_version"],
        "pool": payload["pool"],
        "market": payload["market"],
        "snapshot_id": receipt["snapshot_id"],
        "revision": receipt["revision"],
        "as_of": payload["as_of"],
        "expected_session": expected_session,
        "available_at": receipt["available_at"],
        "published_at": receipt["published_at"],
        "deadline_utc": deadline_utc,
        "freshness": freshness,
        "evidence_status": payload["evidence_status"],
        "evidence_id": payload["evidence_id"],
        "coverage": payload["coverage"],
        "unit": payload["unit"],
        "rows": rows,
        "research_only": True,
        "trade_ready": False,
    }


def _historical_deadline(entry: Mapping[str, Any], schedule: MarketSchedule, as_of: str) -> str:
    try:
        return iso_z(schedule.deadline_utc(entry, as_of))
    except FactorScheduleError:
        return iso_z(schedule.available_at(entry, as_of))


def create_app(
    *,
    allowlist: Mapping[str, Any] | Path,
    schedule: MarketSchedule | Mapping[str, Any] | Path,
    store: FactorSnapshotStore,
    policy_provider: Callable[[], AuthPolicy],
    clock: Callable[[], datetime] | None = None,
    rate_limiter: SlidingWindowRateLimiter | None = None,
    openapi_path: Path | None = None,
) -> Callable[..., Any]:
    """Create the ASGI application with injectable clock/auth/store for tests."""

    if isinstance(allowlist, (str, Path)):
        validated_allowlist = load_allowlist(Path(allowlist))
    else:
        validated_allowlist = validate_allowlist(dict(allowlist))
    entries = list(validated_allowlist["entries"])
    entries_by_key = entry_index(validated_allowlist)
    if isinstance(schedule, (str, Path)):
        loaded_schedule = MarketSchedule.from_file(Path(schedule))
    elif isinstance(schedule, Mapping):
        loaded_schedule = MarketSchedule.from_dict(dict(schedule))
    else:
        loaded_schedule = schedule
    limiter = rate_limiter or SlidingWindowRateLimiter()
    get_now = clock or _now_utc
    openapi_document: Any | None = None
    if openapi_path is not None and Path(openapi_path).is_file():
        openapi_document = loads_strict(Path(openapi_path).read_text(encoding="utf-8"))

    def _lookup_entry(factor_id: str, version: str, pool: str) -> dict[str, Any]:
        entry = entries_by_key.get((factor_id, version, pool))
        if entry is None:
            raise ApiError(404, "not_found", "factor/version/pool is not published")
        return entry

    def _authorize_factor(policy: AuthPolicy, token: Any, entry: Mapping[str, Any]) -> None:
        if not factor_allowed(policy, token, entry["factor_id"], entry["factor_version"]):
            raise ApiError(403, "forbidden", "factor version is not available to this token")

    def _read_verified(entry: Mapping[str, Any], receipt: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return store.read_verified_snapshot(receipt, entry=entry)
        except StoreIntegrityError:
            raise ApiError(
                503,
                "integrity_error",
                "snapshot integrity verification failed; no data returned",
            ) from None
        except StoreNotFoundError:
            raise ApiError(
                503,
                "integrity_error",
                "snapshot object is unavailable; no data returned",
            ) from None

    def _list_factors(policy: AuthPolicy, token: Any) -> dict[str, Any]:
        rows = []
        for entry in visible_entries(policy, token, entries):
            rows.append(
                {
                    "factor_id": entry["factor_id"],
                    "factor_version": entry["factor_version"],
                    "market": entry["market"],
                    "pool_id": entry["pool_id"],
                    "evidence_status": entry["evidence_status"],
                    "evidence_id": entry["evidence_id"],
                    "unit": entry["unit"],
                    "update_deadline_minutes": entry["update_deadline_minutes"],
                    "min_coverage_ratio": entry["min_coverage_ratio"],
                }
            )
        rows.sort(key=lambda row: (row["factor_id"], row["factor_version"], row["pool_id"]))
        return {
            "factors": rows,
            "api_version": API_VERSION,
            "research_only": True,
            "trade_ready": False,
        }

    def _latest(policy: AuthPolicy, token: Any, factor_id: str, params: Mapping[str, str], now: datetime) -> dict[str, Any]:
        version = _require_nonempty(params, "version")
        pool = _require_nonempty(params, "pool")
        allow_stale = _parse_bool(params.get("allow_stale"), "allow_stale")
        symbol = params.get("symbol")
        if symbol is not None and not symbol:
            raise ApiError(422, "invalid_parameter", "symbol must be non-empty when provided")
        entry = _lookup_entry(factor_id, version, pool)
        _authorize_factor(policy, token, entry)
        pointer = None
        try:
            pointer = store.read_pointer(factor_id, version, pool)
        except StoreIntegrityError:
            raise ApiError(503, "integrity_error", "latest pointer is corrupt; no data returned") from None
        if pointer is None:
            raise ApiError(503, "unavailable", "no verified snapshot is available")
        try:
            receipt = store.get_receipt(factor_id, version, pool, pointer["snapshot_id"])
        except StoreNotFoundError:
            raise ApiError(503, "integrity_error", "latest pointer target is missing; no data returned") from None
        except StoreIntegrityError:
            raise ApiError(503, "integrity_error", "stored receipt is corrupt; no data returned") from None
        if (
            receipt["payload_sha256"] != pointer.get("payload_sha256")
            or receipt["manifest_sha256"] != pointer.get("manifest_sha256")
            or receipt["revision"] != pointer.get("revision")
            or receipt["as_of"] != pointer.get("as_of")
        ):
            raise ApiError(503, "integrity_error", "latest pointer binding mismatch; no data returned")
        verified = _read_verified(entry, receipt)
        freshness = evaluate_freshness(
            as_of=receipt["as_of"], entry=entry, schedule=loaded_schedule, now_utc=now
        )
        if freshness["freshness"] == "stale" and not allow_stale:
            raise ApiError(
                503,
                "stale",
                "latest verified snapshot is stale; no values returned",
                extra={
                    "as_of": receipt["as_of"],
                    "expected_session": freshness["expected_session"],
                    "deadline_utc": freshness["deadline_utc"],
                    "published_at": receipt["published_at"],
                },
            )
        expected = freshness["expected_session"] or verified["payload"]["expected_session"]
        deadline = freshness["deadline_utc"] or _historical_deadline(entry, loaded_schedule, receipt["as_of"])
        return _response_from_snapshot(
            payload=verified["payload"],
            receipt=receipt,
            entry=entry,
            schedule=loaded_schedule,
            freshness=freshness["freshness"],
            expected_session=expected,
            deadline_utc=deadline,
            symbol=symbol,
        )

    def _snapshot_by_id(policy: AuthPolicy, token: Any, factor_id: str, snapshot_id: str) -> dict[str, Any]:
        factor_entries = [
            entry for entry in entries if entry["factor_id"] == factor_id
        ]
        if not factor_entries:
            raise ApiError(404, "not_found", "snapshot not found")
        if not any(
            factor_allowed(policy, token, entry["factor_id"], entry["factor_version"])
            for entry in factor_entries
        ):
            raise ApiError(403, "forbidden", "factor version is not available to this token")
        try:
            receipt = store.get_receipt_by_id(factor_id, snapshot_id)
        except StoreNotFoundError:
            raise ApiError(404, "not_found", "snapshot not found") from None
        except StoreIntegrityError:
            raise ApiError(503, "integrity_error", "snapshot index is corrupt; no data returned") from None
        entry = entries_by_key.get((receipt["factor_id"], receipt["factor_version"], receipt["pool"]))
        if entry is None:
            raise ApiError(404, "not_found", "snapshot is not in the publication allowlist")
        _authorize_factor(policy, token, entry)
        verified = _read_verified(entry, receipt)
        return _response_from_snapshot(
            payload=verified["payload"],
            receipt=receipt,
            entry=entry,
            schedule=loaded_schedule,
            freshness="historical",
            expected_session=verified["payload"]["expected_session"],
            deadline_utc=_historical_deadline(entry, loaded_schedule, receipt["as_of"]),
        )

    def _history(policy: AuthPolicy, token: Any, factor_id: str, params: Mapping[str, str], now: datetime) -> dict[str, Any]:
        version = _require_nonempty(params, "version")
        pool = _require_nonempty(params, "pool")
        start = _require_nonempty(params, "start")
        end = _require_nonempty(params, "end")
        start_date = _parse_iso_date(start, "start")
        end_date = _parse_iso_date(end, "end")
        if start_date > end_date:
            raise ApiError(422, "invalid_date_range", "start must be <= end")
        if (end_date - start_date).days > MAX_HISTORY_RANGE_DAYS:
            raise ApiError(422, "range_too_large", "history date range exceeds 366 days")
        symbol = params.get("symbol")
        if symbol is not None and not symbol:
            raise ApiError(422, "invalid_parameter", "symbol must be non-empty when provided")
        known_at_dt = _parse_known_at(params.get("known_at"), now)
        limit = _parse_int(
            params.get("limit"), "limit", default=DEFAULT_HISTORY_LIMIT, minimum=1, maximum=MAX_HISTORY_LIMIT
        )
        offset = _parse_int(params.get("offset"), "offset", default=0, minimum=0, maximum=1_000_000)
        entry = _lookup_entry(factor_id, version, pool)
        _authorize_factor(policy, token, entry)
        receipts = store.history_receipts(
            factor_id=factor_id,
            factor_version=version,
            pool_id=pool,
            start=start,
            end=end,
            known_at=iso_z(known_at_dt),
        )
        total = len(receipts)
        page = receipts[offset : offset + limit]
        items: list[dict[str, Any]] = []
        for receipt in page:
            verified = _read_verified(entry, receipt)
            payload = verified["payload"]
            item: dict[str, Any] = {
                "snapshot_id": receipt["snapshot_id"],
                "revision": receipt["revision"],
                "as_of": receipt["as_of"],
                "expected_session": payload["expected_session"],
                "available_at": receipt["available_at"],
                "published_at": receipt["published_at"],
                "known_at": receipt["known_at"],
                "freshness": "historical",
                "correction_reason": receipt.get("correction_reason"),
                "coverage": payload["coverage"],
            }
            if symbol is not None:
                row = _row_for_symbol(payload, symbol)
                item.update(
                    {
                        "symbol": row["symbol"],
                        "value": row["value"],
                        "rank_desc": row["rank_desc"],
                        "reason": row["reason"],
                    }
                )
            else:
                item["rows"] = [dict(row) for row in payload["rows"]]
            items.append(item)
        return {
            "factor_id": entry["factor_id"],
            "factor_version": entry["factor_version"],
            "pool": entry["pool_id"],
            "market": entry["market"],
            "symbol": symbol,
            "start": start,
            "end": end,
            "known_at": iso_z(known_at_dt),
            "items": items,
            "empty_segment": total == 0,
            "pagination": {
                "limit": limit,
                "offset": offset,
                "total": total,
                "has_more": offset + len(page) < total,
            },
            "research_only": True,
            "trade_ready": False,
        }

    async def app(scope: Mapping[str, Any], receive: Callable[..., Any], send: Callable[..., Any]) -> None:
        if scope.get("type") != "http":
            return
        method = str(scope.get("method") or "GET").upper()
        path = unquote(str(scope.get("path") or "/"))
        try:
            if method != "GET":
                raise ApiError(405, "method_not_allowed", "only GET is supported", headers={"Allow": "GET"})
            if path in {"/health", "/healthz"}:
                await _send_json(
                    send,
                    200,
                    {"status": "ok", "service": "alpha-engine-factor-api", "api_version": API_VERSION},
                )
                return
            if path == "/openapi.json":
                if openapi_document is None:
                    raise ApiError(404, "not_found", "OpenAPI document is not configured")
                await _send_json(send, 200, openapi_document)
                return
            if not path.startswith("/v1/factors"):
                raise ApiError(404, "not_found", "route not found")

            raw_headers = scope.get("headers") or []
            authorization_values = [
                value.decode("latin-1")
                for name, value in raw_headers
                if bytes(name).lower() == b"authorization"
            ]
            if len(authorization_values) > 1:
                raise ApiError(400, "malformed_request", "multiple Authorization headers are not allowed")
            authorization = authorization_values[0] if authorization_values else None

            # Reject malformed queries/token-in-URL before authentication or store access.
            _parse_query(scope)

            try:
                policy = policy_provider()
            except PolicyError as exc:
                raise ApiError(exc.status, exc.code, exc.message) from None
            except Exception:
                raise ApiError(503, "auth_policy_invalid", "authentication policy is unavailable") from None
            try:
                token = authenticate(policy, authorization)
            except PolicyError as exc:
                headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else {}
                raise ApiError(exc.status, exc.code, exc.message, headers=headers) from None
            now = get_now()
            if now.tzinfo is None:
                now = now.replace(tzinfo=timezone.utc)
            now = now.astimezone(timezone.utc)
            allowed_rate, retry_after = limiter.check(token.token_id, token.rate_limit_per_minute, now.timestamp())
            if not allowed_rate:
                raise ApiError(
                    429,
                    "rate_limited",
                    "rate limit exceeded",
                    headers={"Retry-After": str(retry_after)},
                )

            parts = [segment for segment in path.strip("/").split("/")]
            if parts[:2] != ["v1", "factors"]:
                raise ApiError(404, "not_found", "route not found")
            if len(parts) == 2:
                params = _single_params(scope, set())
                if params:
                    raise ApiError(400, "unknown_parameter", "no query parameters are supported")
                await _send_json(send, 200, _list_factors(policy, token))
                return
            if len(parts) < 4:
                raise ApiError(404, "not_found", "route not found")
            factor_id = parts[2]
            if not ID_PATTERN.fullmatch(factor_id) or ".." in factor_id:
                raise ApiError(404, "not_found", "route not found")
            action = parts[3]
            if action == "latest" and len(parts) == 4:
                params = _single_params(scope, {"version", "pool", "symbol", "allow_stale"})
                body = _latest(policy, token, factor_id, params, now)
                await _send_json(send, 200, body)
                return
            if action == "history" and len(parts) == 4:
                params = _single_params(scope, {"version", "pool", "symbol", "start", "end", "known_at", "limit", "offset"})
                body = _history(policy, token, factor_id, params, now)
                await _send_json(send, 200, body)
                return
            if action == "snapshots" and len(parts) == 5:
                snapshot_id = parts[4]
                if (
                    not ID_PATTERN.fullmatch(snapshot_id)
                    or ".." in snapshot_id
                    or snapshot_id in {".", ".."}
                ):
                    raise ApiError(404, "not_found", "snapshot not found")
                params = _single_params(scope, set())
                if params:
                    raise ApiError(400, "unknown_parameter", "no query parameters are supported")
                body = _snapshot_by_id(policy, token, factor_id, snapshot_id)
                await _send_json(send, 200, body)
                return
            raise ApiError(404, "not_found", "route not found")
        except ApiError as exc:
            await _send_json(send, exc.status, _error_body(exc.code, exc.message, exc.extra), headers=exc.headers)
        except StoreError:
            await _send_json(send, 503, _error_body("integrity_error", "storage verification failed; no data returned"))
        except Exception:
            await _send_json(send, 500, _error_body("internal_error", "internal server error"))

    app.factor_allowlist = validated_allowlist  # type: ignore[attr-defined]
    app.factor_schedule = loaded_schedule  # type: ignore[attr-defined]
    return app
