"""Batch publication boundary: build manifests, receipts and immutable snapshots.

This module is imported only by batch commands/tests, never by the online API
process.  It validates the allowlist entry against the canonical factor
library, pool identity, research receipt and approval record, enforces coverage
and correction-revision rules, then writes immutable objects before advancing
the latest pointer.
"""

from __future__ import annotations

import json
import math
import platform
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from src.factor_api.contracts import (
    FactorContractError,
    MANIFEST_SCHEMA,
    RECEIPT_SCHEMA,
    SNAPSHOT_PAYLOAD_SCHEMA,
    canonical_json_bytes,
    sha256_bytes,
    validate_manifest_identity,
    validate_snapshot_payload,
)
from src.factor_api.freshness import MarketSchedule, iso_z, parse_utc
from src.factor_api.store import FactorSnapshotStore

GENERATOR_VERSION = "factor_api_publisher_v1"
CONTRACT_FILES = (
    "src/factor_api/contracts.py",
    "src/factor_api/freshness.py",
    "src/factor_api/publication.py",
    "src/factor_api/store.py",
    "src/factors/ohlcv_results.py",
)


class PublicationBlocked(ValueError):
    """The snapshot cannot be published under the allowlist/contract."""

    def __init__(self, reasons: list[str] | tuple[str, ...]):
        self.reasons = [str(reason) for reason in reasons]
        super().__init__("; ".join(self.reasons))


def _sha256_file(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _strict_json(path: Path) -> dict[str, Any]:
    from src.factor_api.contracts import loads_strict

    payload = loads_strict(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise PublicationBlocked([f"json_mapping_required:{path}"])
    return payload


def code_identity(root: Path) -> dict[str, Any]:
    root = root.resolve()
    files: dict[str, str] = {}
    for relative in CONTRACT_FILES:
        path = root / relative
        if not path.is_file():
            raise PublicationBlocked([f"code_identity_missing_file:{relative}"])
        files[relative] = _sha256_file(path)
    return {
        "generator_version": GENERATOR_VERSION,
        "files": files,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "canonicalization": "canonical_json_v1",
    }


def validate_entry_against_repo(root: Path, entry: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the allowlist reference against canonical library/pool/receipts."""

    from src.factors.ohlcv_results import (
        FactorComputationBlocked,
        resolve_factor_definition,
        resolve_pool,
        sha256_file,
    )

    root = root.resolve()
    reasons: list[str] = []
    try:
        definition, definition_meta = resolve_factor_definition(
            root=root,
            factor_id=entry["factor_id"],
            factor_version=entry["factor_version"],
            library_path=entry["library_source"],
        )
    except FactorComputationBlocked as exc:
        raise PublicationBlocked(exc.reasons) from exc
    if definition_meta["implementation_hash"] != entry["definition_hash"]:
        reasons.append("definition_hash_mismatch")
    if definition_meta["library_sha256"] != entry["library_sha256"]:
        reasons.append("library_sha256_mismatch")
    if str(definition.status) != str(entry["evidence_status"]):
        reasons.append(f"definition_status_mismatch:{definition.status}!={entry['evidence_status']}")

    try:
        pool_path, symbols, pool_rel = resolve_pool(
            root=root, market=entry["market"], pool_id=entry["pool_id"]
        )
    except FactorComputationBlocked as exc:
        raise PublicationBlocked(exc.reasons) from exc
    if sha256_file(pool_path) != entry["pool_version"]:
        reasons.append("pool_version_mismatch")
    if pool_rel != entry["pool_spec"]:
        reasons.append("pool_spec_mismatch")
    if "QQQ" in symbols:
        reasons.append("reference_in_candidate_pool")

    receipt_path = (root / entry["research_receipt_path"]).resolve()
    if not receipt_path.is_relative_to(root) or not receipt_path.is_file():
        reasons.append("research_receipt_missing")
        receipt = {}
    else:
        if _sha256_file(receipt_path) != entry["research_receipt_sha256"]:
            reasons.append("research_receipt_sha256_mismatch")
        receipt = _strict_json(receipt_path)
        for field, expected in (
            ("factor_id", entry["factor_id"]),
            ("factor_version", entry["factor_version"]),
            ("implementation_hash", entry["definition_hash"]),
            ("market", entry["market"]),
            ("pool_id", entry["pool_id"]),
            ("pool_version", entry["pool_version"]),
            ("evidence_status", entry["evidence_status"]),
            ("receipt_id", entry["evidence_id"]),
        ):
            if receipt.get(field) != expected:
                reasons.append(f"research_receipt_field_mismatch:{field}")
        if receipt.get("research_only") is not True or receipt.get("trade_ready") is not False:
            reasons.append("research_receipt_boundary_invalid")

    approval_path = (root / entry["approval_record_path"]).resolve()
    if not approval_path.is_relative_to(root) or not approval_path.is_file():
        reasons.append("approval_record_missing")
        approval = {}
    else:
        if _sha256_file(approval_path) != entry["approval_record_sha256"]:
            reasons.append("approval_record_sha256_mismatch")
        approval = _strict_json(approval_path)
        for field, expected in (
            ("factor_id", entry["factor_id"]),
            ("factor_version", entry["factor_version"]),
            ("definition_hash", entry["definition_hash"]),
            ("market", entry["market"]),
            ("pool_id", entry["pool_id"]),
            ("pool_version", entry["pool_version"]),
            ("research_receipt_sha256", entry["research_receipt_sha256"]),
            ("audience", entry["audience"]),
        ):
            if approval.get(field) != expected:
                reasons.append(f"approval_record_field_mismatch:{field}")
        if not str(approval.get("approved_by") or "").strip():
            reasons.append("approval_record_approved_by_missing")
        if approval.get("research_only") is not True or approval.get("trade_ready") is not False:
            reasons.append("approval_record_boundary_invalid")

    if reasons:
        raise PublicationBlocked(reasons)
    return {
        "definition": definition,
        "definition_meta": definition_meta,
        "pool_path": pool_path,
        "pool_rel": pool_rel,
        "pool_symbols": symbols,
        "research_receipt": receipt,
        "approval_record": approval,
    }


def _validate_result(result: Mapping[str, Any], entry: Mapping[str, Any], validation: Mapping[str, Any]) -> None:
    reasons: list[str] = []
    if result.get("factor_id") != entry["factor_id"] or result.get("factor_version") != entry["factor_version"]:
        reasons.append("computation_factor_identity_mismatch")
    if result.get("market") != entry["market"] or result.get("pool_id") != entry["pool_id"]:
        reasons.append("computation_market_or_pool_mismatch")
    if result.get("pool_version") != entry["pool_version"]:
        reasons.append("computation_pool_version_mismatch")
    definition = result.get("definition") if isinstance(result.get("definition"), Mapping) else {}
    if definition.get("implementation_hash") != entry["definition_hash"]:
        reasons.append("computation_definition_hash_mismatch")
    source = result.get("source") if isinstance(result.get("source"), Mapping) else {}
    if not source.get("data_hash") or not source.get("slice_id"):
        reasons.append("computation_source_identity_missing")
    if int(result.get("unexplained_missing", 0)) != 0:
        reasons.append("unexplained_missing_present")
    coverage = result.get("coverage") if isinstance(result.get("coverage"), Mapping) else {}
    try:
        valid = int(coverage.get("valid", 0))
        eligible = int(coverage.get("eligible", 0))
        ratio = valid / eligible if eligible else 0.0
    except (TypeError, ValueError, ZeroDivisionError):
        reasons.append("computation_coverage_invalid")
        ratio = 0.0
    if ratio < float(entry["min_coverage_ratio"]):
        reasons.append(
            f"coverage_below_threshold:{ratio:.6f}<{float(entry['min_coverage_ratio']):.6f}"
        )
    if result.get("unit") != entry["unit"]:
        reasons.append("computation_unit_mismatch")
    pool_symbols = list(validation["pool_symbols"])
    rows = result.get("rows") if isinstance(result.get("rows"), list) else []
    row_symbols = [row.get("symbol") for row in rows if isinstance(row, Mapping)]
    if sorted(row_symbols) != sorted(pool_symbols) or len(row_symbols) != len(pool_symbols):
        reasons.append("computation_must_cover_exact_pool")
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        value = row.get("value")
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value))):
            reasons.append(f"non_finite_or_invalid_value:{row.get('symbol')}")
    if reasons:
        raise PublicationBlocked(reasons)


def _snapshot_id(factor_id: str, version: str, pool: str, as_of: str, payload_sha: str) -> str:
    raw = f"{factor_id}__{version}__{pool}__{as_of}__{payload_sha[:12]}"
    safe = "".join(char if (char.isalnum() or char in "._-") else "-" for char in raw)
    return safe[:220]


def build_documents(
    *,
    root: Path,
    entry: Mapping[str, Any],
    result: Mapping[str, Any],
    schedule: MarketSchedule,
    computed_at_utc: str,
    published_at_utc: str,
    correction_reason: str | None,
    validation: Mapping[str, Any],
    existing_receipts: list[Mapping[str, Any]],
    code_info: Mapping[str, Any],
) -> dict[str, Any]:
    _validate_result(result, entry, validation)
    computed_at = parse_utc(computed_at_utc)
    published_at = parse_utc(published_at_utc)
    as_of = str(result["as_of"])
    try:
        available_at = schedule.available_at(entry, as_of)
    except Exception as exc:  # pragma: no cover - schedule error is surfaced
        raise PublicationBlocked([f"available_at_unavailable:{exc}"]) from exc
    if computed_at < available_at:
        raise PublicationBlocked(
            [f"computed_before_data_available:{iso_z(computed_at)}<{iso_z(available_at)}"]
        )
    if published_at < computed_at:
        raise PublicationBlocked(["published_at_before_computed_at"])
    source = dict(result["source"])
    coverage = dict(result["coverage"])
    payload = {
        "factor_id": entry["factor_id"],
        "factor_version": entry["factor_version"],
        "pool": entry["pool_id"],
        "market": entry["market"],
        "as_of": as_of,
        "expected_session": as_of,
        "evidence_status": entry["evidence_status"],
        "evidence_id": entry["evidence_id"],
        "coverage": coverage,
        "unit": entry["unit"],
        "rows": list(result["rows"]),
        "research_only": True,
        "trade_ready": False,
    }
    try:
        validate_snapshot_payload(payload)
    except FactorContractError as exc:
        raise PublicationBlocked([f"payload_contract_invalid:{exc}"]) from exc
    payload_bytes = canonical_json_bytes(payload)
    payload_sha = sha256_bytes(payload_bytes)

    for existing in existing_receipts:
        if existing.get("payload_sha256") == payload_sha:
            return {"existing_receipt": dict(existing), "payload": payload, "payload_sha": payload_sha}

    same_as_of = [row for row in existing_receipts if row.get("as_of") == as_of]
    if same_as_of:
        if not correction_reason or not str(correction_reason).strip():
            raise PublicationBlocked(["correction_reason_required_for_same_as_of_revision"])
        revision = max(int(row["revision"]) for row in same_as_of) + 1
    else:
        revision = 1
    snapshot_id = _snapshot_id(
        entry["factor_id"], entry["factor_version"], entry["pool_id"], as_of, payload_sha
    )
    references = sorted(
        set(
            (source.get("data_contract") or {}).get("references")
            or validation.get("research_receipt", {}).get("references")
            or ["QQQ"]
        )
    )
    definition_meta = dict(result["definition"])
    params: dict[str, object] = {
        "kind": result["kind"],
        "field": result["field"],
        "required_positions": int(result["required_positions"]),
        "sessions": list(result["sessions"]),
        "price_mode": source.get("price_mode"),
        "lifecycle_mask_mode": source.get("lifecycle_mask_mode"),
        "min_coverage_ratio": float(entry["min_coverage_ratio"]),
        "rank_method": result["rank_method"],
        "unit": entry["unit"],
    }
    for key in ("lag", "window", "required_price_positions", "required_volume_positions"):
        if key in result:
            params[key] = int(result[key])
    manifest = {
        "schema_version": MANIFEST_SCHEMA,
        "snapshot_id": snapshot_id,
        "factor_id": entry["factor_id"],
        "factor_version": entry["factor_version"],
        "pool": entry["pool_id"],
        "market": entry["market"],
        "as_of": as_of,
        "revision": revision,
        "definition": {
            "factor_id": definition_meta["factor_id"],
            "factor_version": definition_meta["factor_version"],
            "implementation_hash": definition_meta["implementation_hash"],
            "library_source": definition_meta["library_source"],
            "library_sha256": definition_meta["library_sha256"],
            "status": definition_meta["status"],
        },
        "pool_definition": {
            "pool_id": entry["pool_id"],
            "pool_version": entry["pool_version"],
            "pool_spec": entry["pool_spec"],
            "symbol_count": int(result["pool_symbol_count"]),
        },
        "references": references,
        "source": source,
        "params": params,
        "known_time": {"as_of": as_of, "available_at": iso_z(available_at)},
        "compute_time": {"computed_at": iso_z(computed_at)},
        "code": dict(code_info),
        "environment": {
            "python_version": sys.version.split()[0],
            "platform": platform.platform(),
            "canonicalization": "canonical_json_v1",
        },
        "research_receipt_sha256": entry["research_receipt_sha256"],
        "approval_record_sha256": entry["approval_record_sha256"],
        "payload_sha256": payload_sha,
        "research_only": True,
        "trade_ready": False,
    }
    try:
        validate_manifest_identity(manifest, entry=entry, payload_sha256=payload_sha)
    except FactorContractError as exc:
        raise PublicationBlocked([f"manifest_contract_invalid:{exc}"]) from exc
    manifest_bytes = canonical_json_bytes(manifest)
    manifest_sha = sha256_bytes(manifest_bytes)
    input_identity = sha256_bytes(
        canonical_json_bytes(
            {
                "factor_id": entry["factor_id"],
                "factor_version": entry["factor_version"],
                "definition_hash": entry["definition_hash"],
                "pool_version": entry["pool_version"],
                "data_hash": source.get("data_hash"),
                "slice_id": source.get("slice_id"),
                "sessions": list(result["sessions"]),
                "params": manifest["params"],
            }
        )
    )
    assembly_identity = sha256_bytes(
        canonical_json_bytes(
            {
                "snapshot_id": snapshot_id,
                "payload_sha256": payload_sha,
                "manifest_sha256": manifest_sha,
                "revision": revision,
            }
        )
    )
    receipt = {
        "schema_version": RECEIPT_SCHEMA,
        "snapshot_id": snapshot_id,
        "factor_id": entry["factor_id"],
        "factor_version": entry["factor_version"],
        "pool": entry["pool_id"],
        "market": entry["market"],
        "as_of": as_of,
        "revision": revision,
        "payload_sha256": payload_sha,
        "manifest_sha256": manifest_sha,
        "available_at": iso_z(available_at),
        "computed_at": iso_z(computed_at),
        "published_at": iso_z(published_at),
        "known_at": iso_z(published_at),
        "correction_reason": str(correction_reason) if correction_reason else None,
        "input_identity_sha256": input_identity,
        "assembly_identity_sha256": assembly_identity,
        "research_only": True,
        "trade_ready": False,
    }
    return {
        "existing_receipt": None,
        "snapshot_id": snapshot_id,
        "revision": revision,
        "payload": payload,
        "payload_sha": payload_sha,
        "manifest": manifest,
        "manifest_sha": manifest_sha,
        "receipt": receipt,
    }


def publish_snapshot(
    store: FactorSnapshotStore,
    *,
    root: Path,
    entry: Mapping[str, Any],
    result: Mapping[str, Any],
    schedule: MarketSchedule,
    computed_at_utc: str,
    published_at_utc: str,
    correction_reason: str | None = None,
) -> dict[str, Any]:
    validation = validate_entry_against_repo(root, entry)
    existing_receipts = store.list_receipts(entry["factor_id"], entry["factor_version"], entry["pool_id"])
    docs = build_documents(
        root=root,
        entry=entry,
        result=result,
        schedule=schedule,
        computed_at_utc=computed_at_utc,
        published_at_utc=published_at_utc,
        correction_reason=correction_reason,
        validation=validation,
        existing_receipts=existing_receipts,
        code_info=code_identity(root),
    )
    if docs["existing_receipt"] is not None:
        receipt = docs["existing_receipt"]
        store.read_verified_snapshot(receipt, entry=entry)
        pointer = store.read_pointer(entry["factor_id"], entry["factor_version"], entry["pool_id"])
        return {
            "status": "already_published",
            "snapshot_id": receipt["snapshot_id"],
            "revision": receipt["revision"],
            "as_of": receipt["as_of"],
            "pointer": pointer,
            "receipt": receipt,
            "coverage": docs["payload"]["coverage"],
        }
    payload_sha, _ = store.put_payload(docs["payload"])
    if payload_sha != docs["payload_sha"]:
        raise PublicationBlocked(["payload_digest_changed_during_write"])
    manifest_sha, _ = store.put_manifest(docs["manifest"])
    if manifest_sha != docs["manifest_sha"]:
        raise PublicationBlocked(["manifest_digest_changed_during_write"])
    receipt = store.record_snapshot(docs["receipt"])
    store.read_verified_snapshot(receipt, entry=entry)
    pointer_result = store.advance_latest(receipt, now_utc=receipt["published_at"])
    return {
        "status": "published",
        "pointer_status": pointer_result["status"],
        "snapshot_id": receipt["snapshot_id"],
        "revision": receipt["revision"],
        "as_of": receipt["as_of"],
        "pointer": pointer_result["pointer"],
        "receipt": receipt,
        "coverage": docs["payload"]["coverage"],
    }


def record_failure(
    store: FactorSnapshotStore,
    *,
    entry: Mapping[str, Any],
    reason: str,
    details: Mapping[str, Any] | None,
    failed_at_utc: str,
) -> str:
    failed_at = parse_utc(failed_at_utc)
    reason_text = str(reason)
    short = sha256_bytes(reason_text.encode("utf-8"))[:8]
    failure_id = f"{entry['factor_id']}-{failed_at.strftime('%Y%m%dT%H%M%SZ')}-{short}"
    payload = {
        "schema_version": "factor_publication_failure_v1",
        "failure_id": failure_id,
        "factor_id": entry["factor_id"],
        "factor_version": entry["factor_version"],
        "pool": entry["pool_id"],
        "market": entry["market"],
        "reason": reason_text,
        "details": dict(details or {}),
        "failed_at_utc": iso_z(failed_at),
        "research_only": True,
        "trade_ready": False,
    }
    return store.record_failure(payload)
