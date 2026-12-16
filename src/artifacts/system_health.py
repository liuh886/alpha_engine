"""Build one multi-watermark health snapshot from governed read models."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from src.artifacts.model_run_bundle_v2 import validate_catalog
from src.artifacts.strategy_operations import (
    StrategyOperationsError,
    _staleness,
    _transition_predecessor_strategies,
)
from src.governance.active_strategy_catalog import (
    ActiveStrategy,
    ActiveStrategyCatalogError,
    assert_formal_catalog_matches_active_strategies,
    load_active_strategy_catalog,
)

SCHEMA_VERSION = "1.0.0"
STATES = {"current", "delayed", "blocked", "inconsistent", "not_applicable"}
MODEL_DATA_STATES = STATES | {"scoped_blocked"}
MAX_REPORTED_MISSING_SYMBOLS = 20
HEALTH_PRECEDENCE = {
    "not_applicable": 0,
    "current": 1,
    "delayed": 2,
    "blocked": 3,
    "inconsistent": 4,
}


class SystemHealthError(ValueError):
    """Raised when governed health inputs are structurally inconsistent."""


def _object(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemHealthError(f"invalid health input: {path}") from exc
    if not isinstance(payload, dict):
        raise SystemHealthError(f"health input root must be an object: {path}")
    return payload


def _date(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        try:
            return datetime.strptime(value, "%Y-%m-%d").date().isoformat()
        except ValueError as exc:
            raise SystemHealthError(f"invalid health watermark: {value}") from exc


def _max_date(values: Sequence[str | None]) -> str | None:
    retained = [value for value in values if value]
    return max(retained) if retained else None


def _trading_sessions_between(start_iso: str, end_iso: str) -> int:
    """Count weekdays in (start, end]: same calendar rule as operations."""
    from datetime import date as _date
    from datetime import timedelta

    start = _date.fromisoformat(start_iso)
    end = _date.fromisoformat(end_iso)
    if end <= start:
        return 0
    return sum(
        1
        for offset in range(1, (end - start).days + 1)
        if (start + timedelta(days=offset)).weekday() < 5
    )


def _state_max(states: Sequence[str]) -> str:
    invalid = set(states) - STATES
    if invalid:
        raise SystemHealthError(f"unsupported health states: {sorted(invalid)}")
    return max(states, key=lambda value: HEALTH_PRECEDENCE[value])


def _factor_cutoff(operation: Mapping[str, Any]) -> str | None:
    rows = operation.get("factor_evidence")
    if isinstance(rows, list):
        observed = [
            _date(row.get("observed_at")) for row in rows if isinstance(row, Mapping)
        ]
        if any(observed):
            return _max_date(observed)
    return _date(operation.get("latest_completed_session"))


def _last_signal_change(strategy: ActiveStrategy, repository_root: Path) -> str | None:
    records_root = repository_root / strategy.signal_ledger / "records"
    if not records_root.is_dir():
        return None
    changed: list[str] = []
    for path in sorted(records_root.glob("*.json")):
        payload = _object(path)
        signal = payload.get("signal")
        if not isinstance(signal, Mapping) or signal.get("should_alert") is not True:
            continue
        observed = _date(payload.get("signal_date") or signal.get("signal_date"))
        if observed:
            changed.append(observed)
    return max(changed) if changed else None


def _delivery_state(status_value: object) -> tuple[str, str | None]:
    status = str(status_value or "")
    if status == "sent":
        return "current", status
    if status in {"not_required", "unchanged", "suppressed"}:
        return "not_applicable", status
    if status in {"failed", "delivery_failed", "error"}:
        return "blocked", status
    if status in {"pending", "skipped_not_configured"}:
        return "delayed", status
    if status in {"not available", ""}:
        return "not_applicable", None
    raise SystemHealthError(f"unsupported delivery status: {status}")


def _operation_state(operation: Mapping[str, Any]) -> str:
    status = str(operation.get("status") or "")
    if status in {"blocked", "pipeline_unavailable", "delivery_failed"}:
        return "blocked"
    if status == "stale":
        return "delayed"
    if status in {
        "awaiting_observation",
        "current_no_change",
        "target_pending_execution",
        "execution_observed",
    }:
        return "current"
    raise SystemHealthError(f"unsupported Strategy Operations status: {status}")


def _freshness_state(value: object) -> str:
    text = str(value or "unknown")
    if text == "current":
        return "current"
    if text == "stale":
        return "delayed"
    if text in {"blocked", "unknown"}:
        return "blocked"
    raise SystemHealthError(f"unsupported freshness status: {text}")


def _model_data_summary(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """Reject missing readiness facts instead of treating them as zero blockers."""
    if (
        payload.get("schema_version") not in ("1.0", "1.1")
        or payload.get("research_only") is not True
        or payload.get("trade_ready") is not False
        or not re.fullmatch(r"[0-9a-f]{64}", str(payload.get("bundle_id") or ""))
        or not payload.get("evidence_cutoff")
        or _date(payload.get("evidence_cutoff")) != payload["evidence_cutoff"]
    ):
        raise SystemHealthError("model-data readiness identity or research boundary is invalid")
    try:
        built_at = datetime.fromisoformat(str(payload["built_at"]).replace("Z", "+00:00"))
    except (KeyError, ValueError) as exc:
        raise SystemHealthError("model-data readiness build time is invalid") from exc
    if built_at.tzinfo is None:
        raise SystemHealthError("model-data readiness build time must include a timezone")
    summary = payload.get("summary")
    if not isinstance(summary, Mapping):
        raise SystemHealthError("model-data readiness summary is missing")
    for name in ("component_count", "ready_component_count", "partial_component_count", "blocked_component_count"):
        if type(summary.get(name)) is not int or summary[name] < 0:
            raise SystemHealthError(f"model-data readiness count is invalid: {name}")
    if summary["component_count"] == 0:
        raise SystemHealthError("model-data readiness has no components")
    for name in ("ready_training_profiles", "blocked_training_profiles"):
        profiles = summary.get(name)
        if not isinstance(profiles, list) or any(not isinstance(value, str) or not value for value in profiles):
            raise SystemHealthError(f"model-data readiness profiles are invalid: {name}")
    return summary


def _optional_object_list(path: Path) -> list[dict[str, Any]] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemHealthError(f"invalid health detail input: {path}") from exc
    if not isinstance(payload, list) or any(not isinstance(row, Mapping) for row in payload):
        raise SystemHealthError(f"health detail input must be a list of objects: {path}")
    return [dict(row) for row in payload]


def _component_blocker_reasons(row: Mapping[str, Any]) -> list[str]:
    reasons: list[str] = []
    details = row.get("details")
    if isinstance(details, Mapping):
        promotion_blocker = details.get("promotion_blocker")
        if isinstance(promotion_blocker, str) and promotion_blocker.strip():
            reasons.append(promotion_blocker.strip())
        status_counts = details.get("status_counts")
        if isinstance(status_counts, Mapping):
            for key in ("conflict", "identity_missing", "provider_missing", "partial"):
                count = status_counts.get(key)
                if type(count) is int and count > 0:
                    reasons.append(f"{key}:{count}")
    for field, label in (
        ("missing_symbols", "missing_symbols"),
        ("invalid_symbols", "invalid_symbols"),
        ("quarantined_symbols", "quarantined_symbols"),
    ):
        symbols = row.get(field)
        if isinstance(symbols, list) and symbols:
            reasons.append(f"{label}:{len(symbols)}")
    status = str(row.get("status") or "").strip().lower()
    if status in {"blocked", "not_provided"} and not reasons:
        reasons.append(f"status:{status}")
    return list(dict.fromkeys(reasons))


def _project_model_data_components(
    raw_components: Sequence[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    if not raw_components:
        return []
    projected: list[dict[str, Any]] = []
    for row in raw_components:
        component_id = str(row.get("component_id") or "").strip()
        if not component_id:
            raise SystemHealthError("model-data component entry is missing component_id")
        raw_missing = row.get("missing_symbols", [])
        if not isinstance(raw_missing, list):
            raise SystemHealthError(
                f"model-data component missing_symbols is invalid: {component_id}"
            )
        missing_symbols = sorted(
            {str(symbol).strip() for symbol in raw_missing if str(symbol).strip()}
        )[:MAX_REPORTED_MISSING_SYMBOLS]
        ready_symbols = row.get("ready_symbol_count", 0)
        total_symbols = row.get("expected_symbol_count", 0)
        if type(ready_symbols) is not int or ready_symbols < 0:
            raise SystemHealthError(
                f"model-data component ready_symbol_count is invalid: {component_id}"
            )
        if type(total_symbols) is not int or total_symbols < 0:
            raise SystemHealthError(
                f"model-data component expected_symbol_count is invalid: {component_id}"
            )
        projected.append(
            {
                "component_id": component_id,
                "market": str(row.get("market") or "").strip().lower(),
                "kind": str(row.get("component_kind") or "").strip(),
                "status": str(row.get("status") or "").strip().lower(),
                "evidence_cutoff": _date(row.get("evidence_cutoff")),
                "ready_symbols": ready_symbols,
                "total_symbols": total_symbols,
                "missing_symbols": missing_symbols,
                "blocker_reasons": _component_blocker_reasons(row),
            }
        )
    projected.sort(key=lambda item: item["component_id"])
    return projected


def _project_model_data_profiles(
    raw_profiles: Sequence[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    if not raw_profiles:
        return []
    projected: list[dict[str, Any]] = []
    for row in raw_profiles:
        profile_id = str(row.get("profile_id") or "").strip()
        if not profile_id:
            raise SystemHealthError("model-data profile entry is missing profile_id")
        raw_blockers = row.get("failed_gates", [])
        if not isinstance(raw_blockers, list) or any(
            not isinstance(item, str) for item in raw_blockers
        ):
            raise SystemHealthError(
                f"model-data profile failed_gates is invalid: {profile_id}"
            )
        projected.append(
            {
                "profile_id": profile_id,
                "market": str(row.get("market") or "").strip().lower(),
                "pool_id": str(row.get("candidate_pool_id") or "").strip(),
                "status": str(row.get("status") or "").strip().lower(),
                "blockers": [item for item in raw_blockers if item],
            }
        )
    projected.sort(key=lambda item: item["profile_id"])
    return projected


def _model_data_health_state(
    summary: Mapping[str, Any],
) -> tuple[str, list[str], list[str], list[str]]:
    ready_profiles = sorted(str(value) for value in summary["ready_training_profiles"])
    blocked_profiles = sorted(str(value) for value in summary["blocked_training_profiles"])
    if summary["blocked_component_count"] > 0 or not ready_profiles:
        return "blocked", ready_profiles, blocked_profiles, []
    if summary["partial_component_count"] == 0 and not blocked_profiles:
        return "current", ready_profiles, blocked_profiles, []
    return "scoped_blocked", ready_profiles, blocked_profiles, list(blocked_profiles)


def build_system_health(
    *,
    repository_root: Path,
    formal_catalog: Path,
    formal_freshness: Path,
    operations: Mapping[str, Any],
    model_data_readiness: Path,
    generated_at: str,
) -> dict[str, Any]:
    """Build health from the canonical Strategy Operations read model."""

    root = repository_root.resolve()
    strategy_catalog = root / "configs/strategies/registry.json"
    active = load_active_strategy_catalog(strategy_catalog)
    formal = _object(formal_catalog)
    validate_catalog(formal)
    try:
        assert_formal_catalog_matches_active_strategies(formal, active)
        strategies_by_model = active.by_model_version_id
    except ActiveStrategyCatalogError as original:
        try:
            strategies_by_model = _transition_predecessor_strategies(
                formal,
                active=active,
                strategy_catalog=strategy_catalog,
            )
        except StrategyOperationsError as transition_error:
            raise SystemHealthError(str(original)) from transition_error
    freshness = _object(formal_freshness)
    model_data = _object(model_data_readiness)

    operation_rows = operations.get("records")
    formal_rows = formal.get("records")
    if not isinstance(operation_rows, list) or not isinstance(formal_rows, list):
        raise SystemHealthError("formal/operations records are missing")
    operations_by_model = {
        str(row.get("model_version_id")): row
        for row in operation_rows
        if isinstance(row, Mapping)
    }
    formal_by_model = {
        str(row.get("model_version_id")): row
        for row in formal_rows
        if isinstance(row, Mapping)
    }
    expected_ids = set(strategies_by_model)
    if set(operations_by_model) != expected_ids or set(formal_by_model) != expected_ids:
        raise SystemHealthError("health inputs do not exactly match the active strategy set")

    market_cutoffs = freshness.get("markets")
    if not isinstance(market_cutoffs, Mapping):
        raise SystemHealthError("formal provider-resolved market cutoffs are missing")
    model_data_cutoff = _date(model_data.get("evidence_cutoff"))
    model_data_summary = _model_data_summary(model_data)
    (
        model_data_state,
        ready_training_profiles,
        blocked_training_profiles,
        scoped_blocked_training_profiles,
    ) = _model_data_health_state(model_data_summary)
    model_data_dir = model_data_readiness.resolve().parent
    model_data_components = _project_model_data_components(
        _optional_object_list(model_data_dir / "data-components.json")
    )
    model_data_profiles = _project_model_data_profiles(
        _optional_object_list(model_data_dir / "training-profiles.json")
    )

    expected_market_candidates: dict[str, list[str | None]] = {}
    last_changes: dict[str, str | None] = {}
    for strategy in strategies_by_model.values():
        operation = operations_by_model[strategy.model_version_id]
        formal_record = formal_by_model[strategy.model_version_id]
        last_changes[strategy.model_version_id] = _last_signal_change(strategy, root)
        expected_market_candidates.setdefault(strategy.market, []).extend(
            [
                _date(market_cutoffs.get(strategy.market)),
                _date(formal_record.get("evidence_cutoff")),
                _date(operation.get("latest_completed_session")),
                _date(operation.get("as_of")),
            ]
        )

    markets: list[dict[str, Any]] = []
    market_state: dict[str, str] = {}
    market_expected: dict[str, str | None] = {}
    for market in sorted(expected_market_candidates):
        provider_cutoff = _date(market_cutoffs.get(market))
        # A set of mutually consistent old receipts is still delayed today.
        # Reuse the operations clock; it observes exchange holidays and never
        # fetches data or initiates an evaluation.
        staleness = _staleness(provider_cutoff, market=market, generated_at=generated_at)
        calendar_cutoff = staleness["expected_cutoff"]
        expected_cutoff = _max_date([
            *expected_market_candidates[market],
            str(calendar_cutoff) if calendar_cutoff is not None else None,
        ])
        if provider_cutoff is None or expected_cutoff is None or calendar_cutoff is None:
            state = "blocked"
        elif provider_cutoff < expected_cutoff:
            state = "delayed"
        elif provider_cutoff == expected_cutoff:
            state = "current"
        else:
            state = "inconsistent"
        market_state[market] = state
        market_expected[market] = expected_cutoff
        markets.append(
            {
                "market": market,
                "state": state,
                "market_expected_cutoff": expected_cutoff,
                "market_expected_cutoff_source": "max_exchange_calendar_and_governed_active_watermark",
                "provider_cutoff": provider_cutoff,
                "provider_cutoff_source": "governed_benchmark_market_session",
                "provider_lag_sessions": 0 if state == "current" else None,
                "provider_lag_exact": state == "current",
                "provider_formal_consistency": (
                    "current" if state in {"current", "delayed"} else state
                ),
                "staleness": {
                    "as_of": provider_cutoff,
                    "expected_cutoff": expected_cutoff,
                    "sessions_behind": staleness["sessions_behind"]
                    if expected_cutoff == calendar_cutoff else None,
                    "stale": bool(
                        staleness["stale"] or state != "current"
                    ),
                },
            }
        )

    strategies: list[dict[str, Any]] = []
    for strategy in strategies_by_model.values():
        model_id = strategy.model_version_id
        operation = operations_by_model[model_id]
        formal_record = formal_by_model[model_id]
        provider_cutoff = _date(market_cutoffs.get(strategy.market))
        formal_cutoff = _date(formal_record.get("evidence_cutoff"))
        factor_cutoff = _factor_cutoff(operation)
        signal_evaluation = _date(operation.get("as_of")) or _date(
            operation.get("latest_completed_session")
        )
        delivery_state, delivery_status = _delivery_state(
            operation.get("delivery_status")
        )
        formal_state = (
            "blocked"
            if formal_cutoff is None or provider_cutoff is None
            else ("delayed" if formal_cutoff < provider_cutoff else "current")
        )
        # The shared Model Data Bundle is a research/training-plane readiness
        # report.  It is not an active runtime dependency until a frozen model
        # contract explicitly binds a training profile.  Treating its aggregate
        # component state as a runtime stage would let an unrelated future
        # training profile block every active strategy.
        data_state = "not_applicable"
        factor_state = _freshness_state(operation.get("factor_freshness"))
        signal_state = _operation_state(operation)
        retained = operation.get("observation_state") == "retained_within_cadence"
        if retained and formal_state == "current" and formal_cutoff == market_expected[strategy.market]:
            # No factor recomputation is due. Preserve its original watermark;
            # current own formal evidence supports observation of this target.
            factor_state = "not_applicable"
        internal_state = _state_max(
            [
                market_state[strategy.market],
                formal_state,
                data_state,
                factor_state,
                signal_state,
                delivery_state,
            ]
        )
        strategies.append(
            {
                "strategy_id": strategy.strategy_id,
                "model_version_id": model_id,
                "market": strategy.market,
                "state": internal_state,
                "market_expected_cutoff": market_expected[strategy.market],
                "provider_cutoff": provider_cutoff,
                "formal_cutoff": formal_cutoff,
                "model_data_cutoff": None,
                "model_data_binding": "not_declared",
                "factor_cutoff": factor_cutoff,
                "observation_state": operation.get("observation_state", "unavailable"),
                "last_signal_evaluation": signal_evaluation,
                "last_signal_change": last_changes[model_id],
                "delivery_state": delivery_state,
                "delivery_status": delivery_status,
                "stages": {
                    "provider": market_state[strategy.market],
                    "formal": formal_state,
                    "model_data": data_state,
                    "factor": factor_state,
                    "signal": signal_state,
                    "delivery": delivery_state,
                },
                "formal_bundle_id": formal_record.get("bundle_id"),
                "formal_run_id": formal_record.get("run_id"),
            }
        )

    deployment_commit = os.environ.get("GITHUB_SHA") or None
    deployment_run = os.environ.get("GITHUB_RUN_ID") or None
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": generated_at,
        "state": _state_max([row["state"] for row in strategies]),
        "markets": markets,
        "strategies": strategies,
        "deployment": {
            "state": "not_applicable",
            "expected_commit_sha": deployment_commit,
            "workflow_run_id": deployment_run,
            "live_acceptance": "verified_after_deployment",
            "receipt": "deployment.json",
        },
        "model_data": {
            "state": model_data_state,
            "scope": "research_training_profiles",
            "evidence_cutoff": model_data_cutoff,
            "bundle_id": model_data.get("bundle_id"),
            "summary": {
                "component_count": model_data_summary["component_count"],
                "ready_component_count": model_data_summary["ready_component_count"],
                "partial_component_count": model_data_summary["partial_component_count"],
                "blocked_component_count": model_data_summary["blocked_component_count"],
                "ready_training_profile_count": len(ready_training_profiles),
                "blocked_training_profile_count": len(blocked_training_profiles),
                "scoped_blocked_training_profile_count": len(
                    scoped_blocked_training_profiles
                ),
            },
            "ready_training_profiles": ready_training_profiles,
            "blocked_training_profiles": blocked_training_profiles,
            "scoped_blocked_training_profiles": scoped_blocked_training_profiles,
            "components": model_data_components,
            "profiles": model_data_profiles,
        },
        "research_only": True,
        "trade_ready": False,
    }


def validate_system_health(payload: Mapping[str, Any]) -> None:
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise SystemHealthError("unsupported system health schema")
    if payload.get("research_only") is not True or payload.get("trade_ready") is not False:
        raise SystemHealthError("system health research boundary is invalid")
    if payload.get("state") not in STATES:
        raise SystemHealthError("system health state is invalid")
    model_data = payload.get("model_data")
    if (
        not isinstance(model_data, Mapping)
        or model_data.get("state") not in MODEL_DATA_STATES
        or model_data.get("scope") != "research_training_profiles"
        or not isinstance(model_data.get("summary"), Mapping)
    ):
        raise SystemHealthError("system health model-data scope is invalid")
    for list_field in (
        "ready_training_profiles",
        "blocked_training_profiles",
        "scoped_blocked_training_profiles",
    ):
        if list_field in model_data:
            values = model_data[list_field]
            if not isinstance(values, list) or any(
                not isinstance(item, str) or not item for item in values
            ):
                raise SystemHealthError(
                    f"system health model-data {list_field} is invalid"
                )
    for detail_field in ("components", "profiles"):
        if detail_field in model_data:
            rows = model_data[detail_field]
            if not isinstance(rows, list) or any(
                not isinstance(item, Mapping) for item in rows
            ):
                raise SystemHealthError(
                    f"system health model-data {detail_field} is invalid"
                )
    markets = payload.get("markets")
    strategies = payload.get("strategies")
    if not isinstance(markets, list) or not markets:
        raise SystemHealthError("system health markets are missing")
    if not isinstance(strategies, list) or not strategies:
        raise SystemHealthError("system health strategies are missing")
    for row in [*markets, *strategies]:
        if not isinstance(row, Mapping) or row.get("state") not in STATES:
            raise SystemHealthError("system health row state is invalid")
    for row in strategies:
        stages = row.get("stages")
        if not isinstance(stages, Mapping):
            raise SystemHealthError("strategy health stages are missing")
        if any(value not in STATES for value in stages.values()):
            raise SystemHealthError("strategy stage state is invalid")
        if (
            row.get("model_data_binding") != "not_declared"
            or row.get("model_data_cutoff") is not None
            or stages.get("model_data") != "not_applicable"
        ):
            raise SystemHealthError("strategy model-data binding is invalid")


def write_system_health(path: Path, payload: Mapping[str, Any]) -> bool:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n"
    current = path.read_text(encoding="utf-8") if path.is_file() else None
    if current == encoded:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(encoded, encoding="utf-8")
    return True
