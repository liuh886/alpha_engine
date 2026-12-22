"""Stdlib-only contracts, canonical serialization and validation for Factor API v1."""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Mapping

API_VERSION = "v1"
SNAPSHOT_PAYLOAD_SCHEMA = "factor_result_snapshot_v1"
MANIFEST_SCHEMA = "factor_result_manifest_v1"
RECEIPT_SCHEMA = "factor_result_receipt_v1"
ALLOWLIST_SCHEMA = "factor_publication_allowlist_v1"
SCHEDULE_SCHEMA = "factor_market_schedule_v1"
SNAPSHOT_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,220}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
ROW_REASONS = {
    "not_listed",
    "suspended",
    "insufficient_history",
    "missing_data",
    "not_applicable",
}
EXCLUDED_FROM_ELIGIBLE = {"not_listed", "suspended", "not_applicable"}

ENTRY_REQUIRED_FIELDS = (
    "factor_id",
    "factor_version",
    "definition_hash",
    "library_source",
    "library_sha256",
    "market",
    "pool_id",
    "pool_version",
    "pool_spec",
    "research_receipt_path",
    "research_receipt_sha256",
    "evidence_id",
    "evidence_status",
    "unit",
    "audience",
    "data_available_delay_minutes",
    "publication_window_minutes",
    "update_deadline_minutes",
    "min_coverage_ratio",
    "approval_record_path",
    "approval_record_sha256",
)
ENTRY_FORBIDDEN_FIELDS = {"expression", "formula", "fields", "definition", "implementation"}


class FactorContractError(ValueError):
    """A payload, manifest, receipt or configuration violates the v1 contract."""


def _reject_non_finite_constant(value: str) -> None:
    raise FactorContractError(f"non-finite JSON constant forbidden: {value}")


def loads_strict(text: str) -> Any:
    return json.loads(text, parse_constant=_reject_non_finite_constant)


def canonical_json_bytes(payload: Any) -> bytes:
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def canonical_pretty_bytes(payload: Any) -> bytes:
    return (
        json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False)
        + "\n"
    ).encode("utf-8")


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def assert_finite_json(value: Any, *, path: str = "$") -> None:
    if value is None or isinstance(value, (str, bool)):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise FactorContractError(f"non-finite number at {path}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            assert_finite_json(item, path=f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise FactorContractError(f"non-string key at {path}")
            assert_finite_json(item, path=f"{path}.{key}")
        return
    raise FactorContractError(f"unsupported JSON type at {path}: {type(value).__name__}")


def _require_sha(value: object, field: str) -> str:
    text = str(value or "")
    if not SHA256_PATTERN.fullmatch(text):
        raise FactorContractError(f"{field} must be 64-char lowercase sha256")
    return text


def _non_negative_int(value: object, field: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise FactorContractError(f"{field} must be an integer >= {minimum}")
    return value


def load_json_file(path: Path) -> Any:
    return loads_strict(Path(path).read_text(encoding="utf-8"))


def load_allowlist(path: Path) -> dict[str, Any]:
    payload = load_json_file(Path(path))
    return validate_allowlist(payload)


def validate_allowlist(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("schema_version") != ALLOWLIST_SCHEMA:
        raise FactorContractError(f"allowlist requires schema_version={ALLOWLIST_SCHEMA}")
    if str(payload.get("api_version") or "") != API_VERSION:
        raise FactorContractError("allowlist api_version must be v1")
    if payload.get("research_only") is not True or payload.get("trade_ready") is not False:
        raise FactorContractError("allowlist must keep research_only/trade_ready boundary")
    raw_entries = payload.get("entries")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise FactorContractError("allowlist entries are required")
    entries: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for index, raw in enumerate(raw_entries):
        if not isinstance(raw, dict):
            raise FactorContractError(f"allowlist entry {index} must be an object")
        if ENTRY_FORBIDDEN_FIELDS.intersection(raw):
            raise FactorContractError(
                f"allowlist entry {index} must reference formulas, not copy them"
            )
        missing = [field for field in ENTRY_REQUIRED_FIELDS if field not in raw]
        if missing:
            raise FactorContractError(f"allowlist entry {index} missing fields: {missing}")
        for field in ("definition_hash", "library_sha256", "pool_version", "research_receipt_sha256", "approval_record_sha256"):
            _require_sha(raw[field], f"entries[{index}].{field}")
        factor_id = str(raw["factor_id"]).strip()
        factor_version = str(raw["factor_version"]).strip()
        pool_id = str(raw["pool_id"]).strip()
        if not factor_id or not factor_version or not pool_id:
            raise FactorContractError(f"allowlist entry {index} has empty identity")
        market = str(raw["market"]).strip().lower()
        if market not in {"us", "cn"}:
            raise FactorContractError(f"allowlist entry {index} unsupported market: {market}")
        audience = raw["audience"]
        if not isinstance(audience, list) or not audience or not all(isinstance(a, str) and a.strip() for a in audience):
            raise FactorContractError(f"allowlist entry {index} audience must be non-empty strings")
        delay = _non_negative_int(raw["data_available_delay_minutes"], "data_available_delay_minutes", minimum=0)
        window = _non_negative_int(raw["publication_window_minutes"], "publication_window_minutes", minimum=1)
        deadline = _non_negative_int(raw["update_deadline_minutes"], "update_deadline_minutes", minimum=1)
        if deadline != delay + window:
            raise FactorContractError("update_deadline_minutes must equal delay + publication window")
        ratio = raw["min_coverage_ratio"]
        if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not 0 < float(ratio) <= 1:
            raise FactorContractError("min_coverage_ratio must be in (0, 1]")
        key = (factor_id, factor_version, pool_id)
        if key in seen:
            raise FactorContractError(f"duplicate allowlist identity: {key}")
        seen.add(key)
        entries.append(
            {
                **raw,
                "factor_id": factor_id,
                "factor_version": factor_version,
                "market": market,
                "pool_id": pool_id,
                "audience": list(audience),
                "data_available_delay_minutes": delay,
                "publication_window_minutes": window,
                "update_deadline_minutes": deadline,
                "min_coverage_ratio": float(ratio),
            }
        )
    result = {
        "schema_version": ALLOWLIST_SCHEMA,
        "api_version": API_VERSION,
        "entries": entries,
        "research_only": True,
        "trade_ready": False,
    }
    return result


def entry_index(allowlist: Mapping[str, Any]) -> dict[tuple[str, str, str], dict[str, Any]]:
    return {
        (entry["factor_id"], entry["factor_version"], entry["pool_id"]): entry
        for entry in allowlist["entries"]
    }


def validate_snapshot_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise FactorContractError("snapshot payload must be an object")
    required = {
        "factor_id",
        "factor_version",
        "pool",
        "market",
        "as_of",
        "expected_session",
        "evidence_status",
        "evidence_id",
        "coverage",
        "unit",
        "rows",
        "research_only",
        "trade_ready",
    }
    missing = sorted(required - set(payload))
    if missing:
        raise FactorContractError(f"snapshot payload missing fields: {missing}")
    assert_finite_json(payload)
    if payload.get("research_only") is not True or payload.get("trade_ready") is not False:
        raise FactorContractError("snapshot payload violates research_only/trade_ready boundary")
    coverage = payload.get("coverage")
    if not isinstance(coverage, dict):
        raise FactorContractError("snapshot coverage must be an object")
    total = _non_negative_int(coverage.get("total"), "coverage.total", minimum=1)
    eligible = _non_negative_int(coverage.get("eligible"), "coverage.eligible", minimum=1)
    valid = _non_negative_int(coverage.get("valid"), "coverage.valid", minimum=0)
    if not (valid <= eligible <= total):
        raise FactorContractError("coverage ordering invalid")
    rows = payload.get("rows")
    if not isinstance(rows, list) or len(rows) != total:
        raise FactorContractError("snapshot rows must cover every pool member exactly once")
    seen: set[str] = set()
    counted_valid = 0
    counted_eligible = 0
    excluded_counts: dict[str, int] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {"symbol", "value", "rank_desc", "reason"}:
            raise FactorContractError(f"row {index} must contain exactly symbol/value/rank_desc/reason")
        symbol = row.get("symbol")
        if not isinstance(symbol, str) or not symbol.strip() or symbol in seen:
            raise FactorContractError(f"row {index} symbol invalid or duplicated")
        seen.add(symbol)
        value = row.get("value")
        rank_desc = row.get("rank_desc")
        reason = row.get("reason")
        if value is None:
            if rank_desc is not None:
                raise FactorContractError(f"row {index} invalid row has rank")
            if not isinstance(reason, str) or reason not in ROW_REASONS:
                raise FactorContractError(f"row {index} invalid row requires a declared reason")
            excluded_counts[reason] = excluded_counts.get(reason, 0) + 1
            if reason not in EXCLUDED_FROM_ELIGIBLE:
                counted_eligible += 1
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                raise FactorContractError(f"row {index} value must be finite number or null")
            if reason is not None:
                raise FactorContractError(f"row {index} valid row must have null reason")
            if isinstance(rank_desc, bool) or not isinstance(rank_desc, (int, float)) or not float(rank_desc) >= 1.0:
                raise FactorContractError(f"row {index} valid row requires rank_desc >= 1")
            counted_valid += 1
            counted_eligible += 1
    if counted_valid != valid or counted_eligible != eligible:
        raise FactorContractError("coverage counts do not reconcile with rows")
    if "excluded" in coverage:
        excluded = coverage["excluded"]
        if not isinstance(excluded, dict) or excluded != excluded_counts:
            raise FactorContractError("coverage excluded counts do not reconcile with rows")
    if not isinstance(payload.get("unit"), str) or not payload["unit"]:
        raise FactorContractError("unit is required")
    return payload


def validate_manifest_identity(
    manifest: Any,
    *,
    entry: Mapping[str, Any],
    payload_sha256: str,
) -> dict[str, Any]:
    if not isinstance(manifest, dict) or manifest.get("schema_version") != MANIFEST_SCHEMA:
        raise FactorContractError(f"manifest requires schema_version={MANIFEST_SCHEMA}")
    assert_finite_json(manifest)
    if manifest.get("payload_sha256") != payload_sha256:
        raise FactorContractError("manifest payload digest differs from verified object")
    if manifest.get("factor_id") != entry["factor_id"] or manifest.get("factor_version") != entry["factor_version"]:
        raise FactorContractError("manifest factor identity mismatch")
    if manifest.get("pool") != entry["pool_id"] or manifest.get("market") != entry["market"]:
        raise FactorContractError("manifest pool/market mismatch")
    definition = manifest.get("definition")
    if not isinstance(definition, dict) or definition.get("implementation_hash") != entry["definition_hash"]:
        raise FactorContractError("manifest definition hash mismatch")
    pool_definition = manifest.get("pool_definition")
    if not isinstance(pool_definition, dict) or pool_definition.get("pool_version") != entry["pool_version"]:
        raise FactorContractError("manifest pool version mismatch")
    if manifest.get("research_receipt_sha256") != entry["research_receipt_sha256"]:
        raise FactorContractError("manifest research receipt mismatch")
    if manifest.get("approval_record_sha256") != entry["approval_record_sha256"]:
        raise FactorContractError("manifest approval record mismatch")
    if manifest.get("research_only") is not True or manifest.get("trade_ready") is not False:
        raise FactorContractError("manifest boundary changed")
    for field in ("source", "params", "known_time", "compute_time", "code", "environment"):
        if not isinstance(manifest.get(field), dict) or not manifest[field]:
            raise FactorContractError(f"manifest {field} binding is required")
    return manifest


def validate_receipt(receipt: Any) -> dict[str, Any]:
    if not isinstance(receipt, dict) or receipt.get("schema_version") != RECEIPT_SCHEMA:
        raise FactorContractError(f"receipt requires schema_version={RECEIPT_SCHEMA}")
    assert_finite_json(receipt)
    required = {
        "snapshot_id",
        "factor_id",
        "factor_version",
        "pool",
        "market",
        "as_of",
        "revision",
        "payload_sha256",
        "manifest_sha256",
        "available_at",
        "computed_at",
        "published_at",
        "known_at",
        "input_identity_sha256",
        "assembly_identity_sha256",
        "research_only",
        "trade_ready",
    }
    missing = sorted(required - set(receipt))
    if missing:
        raise FactorContractError(f"receipt missing fields: {missing}")
    if not SNAPSHOT_ID_PATTERN.fullmatch(str(receipt["snapshot_id"])):
        raise FactorContractError("receipt snapshot_id invalid")
    _non_negative_int(receipt["revision"], "revision", minimum=1)
    for field in ("payload_sha256", "manifest_sha256", "input_identity_sha256", "assembly_identity_sha256"):
        _require_sha(receipt[field], field)
    if receipt.get("research_only") is not True or receipt.get("trade_ready") is not False:
        raise FactorContractError("receipt boundary changed")
    return receipt


def unavailable_api_row_reason(value: Any) -> bool:
    return value not in ROW_REASONS
