from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from scripts.refresh_cn_27_v1_3_formal import (
    Cn27V13RefreshError,
    _check_recipe_identity,
    extend_bars,
    refresh_cn_27_v1_3,
)
from src.artifacts.formal_bundle_reader import load_formal_run
from src.research.cn27_v1_3_replay import replay_cn_27_v1_3

ROOT = Path(__file__).resolve().parents[1]
FROZEN_PRICES = (
    ROOT / "artifacts/evidence/cn_all_weather_alpha_rotation_v1/source_ohlcv.csv"
)
FIELDS = ("open", "high", "low", "close", "volume")
FULL_CUTOFF = "2026-09-04"
TRUNCATED_CUTOFF = "2026-06-30"


def _write_day_bin(path: Path, values: list[float]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = np.asarray([0.0, *values], dtype="<f4")
    path.write_bytes(payload.tobytes())


def _write_provider_panel(
    provider_dir: Path, bars: pd.DataFrame, *, cutoff: str
) -> None:
    frame = bars.copy()
    frame["date"] = pd.to_datetime(frame["date"])
    frame = frame.loc[frame["date"] <= pd.Timestamp(cutoff)]
    dates = sorted(frame["date"].dt.strftime("%Y-%m-%d").unique().tolist())
    (provider_dir / "calendars").mkdir(parents=True, exist_ok=True)
    (provider_dir / "calendars" / "day.txt").write_text(
        "\n".join(dates) + "\n", encoding="utf-8"
    )
    (provider_dir / "instruments").mkdir(parents=True, exist_ok=True)
    symbols = sorted(frame["symbol"].astype(str).unique().tolist())
    (provider_dir / "instruments" / "cn.txt").write_text(
        "".join(
            f"{symbol.zfill(6)}\t{dates[0]}\t{dates[-1]}\n" for symbol in symbols
        ),
        encoding="utf-8",
    )
    by_symbol = frame["symbol"].astype(str)
    for symbol in symbols:
        key = symbol.zfill(6)
        sub = frame.loc[by_symbol.eq(symbol)].copy()
        sub = sub.set_index(sub["date"].dt.strftime("%Y-%m-%d"))
        for field in FIELDS:
            values = [
                float(sub.loc[day, field]) if day in sub.index else float("nan")
                for day in dates
            ]
            _write_day_bin(provider_dir / "features" / key / f"{field}.day.bin", values)


def _write_manifest(path: Path, cutoff: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "cutoff": cutoff,
                "quarantined_symbols": [],
                "legacy_copied_symbols": [],
                "unresolved_stale_symbols": [],
            }
        ),
        encoding="utf-8",
    )


def _frozen_bars() -> pd.DataFrame:
    return pd.read_csv(FROZEN_PRICES, dtype={"symbol": str}, parse_dates=["date"])


def test_replay_exact_incumbent() -> None:
    receipt = replay_cn_27_v1_3(root=ROOT)
    assert receipt["decision"] == "exact_replay"
    assert receipt["research_only"] is True
    assert receipt["trade_ready"] is False


def test_replay_missing_root_is_invalid_evidence(tmp_path: Path) -> None:
    receipt = replay_cn_27_v1_3(root=tmp_path / "absent")
    assert receipt["decision"] == "invalid_evidence"


def test_replay_revised_prices_are_data_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import src.research.cn27_v1_3_replay as replay_module

    monkeypatch.setattr(replay_module, "_sha256_file", lambda path: "0" * 64)
    receipt = replay_cn_27_v1_3(root=ROOT)
    assert receipt["decision"] == "data_blocked"


def test_recipe_identity_drift_fails_closed() -> None:
    from scripts.refresh_cn_27_v1_3_formal import RECIPE_ID as _RECIPE_ID

    current = {
        "portfolio_contract": {
            "maximum_single_equity_sleeve_share": 0.22,
            "maximum_sector_equity_sleeve_share": 0.45,
            "minimum_effective_names": 8.0,
        }
    }
    recipe = {
        "id": _RECIPE_ID,
        "maximum_single_equity_sleeve_share": 0.99,
        "maximum_sector_equity_sleeve_share": 0.45,
        "minimum_effective_names": 8.0,
    }
    with pytest.raises(Cn27V13RefreshError, match="param drifted"):
        _check_recipe_identity(recipe, current)


def test_refresh_cutoff_must_extend(tmp_path: Path) -> None:
    current_path = tmp_path / "current.json"
    current_path.write_text(
        json.dumps({"model_id": "cn_27_v1_3", "evidence_cutoff": "2026-09-04"}),
        encoding="utf-8",
    )
    with pytest.raises(Cn27V13RefreshError, match="extend beyond"):
        refresh_cn_27_v1_3(
            current_package=current_path,
            provider_dir=tmp_path / "provider",
            provider_manifest=tmp_path / "manifest.json",
            cutoff="2020-01-01",
            generated_at="2026-09-08T00:00:00Z",
            output=tmp_path / "candidate.json",
        )


def test_refresh_manifest_cutoff_mismatch_fails_closed(tmp_path: Path) -> None:
    run = load_formal_run(ROOT, "cn_27_v1_3")
    state = run.refresh_state()
    current_path = tmp_path / "current.json"
    current_path.write_text(json.dumps(state), encoding="utf-8")
    manifest_path = tmp_path / "manifest.json"
    _write_manifest(manifest_path, "2020-01-01")
    with pytest.raises(Cn27V13RefreshError, match="cutoff"):
        refresh_cn_27_v1_3(
            current_package=current_path,
            provider_dir=tmp_path / "provider",
            provider_manifest=manifest_path,
            cutoff="2026-09-05",
            generated_at="2026-09-08T00:00:00Z",
            output=tmp_path / "candidate.json",
        )


def test_extend_bars_restatement_fails_closed(tmp_path: Path) -> None:
    bars = _frozen_bars()
    restated = bars.copy()
    mask = restated["symbol"].astype(str).eq("600900")
    restated.loc[mask, "close"] = restated.loc[mask, "close"] * 1.01
    extra = restated.loc[restated["date"] == restated["date"].max()].copy()
    extra["date"] = extra["date"] + pd.Timedelta(days=7)
    provider_input = pd.concat([restated, extra], ignore_index=True)
    provider_dir = tmp_path / "provider"
    _write_provider_panel(provider_dir, provider_input, cutoff="2026-09-11")
    with pytest.raises(Cn27V13RefreshError, match="restated"):
        extend_bars(
            frozen_bars=bars, provider_dir=provider_dir, cutoff="2026-09-11"
        )


def test_refresh_truncated_extension_rebuilds_exact_prefix(tmp_path: Path) -> None:
    bars = _frozen_bars()
    truncated = bars.loc[bars["date"] <= pd.Timestamp(TRUNCATED_CUTOFF)].copy()
    assert not truncated.empty
    frozen_path = tmp_path / "source_ohlcv_trunc.csv"
    truncated.to_csv(frozen_path, index=False)
    provider_dir = tmp_path / "provider"
    _write_provider_panel(provider_dir, bars, cutoff=FULL_CUTOFF)
    manifest_path = tmp_path / "manifest.json"
    _write_manifest(manifest_path, FULL_CUTOFF)

    run = load_formal_run(ROOT, "cn_27_v1_3")
    state = run.refresh_state()
    current = copy.deepcopy(state)
    current["evidence_cutoff"] = TRUNCATED_CUTOFF
    for field in ("report", "positions", "trades"):
        current[field] = [
            row for row in state[field] if str(row["date"]) <= TRUNCATED_CUTOFF
        ]
    assert current["report"] and len(current["report"]) < len(state["report"])
    current["evidence"] = {
        **state["evidence"],
        "source_prices": frozen_path.relative_to(ROOT).as_posix()
        if frozen_path.is_relative_to(ROOT)
        else str(frozen_path),
        "source_prices_sha256": hashlib.sha256(frozen_path.read_bytes()).hexdigest(),
    }
    current_path = tmp_path / "current.json"
    current_path.write_text(json.dumps(current), encoding="utf-8")
    output = tmp_path / "candidate.json"
    summary = refresh_cn_27_v1_3(
        current_package=current_path,
        provider_dir=provider_dir,
        provider_manifest=manifest_path,
        cutoff=FULL_CUTOFF,
        generated_at="2026-09-08T00:00:00Z",
        output=output,
    )
    candidate = json.loads(output.read_text(encoding="utf-8"))
    assert candidate["evidence_cutoff"] == FULL_CUTOFF
    assert candidate["backtest_id"] == "cn_27_v1_3-through-2026_09_04"
    assert "operating_state" not in candidate["evidence"]
    assert candidate["operational_monitoring"]["status"] == "separate_runtime_signal_ledger"
    assert candidate["operational_monitoring"]["runtime_state_embedded"] is False
    from src.research.cn27_v1_3_replay import rows_close_enough

    for field in ("report", "positions", "trades"):
        assert rows_close_enough(
            candidate[field][: len(current[field])], current[field]
        )
    assert len(candidate["report"]) > len(current["report"])
    assert summary["model_selection_reopened"] is False
    published_report = state["report"]
    assert len(candidate["report"]) == len(published_report)
    for fresh_row, published_row in zip(candidate["report"], published_report):
        assert fresh_row["date"] == published_row["date"]
        for key, value in published_row.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                assert fresh_row[key] == value
            else:
                assert abs(float(fresh_row[key]) - float(value)) <= 1e-6 * max(
                    1.0, abs(float(value))
                )


def test_execute_strategy_skips_contract_frozen_cn_27_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import scripts.run_formal_strategy_refresh as refresh_runner
    from scripts.run_formal_strategy_refresh import PLAN_SCHEMA, _task, execute_strategy

    def fail_if_adapter_invoked(**_kwargs):
        raise AssertionError("contract-frozen CN_27 must never invoke its refresh adapter")

    monkeypatch.setattr(refresh_runner, "_run_cn_27", fail_if_adapter_invoked)

    task = {
        "strategy_id": "cn_27",
        "model_family_id": "cn_27_rotation",
        "model_version_id": "cn_27_v1_3",
        "model_kind": "rules_based_allocation",
        "market": "cn",
        "publication_input": "native_bundle_v2",
        "formal_refresh_capability_status": "available",
        "formal_refresh_adapter_id": "cn_27_v1_3_formal_refresh_v1",
        "formal_refresh_block_reason": None,
        "planned_provider_cutoff": FULL_CUTOFF,
        "formal_refresh_required": True,
        "mtm_refresh_required": False,
    }
    plan = {"schema_version": PLAN_SCHEMA, "tasks": [task]}
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    resolved = _task(plan_path, "cn_27")
    assert resolved["formal_refresh_adapter_id"] == "cn_27_v1_3_formal_refresh_v1"
    receipt = execute_strategy(
        root=ROOT,
        task=resolved,
        provider_root=tmp_path / "provider",
        formal_v2_root=ROOT / "data/research/formal_model_runs",
        current_preview_root=ROOT / "data/research/model_runs",
        result_root=tmp_path / "result",
        generated_at="2026-09-08T00:00:00Z",
    )
    assert receipt["execution_status"] == "contract_frozen_retained"
    assert receipt["contract_frozen"] is True
    assert receipt["formal_lifecycle_status"] == "contract_frozen_prospective_pending"
    assert receipt["contract_frozen_through"] == FULL_CUTOFF
    assert receipt["replay_verdict"] == "skipped_contract_frozen"


def test_execute_strategy_cn_27_missing_provider_fails_closed_when_not_frozen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    import scripts.run_formal_strategy_refresh as refresh_runner
    from src.artifacts.formal_refresh import ContractFormalLifecycle

    monkeypatch.setattr(
        refresh_runner,
        "_task_contract_lifecycle",
        lambda _root, _task: ContractFormalLifecycle(
            lifecycle_status="active", contract_frozen=False
        ),
    )
    monkeypatch.setattr(
        refresh_runner,
        "replay_cn_27_v1_3",
        lambda *, root: {"decision": "exact_replay"},
    )
    task = {
        "strategy_id": "cn_27",
        "model_family_id": "cn_27_rotation",
        "model_version_id": "cn_27_v1_3",
        "model_kind": "rules_based_allocation",
        "market": "cn",
        "publication_input": "native_bundle_v2",
        "formal_refresh_capability_status": "available",
        "formal_refresh_adapter_id": "cn_27_v1_3_formal_refresh_v1",
        "formal_refresh_block_reason": None,
        "planned_provider_cutoff": "2026-09-05",
        "formal_refresh_required": True,
        "mtm_refresh_required": False,
    }
    # When a strategy is NOT contract-frozen, a missing provider surfaces as a
    # subprocess failure, which main() converts to an execution_failed receipt.
    with pytest.raises(subprocess.CalledProcessError):
        refresh_runner.execute_strategy(
            root=ROOT,
            task=task,
            provider_root=tmp_path / "provider",
            formal_v2_root=ROOT / "data/research/formal_model_runs",
            current_preview_root=ROOT / "data/research/model_runs",
            result_root=tmp_path / "result",
            generated_at="2026-09-08T00:00:00Z",
        )


def test_rows_close_enough_tolerates_blas_reduction_order_noise() -> None:
    from src.research.cn27_v1_3_replay import rows_close_enough

    assert rows_close_enough({"x": 1.0}, {"x": 1.0 + 1e-9})
    assert not rows_close_enough({"x": 1.0}, {"x": 1.0 + 1e-3})


def test_operating_cutoff_extends_observation_without_reopening_history_or_using_future_bars() -> None:
    from scripts.cn27_v1_3_formal_common import load_k2_context
    from src.research.cn27_v1_2 import compute_v1_2_features
    from src.research.cn27_v1_3_projected import run_projected_recipe

    context = load_k2_context(ROOT / "configs/research_experiments/cn_27_v1_3_projected_concentration_discovery_v1.yaml")
    # Synthetic rows are test fixtures only; publication acceptance uses real bars.
    extra = context.bars.loc[context.bars["date"].eq(pd.Timestamp(FULL_CUTOFF))].copy()
    extra["date"] = pd.Timestamp("2026-09-07")
    bars = pd.concat([context.bars, extra], ignore_index=True)

    def observe(source):
        return run_projected_recipe(source, compute_v1_2_features(source, context.contract),
            context.contract, context.recipe, observation_end="2026-09-07")

    observed = observe(bars)
    assert observed.daily.index.max() == pd.Timestamp("2026-09-07")
    pd.testing.assert_frame_equal(observed.daily.loc[:FULL_CUTOFF], context.result.daily, check_flags=False)
    assert observed.metrics_by_window == context.result.metrics_by_window
    future = extra.copy()
    future["date"] = pd.Timestamp("2026-09-08")
    future[list(FIELDS[:4])] *= 10.0
    with_future = observe(pd.concat([bars, future], ignore_index=True))
    assert with_future.daily.attrs["operating_state"] == observed.daily.attrs["operating_state"]


def test_pinned_source_recovery_preserves_frozen_history(tmp_path: Path, monkeypatch) -> None:
    from src.data.adapters.base import FetchResult
    from src.data.adapters.tencent_fqkline_adapter import TencentQfqHistoryAdapter
    bars = _frozen_bars()
    extra = bars.loc[bars["date"] == bars["date"].max()].copy()
    extra["date"] = extra["date"] + pd.Timedelta(days=7)
    truthful = pd.concat([bars, extra], ignore_index=True)
    restated = truthful.copy()
    restated.loc[restated.symbol.eq("600900"), "close"] *= 1.01
    provider = tmp_path / "provider"
    _write_provider_panel(provider, restated, cutoff="2026-09-11")
    def fetch(self, req):
        return FetchResult(provider=self.name, symbol=req.symbol, market="cn", start=req.start, end=req.end,
                           df=truthful.loc[truthful.symbol.eq(req.symbol)].copy(), provider_symbol="sh600900")
    monkeypatch.setattr(TencentQfqHistoryAdapter, "fetch_daily_bars", fetch)
    result = extend_bars(frozen_bars=bars, provider_dir=provider, cutoff="2026-09-11", recovery_dir=tmp_path / "recovery")
    assert len(result.attrs["provider_recoveries"]) == 1
    assert result.attrs["provider_recoveries"][0]["frozen_overlap_verified"] is True
    pd.testing.assert_frame_equal(
        bars.sort_values(["date", "symbol"]).reset_index(drop=True),
        result.loc[result.date <= bars.date.max()].reset_index(drop=True), check_dtype=False,
    )
    # The source being pinned is not sufficient; its prices must reproduce history.
    def wrong_fetch(self, req):
        return FetchResult(provider=self.name, symbol=req.symbol, market="cn", start=req.start, end=req.end,
                           df=restated.loc[restated.symbol.eq(req.symbol)].copy())
    monkeypatch.setattr(TencentQfqHistoryAdapter, "fetch_daily_bars", wrong_fetch)
    with pytest.raises(Cn27V13RefreshError, match="pinned source also restated"):
        extend_bars(frozen_bars=bars, provider_dir=provider, cutoff="2026-09-11", recovery_dir=tmp_path / "rejected")


def test_recovery_uses_recorded_vendor_basis_but_still_rejects_wrong_or_future_source(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    import scripts.refresh_cn_27_v1_3_formal as module
    from src.data.adapters.base import FetchResult
    from src.data.adapters.tencent_fqkline_adapter import TencentQfqHistoryAdapter

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 16, 0, 0, tzinfo=timezone.utc)

    monkeypatch.setattr(module, "datetime", Clock)
    old = _frozen_bars().loc[lambda df: df.symbol.eq("600938")].set_index("date")
    # Synthetic extension tests basis and cutoff checks, not a real session result.
    extra = old.tail(1).copy()
    extra.index = pd.DatetimeIndex(["2026-10-15"], name="date")
    truthful = pd.concat([old, extra])
    vendor = truthful.copy()
    vendor[list(FIELDS[:4])] -= 0.81324

    def fetch(self, req):
        return FetchResult(provider=self.name, symbol=req.symbol, market="cn", start=req.start, end=req.end, df=vendor.reset_index(), provider_symbol="sh600938")

    monkeypatch.setattr(TencentQfqHistoryAdapter, "fetch_daily_bars", fetch)

    def recover(name):
        return module._recover_pinned_source(symbol="600938", old=old, frame=truthful, frozen_end=old.index.max(), cutoff="2026-10-15", recovery_dir=tmp_path / name)

    recovered, receipt = recover("valid")
    assert receipt["frozen_overlap_verified"] is True
    assert receipt["recovered_cutoff"] == "2026-10-15"
    assert receipt["price_basis_bridge"]["source_basis_date_upper_bound"] == "2026-10-16"
    assert receipt["price_basis_bridge"]["observation_cutoff"] == "2026-10-15"
    pd.testing.assert_frame_equal(recovered.loc[old.index], old.loc[:, list(FIELDS)], check_exact=False, atol=1e-10, rtol=0)
    vendor = truthful.copy()  # The same timestamp cannot excuse an unapplied vendor event.
    with pytest.raises(Cn27V13RefreshError, match="pinned source also restated"):
        recover("wrong")
    vendor.index = list(vendor.index[:-1]) + [pd.Timestamp("2026-10-16")]
    vendor.index.name = "date"
    with pytest.raises(Cn27V13RefreshError, match="exceeds the observation cutoff"):
        recover("future")

    times = iter([datetime(2026, 10, 15, 15, 59, tzinfo=timezone.utc), datetime(2026, 10, 15, 16, 0, tzinfo=timezone.utc)])

    class CrossingClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return next(times)

    monkeypatch.setattr(module, "datetime", CrossingClock)
    with pytest.raises(Cn27V13RefreshError, match="market-date boundary"):
        recover("crossing")
