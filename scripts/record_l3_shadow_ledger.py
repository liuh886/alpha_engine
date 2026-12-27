"""Append-only, hash-bound L3 Shadow Ledger for Champion-vs-Challenger candidates.

Records prospective shadow rebalance snapshots only when the source arena
receipt is explicitly READY and its recommended candidate, snapshot binding and
selection rule reconcile.  Exploratory experiments are written to a separate
namespace and are never backfilled into qualified ledgers.

Governance rules:
- Strictly research_only=True, trade_ready=False.
- Qualified entries require receipt verdict READY_FOR_L3_SHADOW_RUN, an exact
  recommended-candidate match and a bound hysteresis snapshot.
- Append-only JSONL under the caller-provided ledger directory.
- Idempotent for identical (shadow_id, as_of_date, entry_sha256); fails closed
  on conflicts.
- Group B (AI risk-veto) is recorded only for a memo with explicit provenance:
  basket date/snapshot binding, publication/fetch/decision/approval times,
  model and prompt versions, approved reviewer and per-symbol sources.  A
  missing/invalid memo closes only Group B; Group A is unaffected.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ARENA_DIR = ROOT / "artifacts/research_studies/champion_challenger_20261216"
DEFAULT_LEDGER_DIR = ROOT / "artifacts/shadow_ledgers"

REQUIRED_VETO_TOP_FIELDS = (
    "as_of_date",
    "decision_at",
    "published_at",
    "fetched_at",
    "model_id",
    "prompt_version",
    "approved_by",
    "approval_at",
)
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
SELECTION_VERSION = "hysteresis_v1"


class ShadowLedgerError(ValueError):
    """Raised when a shadow ledger record violates append-only or boundary rules."""


def _canonical_hash(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def basket_input_sha256(
    *, shadow_id: str, as_of_date: str, data_hash: str, top_symbols: list[str]
) -> str:
    """Bind a veto memo to one exact shadow input basket."""

    return _canonical_hash(
        {
            "shadow_id": shadow_id,
            "as_of_date": as_of_date,
            "data_hash": data_hash,
            "top_symbols": list(top_symbols),
        }
    )


def _parse_utc(value: object, *, field: str) -> datetime:
    text = str(value or "").strip()
    if not text:
        raise ShadowLedgerError(f"{field} is required")
    normalized = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ShadowLedgerError(f"{field} is not a valid ISO timestamp") from exc
    if parsed.tzinfo is None:
        raise ShadowLedgerError(f"{field} must include a UTC offset")
    return parsed.astimezone(timezone.utc)


def _iso_date(value: object, *, field: str) -> str:
    text = str(value or "").strip()
    try:
        return datetime.fromisoformat(text).date().isoformat()
    except ValueError as exc:
        raise ShadowLedgerError(f"{field} is not a valid ISO date") from exc


def _require_sha(value: object, *, field: str) -> str:
    text = str(value or "").strip()
    if not SHA256_PATTERN.fullmatch(text):
        raise ShadowLedgerError(f"{field} must be a 64-char sha256")
    return text


def _record_timestamp(recorded_at_utc: str | datetime | None) -> datetime:
    if recorded_at_utc is None:
        return datetime.now(timezone.utc)
    if isinstance(recorded_at_utc, datetime):
        parsed = recorded_at_utc
    else:
        parsed = _parse_utc(recorded_at_utc, field="recorded_at_utc")
    if parsed.tzinfo is None:
        raise ShadowLedgerError("recorded_at_utc must include a UTC offset")
    return parsed.astimezone(timezone.utc)


def apply_ai_risk_veto(
    top_symbols: list[str],
    backup_symbols: list[str],
    veto_symbols: set[str],
) -> tuple[list[str], list[str], list[str]]:
    """Mechanically replace VETO symbols with rank-ordered non-VETO backups."""

    removed = [s for s in top_symbols if s in veto_symbols]
    kept = [s for s in top_symbols if s not in veto_symbols]
    promoted: list[str] = []
    target_len = len(top_symbols)
    for backup in backup_symbols:
        if len(kept) >= target_len:
            break
        if backup not in veto_symbols and backup not in kept:
            kept.append(backup)
            promoted.append(backup)
    return kept, removed, promoted


def load_veto_memo(path: Path | None) -> tuple[Path | None, dict[str, Any] | None, str | None]:
    """Load an explicitly supplied memo; never select one by filename ordering."""

    if path is None:
        return None, None, "veto_memo_not_supplied"
    resolved = Path(path)
    if not resolved.is_file():
        return resolved, None, "veto_memo_path_missing"
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return resolved, None, "veto_memo_unreadable"
    if not isinstance(payload, dict):
        return resolved, None, "veto_memo_not_mapping"
    return resolved, payload, None


def validate_veto_track(
    memo: Mapping[str, Any] | None,
    *,
    memo_path: Path | None,
    shadow_id: str,
    as_of_date: str,
    data_hash: str,
    raw_top: list[str],
    recorded_at: datetime,
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate every forward-time and provenance field before allowing Group B."""

    if memo is None:
        return None, "veto_memo_not_supplied"
    if str(memo.get("schema_version", "")) != "2.0":
        return None, "veto_memo_schema_v2_required"
    missing = [field for field in REQUIRED_VETO_TOP_FIELDS if not str(memo.get(field) or "").strip()]
    if missing:
        return None, f"veto_memo_missing_fields:{','.join(missing)}"
    try:
        memo_as_of = _iso_date(memo.get("as_of_date"), field="as_of_date")
        decision_at = _parse_utc(memo.get("decision_at"), field="decision_at")
        published_at = _parse_utc(memo.get("published_at"), field="published_at")
        fetched_at = _parse_utc(memo.get("fetched_at"), field="fetched_at")
        approval_at = _parse_utc(memo.get("approval_at"), field="approval_at")
    except ShadowLedgerError as exc:
        return None, f"veto_memo_timing_invalid:{exc}"
    if memo_as_of != as_of_date:
        return None, f"veto_memo_as_of_mismatch:memo={memo_as_of},basket={as_of_date}"
    decision_date = decision_at.date().isoformat()
    if decision_date != as_of_date:
        return None, (
            f"veto_memo_decision_date_mismatch:memo={decision_date},basket={as_of_date}"
        )
    for field, timestamp in (
        ("decision_at", decision_at),
        ("published_at", published_at),
        ("fetched_at", fetched_at),
        ("approval_at", approval_at),
    ):
        if timestamp > recorded_at:
            return None, f"veto_memo_future_timestamp:{field}"

    if not decision_at <= published_at <= fetched_at or approval_at < decision_at:
        return None, "veto_memo_timestamps_out_of_order"

    tracks = memo.get("tracks")
    if not isinstance(tracks, Mapping):
        return None, "veto_memo_tracks_missing"
    track = tracks.get(shadow_id)
    if not isinstance(track, Mapping):
        return None, "veto_memo_track_missing"
    expected_basket = basket_input_sha256(
        shadow_id=shadow_id,
        as_of_date=as_of_date,
        data_hash=data_hash,
        top_symbols=raw_top,
    )
    if str(track.get("input_basket_sha256") or "") != expected_basket:
        return None, "veto_memo_input_basket_mismatch"

    sources = track.get("sources")
    if not isinstance(sources, list) or not sources:
        return None, "veto_memo_sources_missing"
    source_urls: set[str] = set()
    for index, source in enumerate(sources):
        if not isinstance(source, Mapping):
            return None, f"veto_memo_source_invalid:{index}"
        url = str(source.get("url") or "").strip()
        if not url.startswith(("https://", "http://")):
            return None, f"veto_memo_source_url_invalid:{index}"
        try:
            source_published = _parse_utc(source.get("published_at"), field="source.published_at")
            source_fetched = _parse_utc(source.get("fetched_at"), field="source.fetched_at")
            _require_sha(source.get("snapshot_sha256"), field="source.snapshot_sha256")
        except ShadowLedgerError as exc:
            return None, f"veto_memo_source_invalid:{index}:{exc}"
        if source_published > recorded_at or source_fetched > recorded_at:
            return None, f"veto_memo_source_future_timestamp:{index}"
        if not source_published <= source_fetched <= decision_at:
            return None, f"veto_memo_source_unknown_at_decision:{index}"
        source_urls.add(url)

    veto_items = track.get("veto")
    if not isinstance(veto_items, list):
        return None, "veto_memo_veto_list_missing"
    for index, item in enumerate(veto_items):
        if not isinstance(item, Mapping):
            return None, f"veto_memo_veto_item_invalid:{index}"
        if not str(item.get("symbol") or "").strip() or not str(item.get("reason") or "").strip():
            return None, f"veto_memo_veto_item_invalid:{index}"
        refs = item.get("sources")
        if not isinstance(refs, list) or not refs:
            return None, f"veto_memo_veto_sources_missing:{index}"
        for ref in refs:
            if str(ref).strip() not in source_urls:
                return None, f"veto_memo_veto_source_unknown:{index}"

    return dict(track), None


def _timely_selection(
    market: str, session: str, recorded_at: datetime,
    selection: Mapping[str, Any] | None, veto_audit: Mapping[str, Any] | None,
) -> bool:
    """Late, unbound and pre-close records cannot establish a forecast."""
    from src.research.market_session_clock import MarketSessionClockError, signal_record_window

    if not isinstance(selection, Mapping) or selection.get("verdict") != "READY_FOR_L3_SHADOW_RUN":
        return False
    try:
        close, next_open = signal_record_window(market, session)
        generated = _parse_utc(selection.get("receipt_generated_at_utc"), field="generated_at_utc")
        if not close <= generated <= recorded_at < next_open:
            return False
        if veto_audit is not None:
            decision = _parse_utc(veto_audit.get("veto_decision_at"), field="veto_decision_at")
            return generated <= decision <= recorded_at
        return True
    except (MarketSessionClockError, ShadowLedgerError):
        return False


def build_shadow_entry(
    *,
    shadow_id: str,
    market: str,
    pool_id: str,
    as_of_date: str,
    data_hash: str,
    slice_id: str,
    exposure_dial: float,
    top_symbols: list[str],
    causal_regime: dict[str, Any],
    source_artifact: str,
    veto_audit: dict[str, Any] | None = None,
    event_positions: dict[str, Any] | None = None,
    recorded_at_utc: str | datetime | None = None,
    record_kind: str | None = None,
    selection_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not (0.0 <= exposure_dial <= 1.0):
        raise ShadowLedgerError(f"exposure_dial must be in [0, 1], got {exposure_dial}")
    if not top_symbols and exposure_dial > 0.0:
        raise ShadowLedgerError("top_symbols must be non-empty when exposure_dial > 0")
    if len(top_symbols) != len(set(top_symbols)):
        raise ShadowLedgerError("top_symbols must not contain duplicates")
    recorded_at = _record_timestamp(recorded_at_utc)
    as_of = _iso_date(as_of_date, field="as_of_date")
    timely = _timely_selection(market, as_of, recorded_at, selection_metadata, veto_audit)
    if record_kind is None:
        record_kind = "qualified_prospective" if timely else "historical_demo"
    elif record_kind == "qualified_prospective" and not timely:
        raise ShadowLedgerError("prospective entry requires a timely source and recording")
    if record_kind not in {
        "qualified_prospective",
        "historical_demo",
        "exploratory",
    }:
        raise ShadowLedgerError(f"unsupported record_kind: {record_kind}")
    if top_symbols:
        per_stock = round(exposure_dial / len(top_symbols), 6)
        weights = {sym: per_stock for sym in top_symbols}
    else:
        weights = {}
    cash_weight = round(max(0.0, 1.0 - sum(weights.values())), 6)
    if cash_weight > 0.0:
        weights["CASH"] = cash_weight

    core: dict[str, Any] = {
        "schema_version": "1.1",
        "shadow_id": shadow_id,
        "market": market,
        "pool_id": pool_id,
        "as_of_date": as_of,
        "data_hash": data_hash,
        "slice_id": slice_id,
        "exposure_dial": round(float(exposure_dial), 4),
        "top_symbols": list(top_symbols),
        "target_weights": weights,
        "causal_regime": causal_regime,
        "source_artifact": source_artifact,
        "record_kind": record_kind,
        "research_only": True,
        "trade_ready": False,
    }
    if selection_metadata is not None:
        core["selection"] = selection_metadata
    if veto_audit is not None:
        core["veto_audit"] = veto_audit
    if event_positions is not None:
        core["event_positions"] = event_positions
    if record_kind == "qualified_prospective":
        # Bind the timestamp for new prospective evidence. Historical hashes remain unchanged.
        core["schema_version"] = "1.2"
        core["recorded_at_utc"] = recorded_at.isoformat()
    entry_sha = _canonical_hash(core)
    return {
        **core,
        "entry_sha256": entry_sha,
        "recorded_at_utc": recorded_at.isoformat(),
    }


def append_shadow_entry(ledger_path: Path, entry: dict[str, Any]) -> dict[str, Any]:
    if entry.get("research_only") is not True or entry.get("trade_ready") is not False:
        raise ShadowLedgerError("shadow ledger entry violates research_only/trade_ready boundary")
    prospective = entry.get("record_kind") == "qualified_prospective"
    if prospective:
        core = {k: v for k, v in entry.items() if k != "entry_sha256"}
        if _canonical_hash(core) != entry.get("entry_sha256") or not _timely_selection(
            entry.get("market"), entry.get("as_of_date"),
            _parse_utc(entry.get("recorded_at_utc"), field="recorded_at_utc"),
            entry.get("selection"), entry.get("veto_audit"),
        ):
            raise ShadowLedgerError("unverified prospective timestamp or source")
    ledger_path.parent.mkdir(parents=True, exist_ok=True)

    existing: list[dict[str, Any]] = []
    if ledger_path.is_file():
        for line in ledger_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                existing.append(json.loads(line))

    for row in existing:
        if row.get("record_type") == "errata":
            continue
        if row.get("as_of_date") == entry["as_of_date"]:
            if prospective:
                # Preserve the original timestamp when retrying the same timely recording.
                retry = {**core, "recorded_at_utc": row.get("recorded_at_utc")}
                previous = {k: v for k, v in row.items() if k != "entry_sha256"}
                if retry == previous and row.get("entry_sha256") == _canonical_hash(previous):
                    return {"status": "already_recorded", "ledger_path": str(ledger_path), "entry": row}
            elif row.get("entry_sha256") == entry["entry_sha256"]:
                return {"status": "already_recorded", "ledger_path": str(ledger_path), "entry": row}
            raise ShadowLedgerError(
                f"conflicting shadow entry for {entry['shadow_id']} on {entry['as_of_date']}: "
                f"existing={row.get('entry_sha256')[:12]} vs new={entry['entry_sha256'][:12]}"
            )

    with ledger_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True, allow_nan=False) + "\n")
    return {"status": "appended", "ledger_path": str(ledger_path), "entry": entry}


def _normalize_slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return slug


def shadow_id_for_candidate(market: str, candidate_name: str) -> str:
    slug = _normalize_slug(candidate_name)
    if market == "cn":
        if slug.startswith("cn_"):
            slug = slug[3:]
        if slug.endswith("_20bps"):
            slug = slug[: -len("_20bps")]
        return f"cn130_{slug}"
    if market == "us":
        return f"us87_{slug}"
    return f"{market}_{slug}"


def _qualified_candidate_from_receipt(
    receipt: Mapping[str, Any], *, source_path: Path
) -> tuple[dict[str, Any] | None, str | None]:
    """Return one fully reconciled candidate bundle or a rejection reason."""

    verdict = receipt.get("verdict")
    if not isinstance(verdict, str) or not verdict.strip():
        return None, "missing_top_level_verdict"
    if verdict != "READY_FOR_L3_SHADOW_RUN":
        return None, f"verdict_not_ready:{verdict}"
    if receipt.get("research_only") is not True or receipt.get("trade_ready") is not False:
        return None, "receipt_truth_boundary_invalid"
    recommended = receipt.get("recommended_candidate")
    if not isinstance(recommended, Mapping):
        return None, "recommended_candidate_missing"
    name = str(recommended.get("name") or "").strip()
    if not name:
        return None, "recommended_candidate_name_missing"
    variants = receipt.get("variants")
    if not isinstance(variants, Mapping) or name not in variants:
        return None, "recommended_candidate_not_in_variants"
    variant = variants[name]
    if not isinstance(variant, Mapping):
        return None, "recommended_variant_invalid"
    for key, value in variant.items():
        if key in recommended:
            recommended_value = recommended[key]
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if not isinstance(recommended_value, (int, float)) or isinstance(recommended_value, bool):
                    return None, f"recommended_metric_type_mismatch:{key}"
                if not math.isclose(float(value), float(recommended_value), rel_tol=0.0, abs_tol=1e-12):
                    return None, f"recommended_metric_mismatch:{key}"
            elif recommended_value != value:
                return None, f"recommended_metric_mismatch:{key}"

    snapshots = receipt.get("latest_snapshots")
    if not isinstance(snapshots, Mapping):
        return None, "latest_snapshots_missing"
    snapshot = snapshots.get(name)
    if not isinstance(snapshot, Mapping):
        return None, "recommended_snapshot_missing"
    if snapshot.get("candidate_name") != name:
        return None, "snapshot_candidate_mismatch"
    if snapshot.get("selection_version") != SELECTION_VERSION:
        return None, f"selection_version_mismatch:{snapshot.get('selection_version')}"
    cutoff = str(receipt.get("cutoff") or "")
    if snapshot.get("cutoff") != cutoff or snapshot.get("as_of") != cutoff:
        return None, "snapshot_cutoff_mismatch"
    if snapshot.get("data_hash") != receipt.get("data_hash"):
        return None, "snapshot_data_hash_mismatch"
    if snapshot.get("slice_id") != receipt.get("slice_id"):
        return None, "snapshot_slice_id_mismatch"
    if snapshot.get("pool_id") != receipt.get("pool_id") or snapshot.get("market") != receipt.get("market"):
        return None, "snapshot_market_or_pool_mismatch"
    holdings = snapshot.get("holdings")
    top_k = snapshot.get("top_k")
    if not isinstance(holdings, list) or not holdings or len(holdings) != len(set(holdings)) or len(holdings) != top_k:
        return None, "snapshot_holdings_invalid"
    backups = snapshot.get("backup_queue")
    if not isinstance(backups, list) or any(symbol in holdings for symbol in backups):
        return None, "snapshot_backups_invalid"
    if not isinstance(snapshot.get("initialization"), bool):
        return None, "snapshot_initialization_flag_missing"
    if not isinstance(snapshot.get("hold_rank"), int) or snapshot["hold_rank"] < 0:
        return None, "snapshot_hold_rank_invalid"

    return {
        "source_path": source_path,
        "receipt": receipt,
        "candidate_name": name,
        "variant_name": name,
        "metrics": recommended,
        "snapshot": dict(snapshot),
        "verdict": verdict,
        "market": str(receipt.get("market") or ""),
        "pool_id": str(receipt.get("pool_id") or ""),
        "cutoff": cutoff,
        "data_hash": str(receipt.get("data_hash") or ""),
        "slice_id": str(receipt.get("slice_id") or ""),
    }, None


def _relative_source(path: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return str(resolved)


def record_from_arena_receipts(
    arena_dir: Path = DEFAULT_ARENA_DIR,
    ledger_dir: Path = DEFAULT_LEDGER_DIR,
    briefs_dir: Path | None = None,
    *,
    veto_memo_path: Path | None = None,
    recorded_at_utc: str | datetime | None = None,
) -> list[dict[str, Any]]:
    """Record only qualified, receipt-bound shadow ledgers.

    ``briefs_dir`` is accepted for backwards call compatibility and ignored:
    memos are never selected by filename or mtime.
    """

    del briefs_dir
    recorded_at = _record_timestamp(recorded_at_utc)
    results: list[dict[str, Any]] = []
    veto_path, memo, memo_error = load_veto_memo(veto_memo_path)
    memo_sha = (
        hashlib.sha256(veto_path.read_bytes()).hexdigest()
        if veto_path is not None and veto_path.is_file()
        else None
    )

    receipt_paths = sorted(arena_dir.glob("*_l2_challenger.json")) if arena_dir.is_dir() else []
    for receipt_path in receipt_paths:
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            results.append(
                {"status": "rejected", "source": str(receipt_path), "reason": f"receipt_unreadable:{exc}"}
            )
            continue
        if not isinstance(receipt, Mapping):
            results.append(
                {"status": "rejected", "source": str(receipt_path), "reason": "receipt_not_mapping"}
            )
            continue
        bundle, reason = _qualified_candidate_from_receipt(receipt, source_path=receipt_path)
        if bundle is None:
            results.append(
                {"status": "rejected", "source": str(receipt_path), "reason": reason or "unqualified"}
            )
            continue

        market = bundle["market"]
        shadow_id = shadow_id_for_candidate(market, bundle["candidate_name"])
        snapshot = bundle["snapshot"]
        raw_top = [str(symbol) for symbol in snapshot["holdings"]]
        backup_queue = [str(symbol) for symbol in snapshot["backup_queue"]]
        selection_metadata = {
            "candidate_name": bundle["candidate_name"],
            "selection_version": snapshot["selection_version"],
            "hold_rank": int(snapshot["hold_rank"]),
            "top_k": int(snapshot["top_k"]),
            "initialization": bool(snapshot["initialization"]),
            "prior_holdings": list(snapshot.get("prior_holdings") or []),
            "prior_rebalance_date": snapshot.get("prior_rebalance_date"),
            "kept_holdings": list(snapshot.get("kept_holdings") or []),
            "new_entries": list(snapshot.get("new_entries") or []),
            "verdict": bundle["verdict"],
            "recommended_candidate_name": bundle["candidate_name"],
            "input_snapshot_data_hash": bundle["data_hash"],
            "input_snapshot_slice_id": bundle["slice_id"],
            "input_snapshot_cutoff": bundle["cutoff"],
            "receipt_generated_at_utc": receipt.get("generated_at_utc"),
        }
        entry_a = build_shadow_entry(
            shadow_id=shadow_id,
            market=market,
            pool_id=bundle["pool_id"],
            as_of_date=bundle["cutoff"],
            data_hash=bundle["data_hash"],
            slice_id=bundle["slice_id"],
            exposure_dial=float(snapshot.get("exposure_dial", 1.0)),
            top_symbols=raw_top,
            causal_regime=dict(receipt.get("latest_regime") or {}),
            source_artifact=_relative_source(receipt_path),
            recorded_at_utc=recorded_at,
            selection_metadata=selection_metadata,
        )
        results.append(append_shadow_entry(ledger_dir / f"{shadow_id}.jsonl", entry_a))

        if veto_path is None:
            results.append(
                {
                    "status": "veto_closed",
                    "shadow_id": f"{shadow_id}_ab_veto",
                    "reason": memo_error or "veto_memo_not_supplied",
                }
            )
            continue
        track, track_error = validate_veto_track(
            memo,
            memo_path=veto_path,
            shadow_id=shadow_id,
            as_of_date=bundle["cutoff"],
            data_hash=bundle["data_hash"],
            raw_top=raw_top,
            recorded_at=recorded_at,
        )
        if track is None:
            results.append(
                {
                    "status": "veto_closed",
                    "shadow_id": f"{shadow_id}_ab_veto",
                    "reason": track_error,
                }
            )
            continue
        veto_syms = {
            str(item["symbol"])
            for item in (track.get("veto") or [])
            if isinstance(item, Mapping) and item.get("symbol")
        }
        final_basket, removed, promoted = apply_ai_risk_veto(raw_top, backup_queue, veto_syms)
        entry_b = build_shadow_entry(
            shadow_id=f"{shadow_id}_ab_veto",
            market=market,
            pool_id=bundle["pool_id"],
            as_of_date=bundle["cutoff"],
            data_hash=bundle["data_hash"],
            slice_id=bundle["slice_id"],
            exposure_dial=float(snapshot.get("exposure_dial", 1.0)),
            top_symbols=final_basket,
            causal_regime=dict(receipt.get("latest_regime") or {}),
            source_artifact=_relative_source(receipt_path),
            recorded_at_utc=recorded_at,
            selection_metadata=selection_metadata,
            veto_audit={
                "ab_group": "B_ai_veto",
                "baseline_shadow_id": shadow_id,
                "veto_memo_path": _relative_source(veto_path),
                "veto_memo_sha256": memo_sha,
                "veto_memo_as_of": track.get("as_of_date"),
                "veto_decision_at": memo.get("decision_at") if memo else None,
                "veto_model_id": memo.get("model_id") if memo else None,
                "veto_prompt_version": memo.get("prompt_version") if memo else None,
                "veto_approved_by": memo.get("approved_by") if memo else None,
                "input_basket_sha256": basket_input_sha256(
                    shadow_id=shadow_id,
                    as_of_date=bundle["cutoff"],
                    data_hash=bundle["data_hash"],
                    top_symbols=raw_top,
                ),
                "removed_vetoes": removed,
                "promoted_backups": promoted,
            },
        )
        results.append(append_shadow_entry(ledger_dir / f"{shadow_id}_ab_veto.jsonl", entry_b))
    return results


def record_exploratory_receipt(
    receipt_path: Path,
    ledger_dir: Path = DEFAULT_LEDGER_DIR,
    *,
    candidate_name: str | None = None,
    recorded_at_utc: str | datetime | None = None,
) -> dict[str, Any]:
    """Write a clearly labelled exploratory record outside qualified ledgers."""

    receipt = json.loads(Path(receipt_path).read_text(encoding="utf-8"))
    if not isinstance(receipt, Mapping):
        raise ShadowLedgerError("exploratory receipt must be a JSON object")
    name = candidate_name or str((receipt.get("recommended_candidate") or {}).get("name") or "")
    if not name:
        raise ShadowLedgerError("exploratory candidate_name is required")
    variants = receipt.get("variants")
    if not isinstance(variants, Mapping) or name not in variants:
        raise ShadowLedgerError("exploratory candidate is not present in receipt variants")
    snapshot = (receipt.get("latest_snapshots") or {}).get(name)
    if not isinstance(snapshot, Mapping):
        raw_top = receipt.get("latest_top_10")
        if not isinstance(raw_top, list) or not raw_top:
            raise ShadowLedgerError("exploratory receipt has no snapshot or latest_top_10")
        snapshot = {
            "holdings": raw_top,
            "backup_queue": list(receipt.get("latest_backup_queue") or []),
            "top_k": len(raw_top),
            "hold_rank": None,
            "initialization": None,
            "selection_version": "legacy_raw_top10_unverified",
            "exposure_dial": 1.0,
        }
    market = str(receipt.get("market") or "cn")
    shadow_id = shadow_id_for_candidate(market, name)
    entry = build_shadow_entry(
        shadow_id=f"{shadow_id}_exploratory",
        market=market,
        pool_id=str(receipt.get("pool_id") or ""),
        as_of_date=str(receipt.get("cutoff") or ""),
        data_hash=str(receipt.get("data_hash") or ""),
        slice_id=str(receipt.get("slice_id") or ""),
        exposure_dial=float(snapshot.get("exposure_dial", 1.0)),
        top_symbols=[str(symbol) for symbol in snapshot.get("holdings") or []],
        causal_regime=dict(receipt.get("latest_regime") or {}),
        source_artifact=_relative_source(Path(receipt_path)),
        recorded_at_utc=recorded_at_utc,
        record_kind="exploratory",
        selection_metadata={
            "candidate_name": name,
            "selection_version": snapshot.get("selection_version"),
            "receipt_verdict": receipt.get("verdict", "unassessed"),
            "qualification": "not_eligible_exploratory_only",
            "note": "Explicit exploratory record; never backfilled into qualified ledgers.",
        },
    )
    return append_shadow_entry(Path(ledger_dir) / "exploratory" / f"{shadow_id}_exploratory.jsonl", entry)


def _compute_asymmetric_snapshot(
    *,
    shadow_id: str,
    market: str,
    pool_id: str,
    pool_yaml: Path,
    cutoff: str,
    signal_name: str,
    stop_atr: float = 2.5,
    max_hold: int = 40,
    max_slots: int = 10,
) -> dict[str, Any]:
    import math
    import numpy as np
    import pandas as pd
    from scripts.run_asymmetric_convexity_scan import _compute_signals
    from scripts.run_dual_track_alpha_screen import _load_pool_symbols
    from src.data.research_slice import DataSliceRequest, get_research_data_slice

    syms = _load_pool_symbols(pool_yaml)
    res = get_research_data_slice(
        DataSliceRequest(
            market=market,
            pool_id=pool_id,
            symbols=syms,
            start_date="2025-01-01",
            end_date=cutoff,
            as_of_cutoff=cutoff,
        ),
        root=ROOT,
    )
    if not res.is_ready or res.data is None:
        raise ShadowLedgerError(f"{shadow_id} slice blocked: {res.receipt.get('blocked_reasons')}")

    df = res.data.copy()
    df["time"] = pd.to_datetime(df["time"])
    df = df.sort_values(["time", "symbol"])
    o = df.pivot(index="time", columns="symbol", values="open").astype(float)
    h = df.pivot(index="time", columns="symbol", values="high").astype(float)
    low_price = df.pivot(index="time", columns="symbol", values="low").astype(float)
    c = df.pivot(index="time", columns="symbol", values="close").astype(float)
    prev_c = c.shift(1)
    tr = np.maximum(h - low_price, np.maximum((h - prev_c).abs(), (low_price - prev_c).abs()))
    atr14 = tr.rolling(14, min_periods=10).mean()
    signals, _, _ = _compute_signals(df)
    sig_mat = signals[signal_name].fillna(False)

    dates = c.index
    n_days = len(dates)
    last_idx = n_days - 1
    start_scan = max(120, n_days - max_hold - 5)

    active_positions: list[dict[str, Any]] = []
    fresh_triggers: list[dict[str, Any]] = []

    for sym in c.columns:
        s_col = sig_mat[sym].values
        o_col = o[sym].values
        low_col = low_price[sym].values
        c_col = c[sym].values
        atr_col = atr14[sym].values

        # Track non-overlapping positions from start_scan forward
        i = start_scan
        open_pos = None
        while i < last_idx:
            if s_col[i]:
                entry_idx = i + 1
                epx = o_col[entry_idx]
                aval = atr_col[i]
                if not (math.isfinite(epx) and epx > 0 and math.isfinite(aval) and aval > 0):
                    i += 1
                    continue
                hard_stop = epx - stop_atr * aval
                stopped = False
                exit_idx = min(entry_idx + max_hold, last_idx)
                for d_idx in range(entry_idx + 1, exit_idx + 1):
                    if math.isfinite(o_col[d_idx]) and o_col[d_idx] <= hard_stop:
                        stopped = True
                        exit_idx = d_idx
                        break
                    if math.isfinite(low_col[d_idx]) and low_col[d_idx] <= hard_stop:
                        stopped = True
                        exit_idx = d_idx
                        break
                if not stopped and (last_idx - entry_idx) < max_hold:
                    cur_close = c_col[last_idx]
                    open_pos = {
                        "symbol": str(sym),
                        "entry_date": str(dates[entry_idx].date()),
                        "entry_price": round(float(epx), 4),
                        "hard_stop_2_5atr": round(float(hard_stop), 4),
                        "latest_close": round(float(cur_close), 4) if math.isfinite(cur_close) else None,
                        "unrealized_pct": round(float(cur_close / epx - 1.0), 4) if math.isfinite(cur_close) else None,
                        "days_held": int(last_idx - entry_idx),
                        "days_remaining": int(max_hold - (last_idx - entry_idx)),
                    }
                    break
                i = exit_idx + 1
            else:
                i += 1

        if open_pos is not None:
            active_positions.append(open_pos)
        elif s_col[last_idx]:
            cur_c = c_col[last_idx]
            aval = atr_col[last_idx]
            if math.isfinite(cur_c) and math.isfinite(aval) and aval > 0:
                fresh_triggers.append(
                    {
                        "symbol": str(sym),
                        "signal_date": str(dates[last_idx].date()),
                        "signal_close": round(float(cur_c), 4),
                        "est_hard_stop_2_5atr": round(float(cur_c - stop_atr * aval), 4),
                    }
                )

    # Sort active positions by entry_date ascending (FIFO slot cap = max_slots)
    active_positions.sort(key=lambda x: (x["entry_date"], x["symbol"]))
    capped = active_positions[:max_slots]
    exposure = round(min(1.0, len(capped) * (1.0 / float(max_slots))), 4)

    return build_shadow_entry(
        shadow_id=shadow_id,
        market=market,
        pool_id=pool_id,
        as_of_date=str(dates[last_idx].date()),
        data_hash=res.receipt["data_hash"],
        slice_id=res.receipt["slice_id"],
        exposure_dial=exposure,
        top_symbols=[p["symbol"] for p in capped],
        causal_regime={
            "style": "asymmetric_event",
            "signal_name": signal_name,
            "stop_atr": stop_atr,
            "max_hold": max_hold,
            "active_slots": len(capped),
            "max_slots": max_slots,
            "fresh_triggers_count": len(fresh_triggers),
        },
        record_kind="exploratory",
        source_artifact="artifacts/research_studies/asymmetric_convexity_20261216/asymmetric_exit_grid.json",
        event_positions={
            "active_positions": capped,
            "fresh_triggers_today": fresh_triggers,
        },
    )


def record_asymmetric_event_ledgers(
    ledger_dir: Path = DEFAULT_LEDGER_DIR,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    specs = [
        (
            "us87_vcp_asymmetric_v1",
            "us",
            "us_selected_equities_v2",
            ROOT / "configs/research_universes/us_selected_equities_v2.yaml",
            "2026-11-19",
            "S1_VCP_Squeeze_Breakout",
        ),
        (
            "cn130_ignition_asymmetric_v1",
            "cn",
            "cn_selected_equities_v3",
            ROOT / "configs/research_universes/cn_selected_equities_v3.yaml",
            "2026-11-27",
            "S3_AntiCrowd_Ignition",
        ),
    ]
    for sid, mkt, pid, pyaml, cutoff, sig in specs:
        entry = _compute_asymmetric_snapshot(
            shadow_id=sid,
            market=mkt,
            pool_id=pid,
            pool_yaml=pyaml,
            cutoff=cutoff,
            signal_name=sig,
        )
        results.append(append_shadow_entry(ledger_dir / f"{sid}.jsonl", entry))
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arena-dir", type=Path, default=DEFAULT_ARENA_DIR)
    parser.add_argument("--ledger-dir", type=Path, default=DEFAULT_LEDGER_DIR)
    parser.add_argument("--veto-memo", type=Path, default=None)
    parser.add_argument("--exploratory-receipt", type=Path, default=None)
    parser.add_argument("--exploratory-candidate", default=None)
    args = parser.parse_args()
    if args.exploratory_receipt is not None:
        res = [
            record_exploratory_receipt(
                args.exploratory_receipt,
                args.ledger_dir,
                candidate_name=args.exploratory_candidate,
            )
        ]
    else:
        res = record_from_arena_receipts(
            arena_dir=args.arena_dir,
            ledger_dir=args.ledger_dir,
            veto_memo_path=args.veto_memo,
        ) + record_asymmetric_event_ledgers(ledger_dir=args.ledger_dir)
    for r in res:
        entry = r.get("entry") or {}
        if entry:
            print(
                f"[{r['status']}] {entry['shadow_id']} @ {entry['as_of_date']} | "
                f"kind={entry.get('record_kind', 'unspecified')} | exp={entry['exposure_dial']:.2f} "
                f"| sha={entry['entry_sha256'][:12]} | top10={entry['top_symbols']}"
            )
        else:
            print(f"[{r['status']}] {r.get('shadow_id', r.get('source', 'unknown'))} | {r.get('reason', '')}")


if __name__ == "__main__":
    main()
