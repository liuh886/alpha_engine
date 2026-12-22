from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.artifacts.strategy_operations import (
    _transition_predecessor_strategies,
    build_operations_payload,
)
from src.artifacts.system_health import (
    SystemHealthError,
    build_system_health,
    validate_system_health,
)
from src.governance.active_strategy_catalog import load_active_strategy_catalog

FORMAL_CATALOG = Path("data/research/formal_model_runs/catalog.json")
FORMAL_FRESHNESS = Path("data/research/formal_model_runs/freshness.json")
MODEL_DATA = Path("data/research/model_data_bundle_v1/model-data-readiness.json")


def _operations() -> dict[str, object]:
    return build_operations_payload(
        formal_catalog=FORMAL_CATALOG,
        ledger_root=Path("data/research/strategy_signal_ledgers"),
        generated_at="2026-08-13T09:30:00Z",
    )


def _health(
    *, freshness: Path = FORMAL_FRESHNESS, model_data: Path = MODEL_DATA,
) -> dict[str, object]:
    return build_system_health(
        repository_root=Path.cwd(),
        formal_catalog=FORMAL_CATALOG,
        formal_freshness=freshness,
        operations=_operations(),
        model_data_readiness=model_data,
        generated_at="2026-08-13T09:30:00Z",
    )


def test_system_health_matches_active_or_declared_transition_strategy_set() -> None:
    payload = _health()
    validate_system_health(payload)
    active = load_active_strategy_catalog()
    observed = {row["model_version_id"] for row in payload["strategies"]}
    expected = set(active.active_model_version_ids)
    if observed != expected:
        formal = json.loads(FORMAL_CATALOG.read_text(encoding="utf-8"))
        transition = _transition_predecessor_strategies(
            formal,
            active=active,
            strategy_catalog=Path("configs/strategies/registry.json"),
        )
        assert observed == set(transition)
    assert {row["market"] for row in payload["markets"]} == {"us", "cn"}
    assert payload["research_only"] is True
    assert payload["trade_ready"] is False
    for row in payload["strategies"]:
        assert set(row["stages"]) == {
            "provider",
            "formal",
            "model_data",
            "factor",
            "signal",
            "delivery",
        }
        assert row["formal_bundle_id"]
        assert row["formal_run_id"]


def test_research_model_data_readiness_does_not_block_unbound_runtime_models() -> None:
    payload = _health()
    readiness = json.loads(MODEL_DATA.read_text(encoding="utf-8"))

    assert payload["model_data"]["scope"] == "research_training_profiles"
    assert payload["model_data"]["summary"]["component_count"] == readiness[
        "summary"
    ]["component_count"]
    assert payload["model_data"]["summary"][
        "blocked_training_profile_count"
    ] == len(readiness["summary"]["blocked_training_profiles"])

    summary = readiness["summary"]
    if summary["blocked_component_count"] > 0 or not summary["ready_training_profiles"]:
        expected_global_state = "blocked"
    elif summary["partial_component_count"] == 0 and not summary["blocked_training_profiles"]:
        expected_global_state = "current"
    else:
        expected_global_state = "scoped_blocked"
    assert payload["model_data"]["state"] == expected_global_state
    assert payload["model_data"]["ready_training_profiles"] == sorted(
        summary["ready_training_profiles"]
    )
    assert payload["model_data"]["blocked_training_profiles"] == sorted(
        summary["blocked_training_profiles"]
    )
    assert payload["model_data"]["scoped_blocked_training_profiles"] == (
        sorted(summary["blocked_training_profiles"])
        if expected_global_state == "scoped_blocked"
        else []
    )
    for row in payload["strategies"]:
        assert row["model_data_binding"] == "not_declared"
        assert row["model_data_cutoff"] is None
        assert row["stages"]["model_data"] == "not_applicable"
        # Runtime status follows its own evidence, which advances independently
        # of this research readiness report (including CN27 recovery).
        assert row["state"] in {"current", "delayed", "blocked", "inconsistent"}


def test_provider_lag_is_delayed_not_formal_corruption(tmp_path: Path) -> None:
    freshness = json.loads(FORMAL_FRESHNESS.read_text(encoding="utf-8"))
    freshness["markets"]["us"] = "2026-01-02"
    path = tmp_path / "freshness.json"
    path.write_text(json.dumps(freshness), encoding="utf-8")

    payload = _health(freshness=path)
    us = next(row for row in payload["markets"] if row["market"] == "us")
    assert us["state"] == "delayed"
    assert us["provider_formal_consistency"] == "current"
    assert us["provider_lag_sessions"] is None
    assert us["provider_lag_exact"] is False


def test_training_blockers_do_not_change_runtime_health(tmp_path: Path) -> None:
    readiness = json.loads(MODEL_DATA.read_text(encoding="utf-8"))
    path = tmp_path / "readiness.json"
    states = []
    for blocked in (0, 1):
        readiness["summary"]["blocked_component_count"] = blocked
        readiness["summary"]["partial_component_count"] = 0
        readiness["summary"]["blocked_training_profiles"] = ["unentitled-history"] if blocked else []
        path.write_text(json.dumps(readiness), encoding="utf-8")
        payload = _health(model_data=path)
        assert payload["model_data"]["state"] == ("blocked" if blocked else "current")
        states.append((payload["state"], payload["strategies"]))
    assert states[0] == states[1]


def test_consistent_old_evidence_is_delayed_by_exchange_clock(tmp_path: Path) -> None:
    formal = json.loads(FORMAL_CATALOG.read_text(encoding="utf-8"))
    operations = _operations()
    freshness = json.loads(FORMAL_FRESHNESS.read_text(encoding="utf-8"))
    for row in formal["records"]:
        row["evidence_cutoff"] = "2026-09-04"
    for row in operations["records"]:
        row["latest_completed_session"] = row["as_of"] = "2026-09-04"
    freshness["markets"] = {"us": "2026-09-04", "cn": "2026-09-04"}
    catalog_path = tmp_path / "catalog.json"
    freshness_path = tmp_path / "freshness.json"
    catalog_path.write_text(json.dumps(formal), encoding="utf-8")
    freshness_path.write_text(json.dumps(freshness), encoding="utf-8")
    payload = build_system_health(
        repository_root=Path.cwd(),
        formal_catalog=catalog_path,
        formal_freshness=freshness_path,
        operations=operations,
        model_data_readiness=MODEL_DATA,
        generated_at="2026-09-09T01:00:00Z",
    )
    validate_system_health(payload)
    markets = {row["market"]: row for row in payload["markets"]}
    for row in markets.values():
        assert row["state"] == "delayed"
        assert row["staleness"]["stale"] is True
        assert row["market_expected_cutoff"] == "2026-09-08"
        assert row["provider_formal_consistency"] == "current"
    # US Labor Day must not create a spurious missing-session warning.
    assert markets["us"]["staleness"]["sessions_behind"] == 1
    assert markets["cn"]["staleness"]["sessions_behind"] == 2


@pytest.mark.parametrize("newer_market_observation", [False, True])
def test_verified_retention_preserves_factor_date_without_a_false_delay(newer_market_observation) -> None:
    from datetime import date, timedelta
    from src.research.market_session_clock import exchange_sessions

    operations = _operations()
    model_id = "qqqi_qqq_tqqq_v4_3"
    row = next(item for item in operations["records"] if item["model_version_id"] == model_id)
    row.update(observation_state="retained_within_cadence", factor_freshness="stale",
               status="current_no_change", delivery_status="not_required")
    catalog = json.loads(FORMAL_CATALOG.read_text(encoding="utf-8"))
    cutoff = next(item["evidence_cutoff"] for item in catalog["records"] if item["model_version_id"] == model_id)
    # Current private ledgers are not a public test fixture. Declare the retained
    # snapshot and an older factor watermark explicitly for this health case.
    factor_start = (date.fromisoformat(cutoff) - timedelta(days=14)).isoformat()
    row["factor_evidence"] = [{"observed_at": exchange_sessions("us", factor_start, cutoff)[0]}]
    row["as_of"] = row["latest_completed_session"] = cutoff
    # Isolate the declared snapshot from newer live ledger commits. A US
    # observation can advance independently of the retained US formal bundle.
    for operation in operations["records"]:
        for field in ("as_of", "latest_completed_session"):
            if operation.get(field) and operation[field] > cutoff:
                operation[field] = cutoff
    observed_through = cutoff
    if newer_market_observation:
        end = (date.fromisoformat(cutoff) + timedelta(days=14)).isoformat()
        observed_through = exchange_sessions("us", cutoff, end)[1]
        other = next(item for item in operations["records"] if item["model_version_id"] == "us_x1_3")
        other["as_of"] = other["latest_completed_session"] = observed_through
    factor_date = row["factor_evidence"][0]["observed_at"]
    payload = build_system_health(repository_root=Path.cwd(), formal_catalog=FORMAL_CATALOG,
        formal_freshness=FORMAL_FRESHNESS, operations=operations, model_data_readiness=MODEL_DATA,
        generated_at=f"{observed_through}T23:00:00Z")
    retained = next(item for item in payload["strategies"] if item["model_version_id"] == model_id)
    assert retained["stages"]["factor"] == ("delayed" if newer_market_observation else "not_applicable")
    assert retained["factor_cutoff"] == factor_date
    assert retained["state"] == ("delayed" if newer_market_observation else "current")


def test_delivery_failure_degrades_strategy_health() -> None:
    operations = _operations()
    row = next(
        item
        for item in operations["records"]
        if item["model_version_id"] == "qqqi_qqq_tqqq_v4_3"
    )
    row["delivery_status"] = "failed"
    row["status"] = "current_no_change"
    payload = build_system_health(
        repository_root=Path.cwd(),
        formal_catalog=FORMAL_CATALOG,
        formal_freshness=FORMAL_FRESHNESS,
        operations=operations,
        model_data_readiness=MODEL_DATA,
        generated_at="2026-08-13T09:30:00Z",
    )
    qqq = next(
        item
        for item in payload["strategies"]
        if item["model_version_id"] == "qqqi_qqq_tqqq_v4_3"
    )
    assert qqq["stages"]["delivery"] == "blocked"
    assert qqq["state"] == "blocked"


def test_system_health_fails_closed_on_partial_operations_set() -> None:
    operations = _operations()
    operations["records"] = operations["records"][:-1]
    with pytest.raises(SystemHealthError, match="exactly match"):
        build_system_health(
            repository_root=Path.cwd(),
            formal_catalog=FORMAL_CATALOG,
            formal_freshness=FORMAL_FRESHNESS,
            operations=operations,
            model_data_readiness=MODEL_DATA,
            generated_at="2026-08-13T09:30:00Z",
        )


def test_system_health_validation_rejects_runtime_model_data_scope_drift() -> None:
    payload = _health()
    payload["strategies"][0]["model_data_binding"] = "implicit"
    with pytest.raises(SystemHealthError, match="model-data binding"):
        validate_system_health(payload)


@pytest.mark.parametrize("damage", ["truncated", "identity", "summary", "negative", "boolean", "profiles"])
def test_system_health_rejects_incomplete_readiness(tmp_path: Path, damage: str) -> None:
    readiness = json.loads(MODEL_DATA.read_text(encoding="utf-8"))
    if damage == "truncated":
        readiness = {"summary": {}}
    elif damage == "identity":
        readiness.pop("bundle_id")
    elif damage == "summary":
        readiness["summary"].pop("blocked_component_count")
    elif damage == "negative":
        readiness["summary"]["blocked_component_count"] = -1
    elif damage == "boolean":
        readiness["summary"]["partial_component_count"] = False
    else:
        readiness["summary"]["blocked_training_profiles"] = "missing-source"
    path = tmp_path / "readiness.json"
    path.write_text(json.dumps(readiness), encoding="utf-8")
    with pytest.raises(SystemHealthError, match="model-data readiness"):
        _health(model_data=path)


@pytest.mark.parametrize(
    ("blocked_components", "partial_components", "ready_profiles", "blocked_profiles", "expected_state", "expected_scoped"),
    [
        (0, 0, ["us_selected_ohlcv_factors_v1"], [], "current", []),
        (
            0,
            2,
            ["us_selected_ohlcv_factors_v1"],
            ["us_selected_alpha158_v1", "us_small_pool_price_plus_fundamentals_v1"],
            "scoped_blocked",
            ["us_selected_alpha158_v1", "us_small_pool_price_plus_fundamentals_v1"],
        ),
        (0, 1, ["us_selected_price_plus_fundamentals_v1"], [], "scoped_blocked", []),
        (
            1,
            0,
            ["us_selected_ohlcv_factors_v1"],
            ["us_selected_alpha158_v1"],
            "blocked",
            [],
        ),
        (
            0,
            0,
            [],
            ["us_selected_alpha158_v1"],
            "blocked",
            [],
        ),
    ],
)
def test_model_data_profile_level_health_rollup(
    tmp_path: Path,
    blocked_components: int,
    partial_components: int,
    ready_profiles: list[str],
    blocked_profiles: list[str],
    expected_state: str,
    expected_scoped: list[str],
) -> None:
    readiness = json.loads(MODEL_DATA.read_text(encoding="utf-8"))
    readiness["summary"].update(
        blocked_component_count=blocked_components,
        partial_component_count=partial_components,
        ready_training_profiles=ready_profiles,
        blocked_training_profiles=blocked_profiles,
    )
    path = tmp_path / "model-data-readiness.json"
    path.write_text(json.dumps(readiness), encoding="utf-8")

    payload = _health(model_data=path)
    validate_system_health(payload)

    model_data = payload["model_data"]
    assert model_data["state"] == expected_state
    assert model_data["scoped_blocked_training_profiles"] == expected_scoped
    assert model_data["summary"]["scoped_blocked_training_profile_count"] == len(expected_scoped)
    assert model_data["components"] == []
    assert model_data["profiles"] == []


def test_model_data_structured_details_populated_and_bounded(tmp_path: Path) -> None:
    payload = _health()
    validate_system_health(payload)
    model_data = payload["model_data"]
    assert model_data["state"] == "scoped_blocked"

    components = {row["component_id"]: row for row in model_data["components"]}
    raw_components = {
        row["component_id"]: row
        for row in json.loads(
            (MODEL_DATA.parent / "data-components.json").read_text(encoding="utf-8")
        )
    }
    for component_id, market, kind in (
        ("fundamentals.us_selected_equities_v2", "us", "fundamental_coverage"),
        ("fundamentals.cn_selected_equities_v3", "cn", "fundamental_coverage"),
    ):
        source = raw_components[component_id]
        component = components[component_id]
        assert component["market"] == market
        assert component["kind"] == kind
        assert component["status"] == source["status"]
        assert component["ready_symbols"] == source["ready_symbol_count"]
        assert component["total_symbols"] == source["expected_symbol_count"]
        assert component["missing_symbols"] == sorted(source["missing_symbols"])
        status_counts = (source.get("details") or {}).get("status_counts") or {}
        for key in ("conflict", "identity_missing", "provider_missing", "partial"):
            count = status_counts.get(key)
            if type(count) is int and count > 0:
                assert f"{key}:{count}" in component["blocker_reasons"]

    profiles = {row["profile_id"]: row for row in model_data["profiles"]}
    alpha158 = profiles["us_selected_alpha158_v1"]
    assert alpha158["market"] == "us"
    assert alpha158["pool_id"] == "us_selected_equities_v2"
    assert alpha158["status"] == "blocked"
    assert alpha158["blockers"] == [
        "component:factors.qlib_alpha158.panel.us.v1:required_component_missing"
    ]

    # Bound missing_symbols and fail closed on corrupt sibling detail files.
    readiness = json.loads(MODEL_DATA.read_text(encoding="utf-8"))
    readiness_path = tmp_path / "model-data-readiness.json"
    readiness_path.write_text(json.dumps(readiness), encoding="utf-8")
    many_missing = [f"SYM{i:03d}" for i in range(30, 0, -1)]
    (tmp_path / "data-components.json").write_text(
        json.dumps(
            [
                {
                    "component_id": "fundamentals.fixture",
                    "component_kind": "fundamental_coverage",
                    "market": "us",
                    "status": "partial",
                    "evidence_cutoff": "2026-11-10",
                    "ready_symbol_count": 57,
                    "expected_symbol_count": 87,
                    "missing_symbols": many_missing,
                    "details": {},
                }
            ]
        ),
        encoding="utf-8",
    )
    bounded = _health(model_data=readiness_path)
    fixture_comp = bounded["model_data"]["components"][0]
    assert len(fixture_comp["missing_symbols"]) == 20
    assert fixture_comp["missing_symbols"] == sorted(many_missing)[:20]

    (tmp_path / "training-profiles.json").write_text("{not-valid-json", encoding="utf-8")
    with pytest.raises(SystemHealthError, match="invalid health detail input"):
        _health(model_data=readiness_path)
