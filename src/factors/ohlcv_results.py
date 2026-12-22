"""Descriptive OHLCV factor result computation for the private Factor API v1.

This module belongs to the batch/research boundary, not the online API
runtime.  It resolves canonical definitions from the existing factor library,
computes a cross-sectional descriptive value on the governed selected-pool
slice, classifies every pool member, assigns deterministic descending average
ranks (ties share their average rank; rows are sorted by symbol), and reports
coverage.  It never converts a descriptive result into alpha evidence or
publication approval.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

from src.data.research_slice import DataSliceRequest, get_research_data_slice
from src.factors.definition import FactorDefinition
from src.factors.library import load_factor_library
from src.research.market_session_clock import exchange_sessions

ROOT = Path(__file__).resolve().parents[2]
OHLCV_LIBRARY = "configs/factor_libraries/ohlcv.yaml"
MODEL_DATA_CONTRACT = "configs/data_contracts/model_data_bundle_v1.yaml"
MODEL_DATA_BUNDLE = "data/research/model_data_bundle_v1/model-data-bundle.json"
POOL_REGISTRY = "configs/pools/selected_pool_registry_v1.yaml"
OHLCV_PROFILE_ID = "us_selected_ohlcv_factors_v1"

# Implementation dispatch for the approved descriptive OHLCV factor samples.
# The canonical definition (library + implementation_hash) remains owned by
# src/factors/library.py; this table only maps an existing formula to code.
IMPLEMENTATIONS: dict[str, dict[str, Any]] = {
    "ohlcv.momentum.ret_5d": {
        "kind": "momentum_return",
        "field": "close",
        "lag": 5,
        "required_positions": 6,
        "minimum_lookback": 5,
        "expression": "$close/Ref($close,5)-1",
        "unit": "decimal_return",
    },
    "ohlcv.momentum.ret_3d": {
        "kind": "momentum_return",
        "field": "close",
        "lag": 3,
        "required_positions": 4,
        "minimum_lookback": 3,
        "expression": "$close/Ref($close,3)-1",
        "unit": "decimal_return",
    },
    "ohlcv.volatility.std_ret_20d": {
        "kind": "return_std",
        "field": "close",
        "window": 20,
        "lag": 20,
        "required_positions": 21,
        "minimum_lookback": 21,
        "expression": "Std($close/Ref($close,1)-1,20)",
        "unit": "decimal_return_std",
    },
    "ohlcv.liquidity.volume_vs_ma_20d": {
        "kind": "volume_ratio",
        "field": "volume",
        "window": 20,
        "required_positions": 20,
        "minimum_lookback": 20,
        "expression": "$volume/Mean($volume,20)-1",
        "unit": "decimal_ratio_delta",
    },
}
SUPPORTED_FACTOR_IDS = tuple(IMPLEMENTATIONS)

VALID_ROW = "valid"
NOT_LISTED = "not_listed"
SUSPENDED = "suspended"
INSUFFICIENT_HISTORY = "insufficient_history"
MISSING_DATA = "missing_data"
NOT_APPLICABLE = "not_applicable"
EXCLUDED_FROM_ELIGIBLE = {NOT_LISTED, SUSPENDED, NOT_APPLICABLE}
ROW_REASON_VALUES = {
    None,
    NOT_LISTED,
    SUSPENDED,
    INSUFFICIENT_HISTORY,
    MISSING_DATA,
    NOT_APPLICABLE,
}


class FactorComputationBlocked(ValueError):
    """Raised when a factor result cannot be computed from qualified inputs."""

    def __init__(self, reasons: Sequence[str], *, receipt: Mapping[str, Any] | None = None):
        self.reasons = [str(reason) for reason in reasons]
        self.receipt = dict(receipt) if receipt is not None else None
        super().__init__("; ".join(self.reasons))


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_yaml(path: Path) -> dict[str, Any]:
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise FactorComputationBlocked([f"invalid_yaml_mapping:{path}"])
    return payload


def factor_window_spec(factor_id: str, definition: FactorDefinition) -> dict[str, Any]:
    """Validate that the canonical definition matches the implemented formula."""

    spec = IMPLEMENTATIONS.get(factor_id)
    if spec is None:
        raise FactorComputationBlocked([f"unsupported_factor_implementation:{factor_id}"])
    expected_expression = str(spec["expression"])
    if str(definition.expression).replace(" ", "") != expected_expression.replace(" ", ""):
        raise FactorComputationBlocked(
            [f"definition_expression_mismatch:{factor_id}:expected={expected_expression}"]
        )
    if tuple(definition.required_fields) != (str(spec["field"]),):
        raise FactorComputationBlocked([f"definition_required_fields_mismatch:{factor_id}"])
    if int(definition.minimum_lookback) != int(spec["minimum_lookback"]):
        raise FactorComputationBlocked([f"definition_lookback_mismatch:{factor_id}"])
    if definition.adjustment_requirement != "adjusted":
        raise FactorComputationBlocked([f"definition_adjustment_requirement_mismatch:{factor_id}"])
    if "us" not in definition.markets:
        raise FactorComputationBlocked([f"definition_market_mismatch:{factor_id}"])
    result: dict[str, Any] = {
        "kind": str(spec["kind"]),
        "field": str(spec["field"]),
        "required_positions": int(spec["required_positions"]),
        "expression": expected_expression,
        "unit": str(spec["unit"]),
    }
    if "lag" in spec:
        result["lag"] = int(spec["lag"])
    if "window" in spec:
        result["window"] = int(spec["window"])
    if spec["kind"] in {"momentum_return", "return_std"}:
        result["required_price_positions"] = int(spec["required_positions"])
    if spec["kind"] == "volume_ratio":
        result["required_volume_positions"] = int(spec["required_positions"])
    return result


momentum_window_spec = factor_window_spec


def resolve_factor_definition(
    *,
    root: Path,
    factor_id: str,
    factor_version: str,
    library_path: str = OHLCV_LIBRARY,
) -> tuple[FactorDefinition, dict[str, Any]]:
    library_file = (root / library_path).resolve()
    if not library_file.is_file():
        raise FactorComputationBlocked([f"factor_library_missing:{library_path}"])
    try:
        library = load_factor_library(library_file)
        definition = library.factor(factor_id)
    except ValueError as exc:
        raise FactorComputationBlocked([f"factor_definition_unavailable:{exc}"]) from exc
    if definition.factor_version != str(factor_version):
        raise FactorComputationBlocked(
            [f"factor_version_mismatch:{definition.factor_version}!={factor_version}"]
        )
    spec = momentum_window_spec(factor_id, definition)
    return definition, {
        "factor_id": definition.factor_id,
        "factor_version": definition.factor_version,
        "implementation_hash": definition.implementation_hash,
        "status": definition.status,
        "library_source": library_path,
        "library_sha256": sha256_file(library_file),
        **spec,
    }


def _finite_positive(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0.0:
        return None
    return number


def _normalize_hint(raw: object) -> tuple[str | None, str | None]:
    if raw is None:
        return None, None
    if isinstance(raw, str):
        return raw, None
    if isinstance(raw, Mapping):
        status = raw.get("status")
        detail = raw.get("detail")
        return (str(status) if status else None), (str(detail) if detail else None)
    return None, None


def _series_value(
    kind: str,
    present: Mapping[str, float],
    session_list: Sequence[str],
) -> float:
    ordered = [present[session] for session in session_list]
    if kind == "momentum_return":
        if len(ordered) < 2 or ordered[0] <= 0:
            raise ValueError("momentum requires positive start and end values")
        return ordered[-1] / ordered[0] - 1.0
    if kind == "return_std":
        returns = [ordered[index] / ordered[index - 1] - 1.0 for index in range(1, len(ordered))]
        if len(returns) < 2:
            raise ValueError("sample standard deviation requires at least two returns")
        mean = sum(returns) / len(returns)
        variance = sum((value - mean) ** 2 for value in returns) / (len(returns) - 1)
        return math.sqrt(variance)
    if kind == "volume_ratio":
        mean = sum(ordered) / len(ordered)
        if mean <= 0:
            raise ValueError("volume mean must be positive")
        return ordered[-1] / mean - 1.0
    raise ValueError(f"unsupported factor kind: {kind}")


def compute_cross_sectional_factor(
    *,
    definition: FactorDefinition,
    pool_symbols: Sequence[str],
    sessions: Sequence[str],
    series: Mapping[str, Mapping[str, float | None]],
    hints: Mapping[str, object] | None = None,
) -> dict[str, Any]:
    """Compute rows, deterministic ranks and coverage for one cross-section."""

    spec = factor_window_spec(definition.factor_id, definition)
    kind = str(spec["kind"])
    required = int(spec["required_positions"])
    session_list = [str(session)[:10] for session in sessions]
    if len(session_list) != required:
        raise FactorComputationBlocked(
            [f"session_count_invalid:got={len(session_list)},required={required}"]
        )
    if session_list != sorted(set(session_list)):
        raise FactorComputationBlocked(["sessions_not_unique_or_sorted"])
    symbols = [str(symbol).strip() for symbol in pool_symbols]
    if not symbols or len(symbols) != len(set(symbols)) or any(not symbol for symbol in symbols):
        raise FactorComputationBlocked(["pool_symbols_invalid"])
    hints = dict(hints or {})

    rows_by_symbol: dict[str, dict[str, Any]] = {}
    valid_values: dict[str, float] = {}
    excluded_counts: dict[str, int] = {}

    for symbol in symbols:
        hint_status, _ = _normalize_hint(hints.get(symbol))
        if hint_status in EXCLUDED_FROM_ELIGIBLE:
            reason = hint_status
            rows_by_symbol[symbol] = {
                "symbol": symbol, "value": None, "rank_desc": None, "reason": reason,
            }
            excluded_counts[reason] = excluded_counts.get(reason, 0) + 1
            continue
        if hint_status == MISSING_DATA:
            rows_by_symbol[symbol] = {
                "symbol": symbol, "value": None, "rank_desc": None, "reason": MISSING_DATA,
            }
            excluded_counts[MISSING_DATA] = excluded_counts.get(MISSING_DATA, 0) + 1
            continue

        symbol_series = series.get(symbol) or {}
        all_dates = sorted(
            str(day)[:10] for day, value in symbol_series.items() if _finite_positive(value) is not None
        )
        present: dict[str, float] = {}
        for session in session_list:
            if session in symbol_series:
                value = _finite_positive(symbol_series.get(session))
                if value is not None:
                    present[session] = value

        if not present:
            reason = MISSING_DATA
        elif len(present) < required:
            first_missing_index = next(
                index for index, session in enumerate(session_list) if session not in present
            )
            # Missing leading session before any observed history is insufficient
            # history; a gap after a valid first session is missing data.
            if first_missing_index == 0 and (not all_dates or all_dates[0] >= session_list[0]):
                reason = INSUFFICIENT_HISTORY
            else:
                reason = MISSING_DATA
        else:
            try:
                value = _series_value(kind, present, session_list)
            except ValueError:
                value = float("nan")
            if not math.isfinite(value):
                reason = MISSING_DATA
            else:
                rounded = round(value, 12)
                valid_values[symbol] = rounded
                rows_by_symbol[symbol] = {
                    "symbol": symbol, "value": rounded, "rank_desc": None, "reason": None,
                }
                continue
        rows_by_symbol[symbol] = {
            "symbol": symbol, "value": None, "rank_desc": None, "reason": reason,
        }
        excluded_counts[reason] = excluded_counts.get(reason, 0) + 1

    # Deterministic average ranks for ties, symbol ascending tie-break.
    ordered = sorted(valid_values.items(), key=lambda item: (-item[1], item[0]))
    rank_by_symbol: dict[str, float] = {}
    index = 0
    while index < len(ordered):
        end = index
        while end + 1 < len(ordered) and ordered[end + 1][1] == ordered[index][1]:
            end += 1
        average_rank = ((index + 1) + (end + 1)) / 2.0
        for position in range(index, end + 1):
            rank_by_symbol[ordered[position][0]] = average_rank
        index = end + 1
    for symbol, rank in rank_by_symbol.items():
        rows_by_symbol[symbol]["rank_desc"] = int(rank) if rank.is_integer() else rank

    rows = [rows_by_symbol[symbol] for symbol in sorted(rows_by_symbol)]
    total = len(symbols)
    eligible = sum(1 for row in rows if row["reason"] not in EXCLUDED_FROM_ELIGIBLE)
    valid = len(valid_values)
    if eligible <= 0:
        raise FactorComputationBlocked(["no_eligible_symbols"])
    if any(row["reason"] not in ROW_REASON_VALUES for row in rows):
        raise FactorComputationBlocked(["unexplained_missing_row_reason"])
    if any(row["reason"] is None and row["value"] is None for row in rows):
        raise FactorComputationBlocked(["unexplained_missing_value"])
    coverage = {
        "total": total,
        "eligible": eligible,
        "valid": valid,
        "excluded": dict(sorted(excluded_counts.items())),
    }
    result = {
        "factor_id": definition.factor_id,
        "factor_version": definition.factor_version,
        "as_of": session_list[-1],
        "sessions": session_list,
        "kind": kind,
        "field": str(spec["field"]),
        "expression": str(spec["expression"]),
        "required_positions": required,
        "rows": rows,
        "coverage": coverage,
        "coverage_ratio": round(valid / eligible, 6),
        "unit": str(spec["unit"]),
        "rank_method": "descending_average_rank_ties_symbol_sorted",
        "unexplained_missing": 0,
    }
    for key in ("lag", "window", "required_price_positions", "required_volume_positions"):
        if key in spec:
            result[key] = int(spec[key])
    return result


def compute_cross_sectional_momentum(
    *,
    definition: FactorDefinition,
    pool_symbols: Sequence[str],
    sessions: Sequence[str],
    bars: Mapping[str, Mapping[str, float | None]],
    hints: Mapping[str, object] | None = None,
) -> dict[str, Any]:
    return compute_cross_sectional_factor(
        definition=definition,
        pool_symbols=pool_symbols,
        sessions=sessions,
        series=bars,
        hints=hints,
    )


def compute_cross_sectional_return_volatility(
    *,
    definition: FactorDefinition,
    pool_symbols: Sequence[str],
    sessions: Sequence[str],
    closes: Mapping[str, Mapping[str, float | None]],
    hints: Mapping[str, object] | None = None,
) -> dict[str, Any]:
    return compute_cross_sectional_factor(
        definition=definition,
        pool_symbols=pool_symbols,
        sessions=sessions,
        series=closes,
        hints=hints,
    )


def compute_cross_sectional_volume_ratio(
    *,
    definition: FactorDefinition,
    pool_symbols: Sequence[str],
    sessions: Sequence[str],
    volumes: Mapping[str, Mapping[str, float | None]],
    hints: Mapping[str, object] | None = None,
) -> dict[str, Any]:
    return compute_cross_sectional_factor(
        definition=definition,
        pool_symbols=pool_symbols,
        sessions=sessions,
        series=volumes,
        hints=hints,
    )


def resolve_pool(
    *, root: Path, market: str, pool_id: str
) -> tuple[Path, list[str], str]:
    registry_path = root / POOL_REGISTRY
    if not registry_path.is_file():
        raise FactorComputationBlocked(["pool_registry_missing"])
    registry = _load_yaml(registry_path)
    market_cfg = (registry.get("markets") or {}).get(market)
    if not isinstance(market_cfg, dict):
        raise FactorComputationBlocked([f"market_not_in_pool_registry:{market}"])
    active_pool = str(market_cfg.get("active_pool_id") or "")
    if active_pool != pool_id:
        raise FactorComputationBlocked(
            [f"pool_not_active_for_market:{pool_id}!={active_pool}"]
        )
    pool_rel = str(market_cfg.get("pool_spec") or "")
    pool_path = (root / pool_rel).resolve()
    if not pool_path.is_file():
        raise FactorComputationBlocked([f"pool_spec_missing:{pool_rel}"])
    payload = _load_yaml(pool_path)
    if str(payload.get("pool_id") or "") != pool_id:
        raise FactorComputationBlocked(["pool_spec_id_mismatch"])
    symbols = [str(symbol).strip() for symbol in payload.get("symbols") or []]
    declared = payload.get("candidate_count")
    if declared is not None and int(declared) != len(symbols):
        raise FactorComputationBlocked(
            [f"pool_symbol_count_mismatch:declared={declared},actual={len(symbols)}"]
        )
    if not symbols or len(symbols) != len(set(symbols)):
        raise FactorComputationBlocked(["pool_symbols_invalid"])
    return pool_path, symbols, pool_rel


def validate_ohlcv_data_contract(
    *,
    root: Path,
    market: str,
    pool_id: str,
    pool_spec_rel: str,
    pool_symbols: Sequence[str],
    definition: FactorDefinition,
) -> dict[str, Any]:
    """Validate the existing us_selected_ohlcv_factors_v1 profile and readiness."""

    if market != "us":
        raise FactorComputationBlocked(
            [f"market_not_enabled_in_first_slice:{market}"]
        )
    contract_path = root / MODEL_DATA_CONTRACT
    if not contract_path.is_file():
        raise FactorComputationBlocked(["model_data_contract_missing"])
    contract = _load_yaml(contract_path)
    profile = (contract.get("profiles") or {}).get(OHLCV_PROFILE_ID)
    if not isinstance(profile, dict):
        raise FactorComputationBlocked([f"training_profile_missing:{OHLCV_PROFILE_ID}"])
    if profile.get("market") != market or profile.get("candidate_pool_id") != pool_id:
        raise FactorComputationBlocked(["profile_market_or_pool_mismatch"])
    if profile.get("candidate_pool_spec") != pool_spec_rel:
        raise FactorComputationBlocked(["profile_pool_spec_mismatch"])
    references = [str(item) for item in profile.get("references") or []]
    if "QQQ" not in references:
        raise FactorComputationBlocked(["profile_reference_qqq_missing"])
    if "QQQ" in pool_symbols:
        raise FactorComputationBlocked(["reference_instrument_in_candidate_pool"])
    boundary = profile.get("factor_eligibility_boundary") or {}
    allowed_fields = {str(field) for field in boundary.get("allowed_price_fields") or []}
    if str(boundary.get("scope") or "") != "ohlcv_only" or "close" not in allowed_fields:
        raise FactorComputationBlocked(["profile_ohlcv_boundary_invalid"])
    if not set(definition.required_fields).issubset(allowed_fields):
        raise FactorComputationBlocked(["factor_requires_field_outside_profile_boundary"])

    bundle_path = root / MODEL_DATA_BUNDLE
    if not bundle_path.is_file():
        raise FactorComputationBlocked(["model_data_bundle_missing"])
    bundle = _load_yaml(bundle_path)
    raw_components = bundle.get("components")
    if isinstance(raw_components, dict):
        components = {
            str(key): value for key, value in raw_components.items() if isinstance(value, dict)
        }
    elif isinstance(raw_components, list):
        components = {
            str(row.get("component_id")): row
            for row in raw_components
            if isinstance(row, dict) and row.get("component_id")
        }
    else:
        raise FactorComputationBlocked(["model_data_bundle_components_invalid"])
    verified_components: list[dict[str, Any]] = []
    reasons: list[str] = []
    for requirement in profile.get("required_components") or []:
        if not isinstance(requirement, dict):
            continue
        component_id = str(requirement.get("component_id") or "")
        component = components.get(component_id)
        if component is None:
            reasons.append(f"required_component_missing:{component_id}")
            continue
        status = str(component.get("status") or "blocked")
        accepted = [str(value) for value in requirement.get("accepted_statuses") or []]
        if status not in accepted:
            reasons.append(f"required_component_status:{component_id}={status}")
        coverage = float(component.get("coverage_ratio") or 0.0)
        minimum = float(requirement.get("minimum_coverage_ratio") or 0.0)
        if coverage < minimum:
            reasons.append(
                f"required_component_coverage:{component_id}={coverage}<{minimum}"
            )
        verified_components.append(
            {
                "component_id": component_id,
                "status": status,
                "coverage_ratio": coverage,
            }
        )
    if reasons:
        raise FactorComputationBlocked(reasons)
    return {
        "profile_id": OHLCV_PROFILE_ID,
        "contract_sha256": sha256_file(contract_path),
        "bundle_sha256": sha256_file(bundle_path),
        "bundle_evidence_cutoff": bundle.get("evidence_cutoff"),
        "references": references,
        "verified_components": verified_components,
        "price_basis": "governed_market_evidence_adjusted_close",
        "corporate_action_boundary": "announcement_aware_slice_pit_check",
    }


def _lifecycle_hints(
    ledger: Mapping[str, Any] | None,
) -> dict[str, dict[str, str | None]]:
    hints: dict[str, dict[str, str | None]] = {}
    if not isinstance(ledger, Mapping):
        return hints
    for symbol, entry in ledger.items():
        if not isinstance(entry, Mapping):
            continue
        status = str(entry.get("lifecycle_status") or "")
        hint: dict[str, str | None] | None = None
        if status == "not_yet_listed":
            hint = {"status": NOT_LISTED, "detail": "lifecycle_not_yet_listed"}
        elif status in {"terminated_after_date", "terminated_before_end"}:
            hint = {"status": NOT_APPLICABLE, "detail": f"lifecycle:{status}"}
        elif entry.get("suspension_effective_date"):
            hint = {"status": SUSPENDED, "detail": "lifecycle_suspension"}
        elif status == "pit_action_blocked":
            hint = {"status": MISSING_DATA, "detail": "pit_action_blocked"}
        if hint is not None:
            hints[str(symbol)] = hint
    return hints


def build_governed_factor_result(
    *,
    root: Path,
    factor_id: str,
    factor_version: str,
    pool_id: str,
    as_of: str,
    market: str = "us",
) -> dict[str, Any]:
    """Compute one factor snapshot input from the governed selected-pool slice."""

    root = root.resolve()
    definition, definition_meta = resolve_factor_definition(
        root=root, factor_id=factor_id, factor_version=factor_version
    )
    pool_path, symbols, pool_rel = resolve_pool(root=root, market=market, pool_id=pool_id)
    contract_meta = validate_ohlcv_data_contract(
        root=root,
        market=market,
        pool_id=pool_id,
        pool_spec_rel=pool_rel,
        pool_symbols=symbols,
        definition=definition,
    )
    required_positions = int(definition_meta["required_positions"])
    field = str(definition_meta["field"])
    kind = str(definition_meta["kind"])
    try:
        as_of_date = date.fromisoformat(as_of)
    except ValueError as exc:
        raise FactorComputationBlocked([f"invalid_as_of_date:{as_of}"]) from exc
    start_search = (as_of_date - timedelta(days=required_positions * 3 + 25)).isoformat()
    sessions_all = exchange_sessions(market, start_search, as_of)
    if as_of not in sessions_all:
        raise FactorComputationBlocked([f"as_of_not_exchange_session:{market}:{as_of}"])
    if len(sessions_all) < required_positions:
        raise FactorComputationBlocked(["insufficient_exchange_sessions"])
    sessions = sessions_all[-required_positions:]

    request = DataSliceRequest(
        market=market,
        pool_id=pool_id,
        symbols=tuple(symbols),
        start_date=sessions[0],
        end_date=as_of,
        as_of_cutoff=as_of,
        price_mode="anchored_adjusted",
        required_fields=(field,),
        lifecycle_mask_mode="governed_panel",
    )
    try:
        result = get_research_data_slice(request, root=root)
    except Exception as exc:  # noqa: BLE001 - preserve the blocker chain
        raise FactorComputationBlocked([f"research_slice_error:{type(exc).__name__}:{exc}"]) from exc
    receipt = result.receipt
    if not result.is_ready or result.data is None:
        blockers = [
            f"{item.get('code')}:{item.get('symbol')}"
            for item in (receipt.get("blocked_reasons") or [])
            if isinstance(item, dict)
        ] or ["research_slice_blocked"]
        raise FactorComputationBlocked(blockers, receipt=receipt)

    frame = result.data
    series: dict[str, dict[str, float | None]] = {symbol: {} for symbol in symbols}
    for row in frame.to_dict("records"):
        symbol = str(row.get("symbol"))
        day = str(row.get("time"))[:10]
        if symbol not in series or day not in sessions:
            continue
        eligible = bool(row.get("is_eligible", True))
        value = _finite_positive(row.get(field)) if eligible else None
        series[symbol][day] = value
    hints = _lifecycle_hints(receipt.get("symbol_lifecycle_ledger"))
    if kind == "momentum_return":
        computed = compute_cross_sectional_momentum(
            definition=definition,
            pool_symbols=symbols,
            sessions=sessions,
            bars=series,
            hints=hints,
        )
    elif kind == "return_std":
        computed = compute_cross_sectional_return_volatility(
            definition=definition,
            pool_symbols=symbols,
            sessions=sessions,
            closes=series,
            hints=hints,
        )
    elif kind == "volume_ratio":
        computed = compute_cross_sectional_volume_ratio(
            definition=definition,
            pool_symbols=symbols,
            sessions=sessions,
            volumes=series,
            hints=hints,
        )
    else:
        raise FactorComputationBlocked([f"unsupported_factor_implementation:{definition.factor_id}"])
    return {
        **computed,
        "market": market,
        "pool_id": pool_id,
        "pool_spec": pool_rel,
        "pool_version": sha256_file(pool_path),
        "pool_symbol_count": len(symbols),
        "pool_symbols": symbols,
        "definition": definition_meta,
        "definition_status": definition.status,
        "source": {
            "kind": "governed_research_slice",
            "slice_id": receipt.get("slice_id"),
            "data_hash": receipt.get("data_hash"),
            "source_manifest_hashes": receipt.get("source_manifest_hashes") or {},
            "pit_qualification": receipt.get("pit_qualification"),
            "pit_certified": bool(receipt.get("pit_certified")),
            "pit_limitations": list(receipt.get("pit_limitations") or []),
            "price_mode": "anchored_adjusted",
            "price_basis": contract_meta["price_basis"],
            "lifecycle_mask_mode": "governed_panel",
            "data_contract": contract_meta,
        },
    }


def build_synthetic_factor_result(
    *,
    root: Path,
    factor_id: str,
    factor_version: str,
    pool_id: str,
    market: str,
    fixture_path: Path,
) -> dict[str, Any]:
    """Compute the same rows/ranks from an explicitly synthetic fixture."""

    root = root.resolve()
    definition, definition_meta = resolve_factor_definition(
        root=root, factor_id=factor_id, factor_version=factor_version
    )
    pool_path, symbols, pool_rel = resolve_pool(root=root, market=market, pool_id=pool_id)
    fixture = json.loads(Path(fixture_path).read_text(encoding="utf-8"))
    if not isinstance(fixture, dict) or fixture.get("schema_version") != "synthetic_factor_fixture_v1":
        raise FactorComputationBlocked(["synthetic_fixture_schema_invalid"])
    if fixture.get("market") != market or fixture.get("pool_id") != pool_id:
        raise FactorComputationBlocked(["synthetic_fixture_pool_mismatch"])
    fixture_symbols = [str(symbol) for symbol in fixture.get("pool_symbols") or []]
    if fixture_symbols != symbols:
        raise FactorComputationBlocked(["synthetic_fixture_must_cover_exact_pool"])
    sessions = [str(session)[:10] for session in fixture.get("sessions") or []]
    required_positions = int(definition_meta["required_positions"])
    field = str(definition_meta["field"])
    kind = str(definition_meta["kind"])
    if len(sessions) < required_positions:
        raise FactorComputationBlocked(["synthetic_fixture_too_few_sessions"])
    selected_sessions = sessions[-required_positions:]
    bars = fixture.get("bars")
    if not isinstance(bars, dict):
        raise FactorComputationBlocked(["synthetic_fixture_bars_invalid"])
    volume_bars = fixture.get("volume_bars")
    if field == "volume":
        if not isinstance(volume_bars, dict):
            raise FactorComputationBlocked(["synthetic_fixture_volume_bars_invalid"])
        series = volume_bars
    else:
        series = bars
    hints = fixture.get("status_hints") or {}
    if kind == "momentum_return":
        computed = compute_cross_sectional_momentum(
            definition=definition,
            pool_symbols=symbols,
            sessions=selected_sessions,
            bars=series,
            hints=hints,
        )
    elif kind == "return_std":
        computed = compute_cross_sectional_return_volatility(
            definition=definition,
            pool_symbols=symbols,
            sessions=selected_sessions,
            closes=series,
            hints=hints,
        )
    elif kind == "volume_ratio":
        computed = compute_cross_sectional_volume_ratio(
            definition=definition,
            pool_symbols=symbols,
            sessions=selected_sessions,
            volumes=series,
            hints=hints,
        )
    else:
        raise FactorComputationBlocked([f"unsupported_factor_implementation:{definition.factor_id}"])
    hash_payload: dict[str, Any] = {
        "sessions": selected_sessions,
        "bars": {s: bars.get(s) for s in sorted(symbols)},
        "hints": hints,
    }
    if field == "volume":
        hash_payload["volume_bars"] = {s: series.get(s) for s in sorted(symbols)}
    fixture_bytes = Path(fixture_path).read_bytes()
    return {
        **computed,
        "market": market,
        "pool_id": pool_id,
        "pool_spec": pool_rel,
        "pool_version": sha256_file(pool_path),
        "pool_symbol_count": len(symbols),
        "pool_symbols": symbols,
        "definition": definition_meta,
        "definition_status": definition.status,
        "source": {
            "kind": "synthetic_fixture",
            "fixture_id": str(fixture.get("fixture_id") or ""),
            "fixture_sha256": sha256_bytes(fixture_bytes),
            "note": "Synthetic contract-test data only; not market data.",
            "slice_id": f"synthetic:{fixture.get('fixture_id', '')}",
            "data_hash": sha256_bytes(
                json.dumps(
                    hash_payload,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode("utf-8")
            ),
            "source_manifest_hashes": {},
            "pit_qualification": "synthetic_not_applicable",
            "pit_certified": False,
            "pit_limitations": ["synthetic_fixture_not_market_data"],
            "price_mode": "synthetic",
            "price_basis": "synthetic_fixture_values",
            "lifecycle_mask_mode": "synthetic_hints",
            "data_contract": {
                "profile_id": OHLCV_PROFILE_ID,
                "synthetic": True,
            },
        },
    }
