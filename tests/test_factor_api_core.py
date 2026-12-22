from __future__ import annotations

import copy
import json
from pathlib import Path

import pandas as pd
import pytest

from src.factor_api.contracts import load_allowlist
from src.factor_api.freshness import MarketSchedule
from src.factor_api.publication import (
    PublicationBlocked,
    code_identity,
    publish_snapshot,
    record_failure,
    validate_entry_against_repo,
)
from src.factor_api.store import (
    FactorSnapshotStore,
    FileSystemBackend,
    StoreConflictError,
    StoreIntegrityError,
    StoreNotFoundError,
)
from src.factors.library import load_factor_library
from src.factors.ohlcv_results import (
    FactorComputationBlocked,
    build_governed_factor_result,
    build_synthetic_factor_result,
    compute_cross_sectional_factor,
    compute_cross_sectional_momentum,
    compute_cross_sectional_return_volatility,
    compute_cross_sectional_volume_ratio,
    resolve_factor_definition,
)

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST_PATH = ROOT / "configs/factor_api/publication_allowlist.json"
SCHEDULE_PATH = ROOT / "configs/factor_api/market_schedule.json"
FIXTURE = ROOT / "tests/fixtures/factor_api/synthetic_ret5d_us_pool.json"
FIXTURE_VOLUME = ROOT / "tests/fixtures/factor_api/synthetic_volatility_volume_us_pool.json"
FACTOR_VOLATILITY = "ohlcv.volatility.std_ret_20d"
FACTOR_VOLUME = "ohlcv.liquidity.volume_vs_ma_20d"
NEW_FACTORS = (FACTOR_VOLATILITY, FACTOR_VOLUME)
SESSIONS_1221 = ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21"]
SESSIONS_1218 = ["2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"]


def _definition(factor_id: str = "ohlcv.momentum.ret_5d"):
    definition, meta = resolve_factor_definition(
        root=ROOT, factor_id=factor_id, factor_version="1.0"
    )
    return definition, meta


def _entry(factor_id: str = "ohlcv.momentum.ret_5d") -> dict:
    allowlist = load_allowlist(ALLOWLIST_PATH)
    return next(row for row in allowlist["entries"] if row["factor_id"] == factor_id)


def _store(tmp_path: Path) -> FactorSnapshotStore:
    return FactorSnapshotStore(FileSystemBackend(tmp_path / "store"))


def _fixture_variant(
    tmp_path: Path,
    *,
    sessions: list[str] | None = None,
    fixture_id: str = "synthetic_variant",
    modify=None,
    hints: dict | None = None,
) -> Path:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["fixture_id"] = fixture_id
    if sessions is not None:
        old_sessions = data["sessions"]
        mapping = dict(zip(old_sessions, sessions))
        data["sessions"] = list(sessions)
        data["bars"] = {
            symbol: {mapping[day]: value for day, value in bars.items()}
            for symbol, bars in data["bars"].items()
        }
    if hints:
        data["status_hints"] = hints
    if modify is not None:
        modify(data)
    path = tmp_path / f"{fixture_id}.json"
    path.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    return path


def _synthetic_result(
    tmp_path: Path,
    *,
    factor_id: str = "ohlcv.momentum.ret_5d",
    as_of: str = "2026-12-21",
    fixture: Path | None = None,
    modify=None,
    hints: dict | None = None,
) -> dict:
    if fixture is None:
        if factor_id in NEW_FACTORS:
            fixture = FIXTURE_VOLUME
        else:
            sessions = SESSIONS_1221 if as_of == "2026-12-21" else SESSIONS_1218
            fixture = _fixture_variant(
                tmp_path, sessions=sessions, fixture_id=f"fixture_{as_of.replace('-', '')}",
                modify=modify, hints=hints,
            )
    return build_synthetic_factor_result(
        root=ROOT,
        factor_id=factor_id,
        factor_version="1.0",
        pool_id="us_selected_equities_v2",
        market="us",
        fixture_path=fixture,
    )


def _publish(
    store: FactorSnapshotStore,
    tmp_path: Path,
    *,
    as_of: str = "2026-12-21",
    factor_id: str = "ohlcv.momentum.ret_5d",
    fixture: Path | None = None,
    modify=None,
    hints: dict | None = None,
    correction_reason: str | None = None,
    published_at: str | None = None,
):
    result = _synthetic_result(
        tmp_path, factor_id=factor_id, as_of=as_of, fixture=fixture, modify=modify, hints=hints
    )
    if as_of == "2026-12-21":
        computed = "2026-12-21T22:45:00Z"
        published = published_at or "2026-12-21T23:00:00Z"
    else:
        computed = "2026-12-18T22:45:00Z"
        published = published_at or "2026-12-18T23:00:00Z"
    return publish_snapshot(
        store,
        root=ROOT,
        entry=_entry(factor_id),
        result=result,
        schedule=MarketSchedule.from_file(SCHEDULE_PATH),
        computed_at_utc=computed,
        published_at_utc=published,
        correction_reason=correction_reason,
    )


def test_six_session_100_to_102_5_yields_exact_0025_and_average_tie_ranks():
    definition, meta = _definition()
    assert meta["lag"] == 5 and meta["required_price_positions"] == 6
    symbols = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "TSLA"]
    sessions = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09", "2026-01-12"]
    bars = {
        "MSFT": dict(zip(sessions, [200, 201, 202, 203, 204, 206.0])),
        "AAPL": dict(zip(sessions, [100, 100.5, 101, 101.5, 102, 102.5])),
        "NVDA": dict(zip(sessions, [50, 49.5, 50, 51, 51.5, 51.0])),
        "GOOGL": dict(zip(sessions, [120, 121, 122, 123, 123.5, 122.4])),
        "AMZN": dict(zip(sessions, [180, 181, 182, 183, 184, 181.8])),
        "TSLA": dict(zip(sessions, [250, 248, 246, 245, 244, 245.0])),
    }
    result = compute_cross_sectional_momentum(
        definition=definition, pool_symbols=symbols, sessions=sessions, bars=bars
    )
    rows = {row["symbol"]: row for row in result["rows"]}
    assert rows["AAPL"]["value"] == 0.025
    assert rows["AAPL"]["rank_desc"] == 2
    assert rows["MSFT"]["rank_desc"] == 1
    assert rows["NVDA"]["rank_desc"] == 3.5 and rows["GOOGL"]["rank_desc"] == 3.5
    assert rows["AMZN"]["rank_desc"] == 5
    assert rows["TSLA"]["rank_desc"] == 6
    assert [row["symbol"] for row in result["rows"]] == sorted(symbols)  # stable symbol order
    assert result["coverage"] == {"total": 6, "eligible": 6, "valid": 6, "excluded": {}}
    assert result["coverage_ratio"] == 1.0


def test_computation_classifies_missing_suspension_history_and_never_forward_fills():
    definition, _ = _definition()
    symbols = ["OK", "GAP", "SHORT", "IPO", "SUSP", "DELIST"]
    sessions = SESSIONS_1218
    bars = {
        "OK": dict(zip(sessions, [100, 101, 102, 103, 104, 105.0])),
        "GAP": {"2026-12-11": 100.0, "2026-12-14": 101.0, "2026-12-16": 103.0,
                "2026-12-17": 104.0, "2026-12-18": 105.0},  # 12-15 missing: no carry-forward
        "SHORT": {"2026-12-17": 100.0, "2026-12-18": 101.0},
        "IPO": dict(zip(sessions, [100, 101, 102, 103, 104, 105.0])),
        "SUSP": dict(zip(sessions, [100, 101, 102, 103, 104, 105.0])),
        "DELIST": dict(zip(sessions, [100, 101, 102, 103, 104, 105.0])),
    }
    hints = {
        "IPO": {"status": "not_listed"},
        "SUSP": {"status": "suspended"},
        "DELIST": {"status": "not_applicable"},
    }
    result = compute_cross_sectional_momentum(
        definition=definition, pool_symbols=symbols, sessions=sessions, bars=bars, hints=hints
    )
    rows = {row["symbol"]: row for row in result["rows"]}
    assert rows["OK"]["value"] == 0.05 and rows["OK"]["rank_desc"] == 1
    assert rows["GAP"] == {"symbol": "GAP", "value": None, "rank_desc": None, "reason": "missing_data"}
    assert rows["SHORT"]["reason"] == "insufficient_history"
    assert rows["IPO"]["reason"] == "not_listed"
    assert rows["SUSP"]["reason"] == "suspended"
    assert rows["DELIST"]["reason"] == "not_applicable"
    coverage = result["coverage"]
    assert coverage["total"] == 6
    assert coverage["eligible"] == 3  # OK + GAP + SHORT (not listed/suspended/not applicable excluded)
    assert coverage["valid"] == 1
    assert coverage["excluded"] == {
        "insufficient_history": 1,
        "missing_data": 1,
        "not_applicable": 1,
        "not_listed": 1,
        "suspended": 1,
    }
    assert result["coverage_ratio"] == round(1 / 3, 6)


def test_computation_blocks_invalid_inputs():
    definition, _ = _definition()
    with pytest.raises(FactorComputationBlocked, match="session_count_invalid"):
        compute_cross_sectional_momentum(
            definition=definition, pool_symbols=["A"], sessions=SESSIONS_1218[:5], bars={}
        )
    with pytest.raises(FactorComputationBlocked, match="pool_symbols_invalid"):
        compute_cross_sectional_momentum(
            definition=definition, pool_symbols=["A", "A"], sessions=SESSIONS_1218, bars={}
        )
    with pytest.raises(FactorComputationBlocked, match="no_eligible_symbols"):
        compute_cross_sectional_momentum(
            definition=definition, pool_symbols=["A"], sessions=SESSIONS_1218, bars={},
            hints={"A": "suspended"},
        )
    with pytest.raises(FactorComputationBlocked, match="unsupported_factor_implementation"):
        _definition("ohlcv.momentum.ret_10d")


def test_twenty_day_return_volatility_and_volume_ratio_formulas_are_deterministic() -> None:
    from statistics import stdev

    sessions = json.loads(FIXTURE_VOLUME.read_text(encoding="utf-8"))["sessions"]
    vol_definition, vol_meta = _definition(FACTOR_VOLATILITY)
    assert vol_meta["kind"] == "return_std"
    assert vol_meta["window"] == 20 and vol_meta["required_positions"] == 21
    assert vol_meta["required_price_positions"] == 21
    assert vol_meta["unit"] == "decimal_return_std"
    closes = {
        "ALPHA": dict(zip(sessions, [100.0 if index % 2 == 0 else 110.0 for index in range(21)])),
        "FLAT": dict(zip(sessions, [100.0] * 21)),
        "TREND": dict(zip(sessions, [100.0 + index for index in range(21)])),
    }
    vol = compute_cross_sectional_return_volatility(
        definition=vol_definition,
        pool_symbols=["ALPHA", "FLAT", "TREND"],
        sessions=sessions,
        closes=closes,
    )
    alpha_returns = [110.0 / 100.0 - 1.0 if index % 2 == 0 else 100.0 / 110.0 - 1.0 for index in range(20)]
    vol_rows = {row["symbol"]: row for row in vol["rows"]}
    assert vol_rows["ALPHA"]["value"] == round(stdev(alpha_returns), 12)
    assert vol_rows["ALPHA"]["rank_desc"] == 1
    assert vol_rows["FLAT"]["value"] == 0.0
    assert vol_rows["FLAT"]["rank_desc"] == 3
    assert vol_rows["TREND"]["rank_desc"] == 2
    assert vol["unit"] == "decimal_return_std"
    assert vol["required_positions"] == 21

    volume_definition, volume_meta = _definition(FACTOR_VOLUME)
    assert volume_meta["kind"] == "volume_ratio"
    assert volume_meta["field"] == "volume" and volume_meta["window"] == 20
    assert volume_meta["required_positions"] == 20
    assert volume_meta["unit"] == "decimal_ratio_delta"
    volume_sessions = sessions[-20:]
    volumes = {
        "HIGH": dict(zip(volume_sessions, [100.0] * 19 + [150.0])),
        "ZERO": dict(zip(volume_sessions, [100.0] * 20)),
        "LOW": dict(zip(volume_sessions, [100.0] * 19 + [50.0])),
    }
    volume = compute_cross_sectional_volume_ratio(
        definition=volume_definition,
        pool_symbols=["HIGH", "ZERO", "LOW"],
        sessions=volume_sessions,
        volumes=volumes,
    )
    volume_rows = {row["symbol"]: row for row in volume["rows"]}
    expected_high = round(150.0 / ((19 * 100.0 + 150.0) / 20.0) - 1.0, 12)
    expected_low = round(50.0 / ((19 * 100.0 + 50.0) / 20.0) - 1.0, 12)
    assert volume_rows["HIGH"]["value"] == expected_high
    assert volume_rows["ZERO"]["value"] == 0.0
    assert volume_rows["LOW"]["value"] == expected_low
    assert [volume_rows[symbol]["rank_desc"] for symbol in ("HIGH", "ZERO", "LOW")] == [1, 2, 3]


def test_new_factors_use_same_missing_history_and_no_forward_fill_rules() -> None:
    sessions = json.loads(FIXTURE_VOLUME.read_text(encoding="utf-8"))["sessions"]
    vol_definition, _ = _definition(FACTOR_VOLATILITY)
    gap_closes = dict(zip(sessions, [100.0 + index for index in range(21)]))
    gap_closes.pop(sessions[5])
    short_closes = dict(zip(sessions[10:], [100.0 + index for index in range(11)]))
    vol = compute_cross_sectional_return_volatility(
        definition=vol_definition,
        pool_symbols=["GAP", "SHORT", "SUSP", "OK"],
        sessions=sessions,
        closes={
            "GAP": gap_closes,
            "SHORT": short_closes,
            "SUSP": dict(zip(sessions, [100.0] * 21)),
            "OK": dict(zip(sessions, [100.0 + index for index in range(21)])),
        },
        hints={"SUSP": {"status": "suspended"}},
    )
    vol_rows = {row["symbol"]: row for row in vol["rows"]}
    assert vol_rows["GAP"]["reason"] == "missing_data"
    assert vol_rows["SHORT"]["reason"] == "insufficient_history"
    assert vol_rows["SUSP"]["reason"] == "suspended"
    assert vol_rows["OK"]["value"] is not None
    assert vol["coverage"]["eligible"] == 3 and vol["coverage"]["valid"] == 1

    volume_definition, _ = _definition(FACTOR_VOLUME)
    volume_sessions = sessions[-20:]
    zero_volumes = dict(zip(volume_sessions, [100.0] * 20))
    zero_volumes[volume_sessions[3]] = 0.0
    volume = compute_cross_sectional_volume_ratio(
        definition=volume_definition,
        pool_symbols=["ZERO", "OK"],
        sessions=volume_sessions,
        volumes={
            "ZERO": zero_volumes,
            "OK": dict(zip(volume_sessions, [100.0] * 20)),
        },
    )
    volume_rows = {row["symbol"]: row for row in volume["rows"]}
    assert volume_rows["ZERO"]["reason"] == "missing_data"
    assert volume_rows["OK"]["value"] == 0.0


def test_synthetic_fixture_covers_exact_pool_and_accepts_second_factor_reuse(tmp_path: Path):
    result = _synthetic_result(tmp_path)
    rows = {row["symbol"]: row for row in result["rows"]}
    assert result["coverage"] == {"total": 87, "eligible": 87, "valid": 87, "excluded": {}}
    assert rows["AAPL"] == {"symbol": "AAPL", "value": 0.025, "rank_desc": 2, "reason": None}
    assert rows["MSFT"]["rank_desc"] == 1
    assert rows["NVDA"]["rank_desc"] == 3.5 and rows["GOOGL"]["rank_desc"] == 3.5
    assert result["source"]["kind"] == "synthetic_fixture"
    # Second factor reuses the same computation/route with no new implementation.
    second = _synthetic_result(tmp_path, factor_id="ohlcv.momentum.ret_3d")
    assert second["factor_id"] == "ohlcv.momentum.ret_3d"
    assert second["lag"] == 3 and second["sessions"] == SESSIONS_1221[-4:]
    assert len(second["rows"]) == 87
    assert second["coverage"]["valid"] == 87


def test_synthetic_volatility_and_volume_samples_reuse_pool_and_routes(tmp_path: Path):
    store = _store(tmp_path)
    volatility = _synthetic_result(tmp_path, factor_id=FACTOR_VOLATILITY)
    volume = _synthetic_result(tmp_path, factor_id=FACTOR_VOLUME)
    assert volatility["kind"] == "return_std" and volatility["required_positions"] == 21
    assert len(volatility["sessions"]) == 21
    assert volatility["coverage"] == {"total": 87, "eligible": 87, "valid": 87, "excluded": {}}
    vol_rows = {row["symbol"]: row for row in volatility["rows"]}
    assert vol_rows["MSFT"]["rank_desc"] == 1
    assert vol_rows["NVDA"]["rank_desc"] == 2.5 and vol_rows["GOOGL"]["rank_desc"] == 2.5
    assert vol_rows["AAPL"]["rank_desc"] == 4
    assert vol_rows["AMZN"]["rank_desc"] == 5
    assert vol_rows["AAOI"]["value"] == 0.0 and vol_rows["AAOI"]["rank_desc"] == 46.5

    assert volume["kind"] == "volume_ratio" and volume["required_positions"] == 20
    assert len(volume["sessions"]) == 20
    assert volume["coverage"] == {"total": 87, "eligible": 87, "valid": 87, "excluded": {}}
    volume_rows = {row["symbol"]: row for row in volume["rows"]}
    assert volume_rows["MSFT"] == {
        "symbol": "MSFT", "value": 0.904761904762, "rank_desc": 1, "reason": None
    }
    assert volume_rows["AAPL"] == {
        "symbol": "AAPL", "value": 0.463414634146, "rank_desc": 2, "reason": None
    }
    assert volume_rows["NVDA"]["rank_desc"] == 3.5 and volume_rows["GOOGL"]["rank_desc"] == 3.5
    assert volume_rows["AMZN"]["value"] == -0.487179487179
    assert volume_rows["AMZN"]["rank_desc"] == 87

    for factor_id in NEW_FACTORS:
        published = _publish(store, tmp_path, factor_id=factor_id)
        assert published["status"] == "published"
        assert published["snapshot_id"].startswith(f"{factor_id}__1.0__")
        assert len(store.list_receipts(factor_id, "1.0", "us_selected_equities_v2")) == 1
    again = _publish(store, tmp_path, factor_id=FACTOR_VOLATILITY)
    assert again["status"] == "already_published"


def test_governed_slice_plumbing_maps_lifecycle_and_locks_inputs(monkeypatch, tmp_path: Path):
    definition, _ = _definition()
    symbols = [row["symbol"] for row in _synthetic_result(tmp_path)["rows"]]
    sessions = SESSIONS_1221
    suspect_symbol = symbols[-1]
    records = []
    for symbol in symbols:
        base = 100.0 if symbol not in {"AAPL", "MSFT"} else (100.0 if symbol == "AAPL" else 200.0)
        for index, day in enumerate(sessions):
            records.append(
                {
                    "symbol": symbol,
                    "time": day,
                    "close": base * (1.0 + 0.005 * index) if symbol not in {"AAPL", "MSFT"} else (
                        100.0 + index * 0.5 if symbol == "AAPL" else 200.0 + index
                    ),
                    "is_eligible": symbol != suspect_symbol,
                    "ineligible_reason": "suspended" if symbol == suspect_symbol else None,
                }
            )
    frame = pd.DataFrame(records)
    receipt = {
        "status": "ready",
        "slice_id": "slice_us_test",
        "data_hash": "e" * 64,
        "source_manifest_hashes": {"prices.us_selected_equities_v2": "f" * 64},
        "pit_qualification": "observation_cutoff_verified_not_revision_certified",
        "pit_certified": False,
        "pit_limitations": ["vendor_available_time_unverified"],
        "symbol_lifecycle_ledger": {
            suspect_symbol: {
                "lifecycle_status": "active",
                "suspension_effective_date": "2026-12-01",
            }
        },
        "blocked_reasons": [],
    }

    class _Result:
        def __init__(self) -> None:
            self.is_ready = True
            self.data = frame
            self.receipt = receipt

    import src.factors.ohlcv_results as results_module

    captured = {}

    def fake_slice(request, root=None):
        captured["request"] = request
        return _Result()

    monkeypatch.setattr(results_module, "get_research_data_slice", fake_slice)
    monkeypatch.setattr(
        results_module,
        "exchange_sessions",
        lambda market, start, end: [day for day in sessions if start <= day <= end],
    )
    result = build_governed_factor_result(
        root=ROOT, factor_id="ohlcv.momentum.ret_5d", factor_version="1.0",
        pool_id="us_selected_equities_v2", as_of="2026-12-21",
    )
    assert captured["request"].required_fields == ("close",)
    assert captured["request"].price_mode == "anchored_adjusted"
    assert captured["request"].lifecycle_mask_mode == "governed_panel"
    assert captured["request"].as_of_cutoff == "2026-12-21"
    rows = {row["symbol"]: row for row in result["rows"]}
    assert rows["AAPL"]["value"] == round(102.5 / 100.0 - 1.0, 12) == 0.025
    assert rows[suspect_symbol]["reason"] == "suspended"
    assert result["source"]["slice_id"] == "slice_us_test"
    assert result["source"]["pit_certified"] is False
    assert result["source"]["data_contract"]["profile_id"] == "us_selected_ohlcv_factors_v1"


def test_governed_real_local_slice_is_qualified_or_blocked(monkeypatch):
    # Uses the checked-in local US87 market evidence slice (cutoff 2026-11-19).
    from src.factors.ohlcv_results import (
        build_governed_factor_result as build,
    )
    try:
        result = build(
            root=ROOT, factor_id="ohlcv.momentum.ret_5d", factor_version="1.0",
            pool_id="us_selected_equities_v2", as_of="2026-11-19",
        )
    except FactorComputationBlocked as exc:
        assert exc.reasons  # blocked reason is returned instead of substituted data
        return
    assert result["coverage"]["total"] == 87
    assert result["coverage"]["valid"] >= 80
    assert result["coverage_ratio"] >= 0.95
    assert result["sessions"] == [
        "2026-11-12", "2026-11-13", "2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19"
    ]
    assert len(result["rows"]) == 87


def test_governed_real_local_slice_supports_volatility_and_volume_samples():
    for factor_id, required_positions in (
        (FACTOR_VOLATILITY, 21),
        (FACTOR_VOLUME, 20),
    ):
        try:
            result = build_governed_factor_result(
                root=ROOT, factor_id=factor_id, factor_version="1.0",
                pool_id="us_selected_equities_v2", as_of="2026-11-19",
            )
        except FactorComputationBlocked as exc:
            assert exc.reasons
            continue
        assert len(result["sessions"]) == required_positions
        assert result["coverage"]["total"] == 87
        assert result["coverage"]["valid"] >= 80
        assert result["coverage_ratio"] >= 0.95
        assert len(result["rows"]) == 87


def test_validate_entry_rejects_tampered_allowlist_hashes():
    entry = dict(_entry())
    entry["definition_hash"] = "0" * 64
    with pytest.raises(PublicationBlocked, match="definition_hash_mismatch"):
        validate_entry_against_repo(ROOT, entry)
    entry = dict(_entry())
    entry["research_receipt_sha256"] = "0" * 64
    with pytest.raises(PublicationBlocked, match="research_receipt"):
        validate_entry_against_repo(ROOT, entry)
    entry = dict(_entry())
    entry["audience"] = ["public"]
    with pytest.raises(PublicationBlocked, match="approval_record_field_mismatch:audience"):
        validate_entry_against_repo(ROOT, entry)


def test_manifest_binds_identity_sources_times_code_and_never_copies_formula(tmp_path: Path):
    store = _store(tmp_path)
    published = _publish(store, tmp_path, as_of="2026-12-21")
    receipt = published["receipt"]
    verified = store.read_verified_snapshot(receipt, entry=_entry())
    manifest = verified["manifest"]
    assert manifest["schema_version"] == "factor_result_manifest_v1"
    assert manifest["definition"]["implementation_hash"] == _entry()["definition_hash"]
    assert "expression" not in json.dumps(manifest)
    assert manifest["pool_definition"]["pool_version"] == _entry()["pool_version"]
    assert manifest["pool_definition"]["symbol_count"] == 87
    assert manifest["params"]["lag"] == 5
    assert manifest["params"]["required_price_positions"] == 6
    assert manifest["known_time"] == {
        "as_of": "2026-12-21", "available_at": "2026-12-21T22:30:00Z"
    }
    assert manifest["compute_time"] == {"computed_at": "2026-12-21T22:45:00Z"}
    assert manifest["code"] == code_identity(ROOT)
    assert manifest["source"]["data_hash"]
    assert manifest["research_receipt_sha256"] == _entry()["research_receipt_sha256"]
    assert manifest["approval_record_sha256"] == _entry()["approval_record_sha256"]
    assert receipt["revision"] == 1
    assert receipt["published_at"] == "2026-12-21T23:00:00Z"
    assert receipt["known_at"] == receipt["published_at"]
    payload = verified["payload"]
    assert payload["expected_session"] == "2026-12-21"
    assert payload["research_only"] is True and payload["trade_ready"] is False


def test_publish_idempotency_newer_day_and_concurrent_stale_task_no_rollback(tmp_path: Path):
    store = _store(tmp_path)
    first = _publish(store, tmp_path, as_of="2026-12-21")
    pointer_after_first = first["pointer"]
    again = _publish(store, tmp_path, as_of="2026-12-21")
    assert again["status"] == "already_published"
    assert again["snapshot_id"] == first["snapshot_id"]
    assert again["pointer"] == pointer_after_first
    receipts = store.list_receipts("ohlcv.momentum.ret_5d", "1.0", "us_selected_equities_v2")
    assert len(receipts) == 1

    # Publish an older date (historical backfill): stored, pointer unchanged.
    older = _publish(store, tmp_path, as_of="2026-12-18")
    assert older["status"] == "published"
    assert older["pointer_status"] == "kept_newer"
    assert store.read_pointer("ohlcv.momentum.ret_5d", "1.0", "us_selected_equities_v2")["snapshot_id"] == first["snapshot_id"]
    assert len(store.list_receipts("ohlcv.momentum.ret_5d", "1.0", "us_selected_equities_v2")) == 2

    # Different snapshot id for the same date is a correction and requires a reason.
    with pytest.raises(PublicationBlocked, match="correction_reason_required"):
        _publish(
            store, tmp_path, as_of="2026-12-21",
            modify=lambda data: data["bars"]["AAPL"].__setitem__("2026-12-21", 103.0),
        )


def test_same_day_correction_creates_revision_and_keeps_old_snapshot(tmp_path: Path):
    store = _store(tmp_path)
    first = _publish(store, tmp_path, as_of="2026-12-21")
    corrected = _publish(
        store,
        tmp_path,
        as_of="2026-12-21",
        fixture=_fixture_variant(
            tmp_path, sessions=SESSIONS_1221, fixture_id="corrected",
            modify=lambda data: data["bars"]["AAPL"].__setitem__("2026-12-21", 103.0),
        ),
        correction_reason="AAPL 2026-12-21 close corrected from vendor revision r2",
        published_at="2026-12-21T23:20:00Z",
    )
    assert corrected["status"] == "published"
    assert corrected["revision"] == 2
    assert corrected["snapshot_id"] != first["snapshot_id"]
    assert corrected["pointer"]["snapshot_id"] == corrected["snapshot_id"]
    receipts = store.list_receipts("ohlcv.momentum.ret_5d", "1.0", "us_selected_equities_v2")
    assert [(row["as_of"], row["revision"]) for row in receipts] == [
        ("2026-12-21", 1), ("2026-12-21", 2)
    ]
    old_receipt = store.get_receipt(
        "ohlcv.momentum.ret_5d", "1.0", "us_selected_equities_v2", first["snapshot_id"]
    )
    assert old_receipt["correction_reason"] is None
    old_payload = store.read_verified_snapshot(old_receipt, entry=_entry())["payload"]
    new_payload = store.read_verified_snapshot(corrected["receipt"], entry=_entry())["payload"]
    old_aapl = next(row for row in old_payload["rows"] if row["symbol"] == "AAPL")
    new_aapl = next(row for row in new_payload["rows"] if row["symbol"] == "AAPL")
    assert old_aapl["value"] == 0.025 and new_aapl["value"] == 0.03
    assert corrected["receipt"]["correction_reason"].startswith("AAPL")
    # known_at history: at 23:10 only revision 1 is visible; at 23:25 both are visible.
    r1 = store.history_receipts(
        factor_id="ohlcv.momentum.ret_5d", factor_version="1.0",
        pool_id="us_selected_equities_v2", start="2026-12-21", end="2026-12-21",
        known_at="2026-12-21T23:10:00Z",
    )
    r2 = store.history_receipts(
        factor_id="ohlcv.momentum.ret_5d", factor_version="1.0",
        pool_id="us_selected_equities_v2", start="2026-12-21", end="2026-12-21",
        known_at="2026-12-21T23:25:00Z",
    )
    assert [row["revision"] for row in r1] == [1]
    assert [row["revision"] for row in r2] == [1, 2]


def test_coverage_below_threshold_blocks_publication_and_keeps_pointer(tmp_path: Path):
    store = _store(tmp_path)
    first = _publish(store, tmp_path, as_of="2026-12-21")
    hints = {symbol: {"status": "missing_data"} for symbol in ["S01", "S02", "S03", "S04", "S05", "S06", "S07", "S08", "S09", "S10"]}
    # Real pool prefixes: use actual symbol names from the fixture.
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    hints = {symbol: {"status": "missing_data"} for symbol in data["pool_symbols"][:10]}
    with pytest.raises(PublicationBlocked) as excinfo:
        _publish(store, tmp_path, as_of="2026-12-21", hints=hints,
                 fixture=_fixture_variant(tmp_path, sessions=SESSIONS_1221, fixture_id="lowcov", hints=hints))
    assert any(reason.startswith("coverage_below_threshold") for reason in excinfo.value.reasons)
    assert store.read_pointer("ohlcv.momentum.ret_5d", "1.0", "us_selected_equities_v2")["snapshot_id"] == first["snapshot_id"]
    failure_key = record_failure(
        store,
        entry=_entry(),
        reason=";".join(excinfo.value.reasons),
        details={"as_of": "2026-12-21"},
        failed_at_utc="2026-12-21T23:05:00Z",
    )
    assert failure_key.startswith("factor_results/v1/failures/ohlcv.momentum.ret_5d/")
    assert store.backend.exists(failure_key)


def test_immutable_integrity_corruption_is_detected_and_rollback_audits(tmp_path: Path):
    store = _store(tmp_path)
    first = _publish(store, tmp_path, as_of="2026-12-18")
    second = _publish(store, tmp_path, as_of="2026-12-21")
    assert store.read_pointer("ohlcv.momentum.ret_5d", "1.0", "us_selected_equities_v2")["snapshot_id"] == second["snapshot_id"]

    # Corrupt the verified object bytes directly; read_verified must fail.
    object_key = store._key("objects", "sha256", f"{second['receipt']['payload_sha256']}.json")
    original_bytes = store.backend.read_bytes(object_key)
    store.backend.replace(object_key, original_bytes[:-1] + b"X")
    with pytest.raises(StoreIntegrityError):
        store.read_verified_snapshot(second["receipt"], entry=_entry())
    store.backend.replace(object_key, original_bytes)  # operator restore
    assert store.read_verified_snapshot(second["receipt"], entry=_entry())["payload"]["as_of"] == "2026-12-21"

    rolled = store.rollback_latest(
        factor_id="ohlcv.momentum.ret_5d", factor_version="1.0",
        pool_id="us_selected_equities_v2", snapshot_id=first["snapshot_id"],
        operator="owner", reason="operator rollback drill",
        recorded_at_utc="2026-12-22T01:00:00Z", entry=_entry(),
    )
    assert rolled["status"] == "rolled_back"
    assert rolled["pointer"]["snapshot_id"] == first["snapshot_id"]
    assert rolled["pointer"]["rollback"]["operator"] == "owner"
    assert store.backend.exists(rolled["audit_key"])
    assert store.read_pointer("ohlcv.momentum.ret_5d", "1.0", "us_selected_equities_v2")["as_of"] == "2026-12-18"
    # Rollback target must be verified; unknown snapshot is not found.
    with pytest.raises(StoreNotFoundError):
        store.rollback_latest(
            factor_id="ohlcv.momentum.ret_5d", factor_version="1.0",
            pool_id="us_selected_equities_v2", snapshot_id="missing",
            operator="owner", reason="x", recorded_at_utc="2026-12-22T01:00:00Z", entry=_entry(),
        )


def test_store_rejects_path_traversal_and_bad_receipt(tmp_path: Path):
    store = _store(tmp_path)
    with pytest.raises(Exception):
        store.list_receipts("../escape", "1.0", "us_selected_equities_v2")
    with pytest.raises(StoreNotFoundError):
        store.get_receipt("ohlcv.momentum.ret_5d", "1.0", "us_selected_equities_v2", "missing")


def test_second_factor_uses_same_store_and_allowlist_without_new_code_route(tmp_path: Path):
    store = _store(tmp_path)
    published = _publish(store, tmp_path, as_of="2026-12-21", factor_id="ohlcv.momentum.ret_3d")
    assert published["status"] == "published"
    assert published["snapshot_id"].startswith("ohlcv.momentum.ret_3d__1.0__")
    receipts = store.list_receipts("ohlcv.momentum.ret_3d", "1.0", "us_selected_equities_v2")
    assert len(receipts) == 1
    assert receipts[0]["revision"] == 1
