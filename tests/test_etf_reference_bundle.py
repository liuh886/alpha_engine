from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.data.adapters.base import DataFetchError, FetchRequest, FetchResult
from src.data.adapters.tiingo_adapter import TiingoRateLimitError
from src.data.etf_reference_bundle import (
    ETFReferenceBundleError,
    build_etf_reference_bundle,
    load_etf_reference_bundle,
    reconcile_adjusted_bars,
)
from src.research.etf_strategy_data import fetch_governed_etf_strategy_bars

CONTRACT = Path("configs/data/qqqi_qqq_tqqq_reference_bundle_v1.yaml")
RESEARCH_CONTRACT = Path("configs/data/qqqi_qqq_tqqq_reference_research_v2.yaml")


def _bars(
    symbol: str,
    *,
    start: str,
    periods: int = 25,
    professional: bool = False,
) -> pd.DataFrame:
    dates = pd.bdate_range(start, periods=periods)
    base = {
        "QQQ": 400.0,
        "QQQI": 50.0,
        "TQQQ": 60.0,
        "SGOV": 100.0,
        "^VIX": 18.0,
        "^VXN": 22.0,
    }[symbol]
    close = pd.Series(base * np.cumprod(np.full(periods, 1.001)), index=dates)
    open_price = close * 0.999
    frame = pd.DataFrame(
        {
            "date": dates,
            "open": open_price.values,
            "high": (close * 1.01).values,
            "low": (open_price * 0.99).values,
            "close": close.values,
            "volume": np.arange(periods, dtype=float) + 1000.0,
            "amount": close.values * (np.arange(periods, dtype=float) + 1000.0),
            "factor": np.ones(periods),
        }
    )
    if professional:
        frame["raw_open"] = frame["open"] / 0.95
        frame["raw_high"] = frame["high"] / 0.95
        frame["raw_low"] = frame["low"] / 0.95
        frame["raw_close"] = frame["close"] / 0.95
        frame["raw_volume"] = frame["volume"]
        frame["cash_distribution"] = 0.0
        frame["split_factor"] = 1.0
        if symbol == "QQQI":
            frame.loc[10, "cash_distribution"] = 0.60
        if symbol == "TQQQ":
            frame.loc[12, "split_factor"] = 2.0
    return frame


@dataclass
class FakeAdapter:
    _name: str
    frames: dict[str, pd.DataFrame]

    @property
    def name(self) -> str:
        return self._name

    def fetch_daily_bars(self, req: FetchRequest) -> FetchResult:
        symbol = req.symbol.upper()
        if symbol not in self.frames:
            raise DataFetchError(f"missing fixture for {symbol}")
        frame = self.frames[symbol].copy()
        frame.attrs["provider_metadata"] = {
            "ticker": symbol,
            "name": f"{symbol} fixture",
        }
        return FetchResult(
            provider=self.name,
            symbol=symbol,
            market=req.market,
            start=req.start,
            end=req.end,
            df=frame,
            provider_symbol=symbol,
        )


@dataclass
class RateLimitedAdapter:
    _name: str = "tiingo"

    @property
    def name(self) -> str:
        return self._name

    def fetch_daily_bars(self, req: FetchRequest) -> FetchResult:
        raise TiingoRateLimitError(
            status_code=429,
            path=f"tiingo/daily/{req.symbol.upper()}",
            attempts=1,
            retry_after_seconds=3600.0,
            rate_limit_reset="next-hour",
        )


@dataclass
class FailingAdapter:
    _name: str
    error: Exception
    calls: int = 0

    @property
    def name(self) -> str:
        return self._name

    def fetch_daily_bars(self, req: FetchRequest) -> FetchResult:
        self.calls += 1
        raise self.error


def _fallback_frames() -> dict[str, pd.DataFrame]:
    return {
        "QQQ": _bars("QQQ", start="2024-01-29"),
        "QQQI": _bars("QQQI", start="2024-01-30"),
        "TQQQ": _bars("TQQQ", start="2024-01-29"),
    }


def _primary_frames() -> dict[str, pd.DataFrame]:
    return {
        symbol: frame.assign(
            raw_open=frame["open"] / 0.95,
            raw_high=frame["high"] / 0.95,
            raw_low=frame["low"] / 0.95,
            raw_close=frame["close"] / 0.95,
            raw_volume=frame["volume"],
            cash_distribution=0.0,
            split_factor=1.0,
        )
        for symbol, frame in _fallback_frames().items()
    }


def _reconciliation_settings() -> dict[str, float | int]:
    return {
        "minimum_overlap_sessions": 20,
        "consensus_p99_adjusted_close_return_diff": 0.001,
        "consensus_max_adjusted_close_return_diff": 0.01,
        "consensus_p99_adjusted_open_return_diff": 0.002,
        "consensus_max_adjusted_open_return_diff": 0.01,
        "consensus_max_annual_compounded_open_return_drift": 0.002,
        "consensus_max_full_period_compounded_open_return_drift": 0.002,
        "material_return_difference": 0.01,
        "corporate_action_window_sessions": 1,
    }


def test_yahoo_only_bundle_is_strategy_ready_but_not_professional(
    tmp_path: Path,
) -> None:
    manifest = build_etf_reference_bundle(
        contract_path=CONTRACT,
        output_root=tmp_path,
        primary_adapter=None,
        fallback_adapter=FakeAdapter("yfinance", _fallback_frames()),
    )

    assert manifest["strategy_data_ready"] is True
    assert manifest["professional_source_ready"] is False
    assert manifest["common_history_start"] == "2024-01-30"
    assert manifest["selected_providers"] == {
        "QQQ": "yfinance",
        "QQQI": "yfinance",
        "TQQQ": "yfinance",
    }
    qqqi = pd.read_csv(tmp_path / "canonical" / "QQQI.csv")
    assert qqqi["date"].min().startswith("2024-01-30")


def test_research_contract_never_uses_configured_tiingo_key(monkeypatch, tmp_path):
    monkeypatch.setenv("TIINGO_API_TOKEN", "configured_without_paid_entitlement")

    def forbidden(*args, **kwargs):
        raise AssertionError("Tiingo must not be constructed")

    monkeypatch.setattr("src.data.etf_reference_bundle.TiingoAdapter", forbidden)
    manifest = build_etf_reference_bundle(
        contract_path=RESEARCH_CONTRACT, output_root=tmp_path, end="2024-03-15",
        fallback_adapter=FakeAdapter("yfinance", _fallback_frames()),
    )
    assert manifest["strategy_data_ready"] is True
    assert manifest["professional_source_ready"] is False
    assert manifest["source_policy"] == "yahoo_research_v2"
    assert not any("tiingo" in path for path in manifest["files"])


def test_research_contract_rejects_physical_tiingo_remnants(tmp_path):
    path = tmp_path / "sources/tiingo/QQQ.csv"
    path.parent.mkdir(parents=True)
    path.write_text("old restricted data")
    import pytest

    with pytest.raises(Exception, match="forbidden Tiingo remnants"):
        build_etf_reference_bundle(contract_path=RESEARCH_CONTRACT, output_root=tmp_path, end="2026-10-14")


def test_real_qqq_replay_reaches_frozen_evaluation_with_bound_free_source(tmp_path, monkeypatch):
    import json
    from scripts.run_formal_strategy_refresh import _materialize_refresh_state
    from src.research import qqq_authoritative_replay as replay

    root = Path.cwd().resolve()
    package = tmp_path / "package.json"
    current = _materialize_refresh_state(root=root, formal_v2_root=root / "data/research/formal_model_runs", model_id=replay.QQQ_MODEL_ID, target=package)
    cutoff = current["evidence_cutoff"]
    days = len(pd.bdate_range("2024-01-30", cutoff))
    frames = {symbol: _bars(symbol, start="2024-01-30", periods=days) for symbol in ("QQQ", "QQQI", "TQQQ", "SGOV", "^VIX", "^VXN")}
    bundle = tmp_path / "bundle"
    build_etf_reference_bundle(contract_path=RESEARCH_CONTRACT, output_root=bundle, end=cutoff, fallback_adapter=FakeAdapter("yfinance", frames))
    # Materialize and verify the real six-symbol product, without external calls.
    fetch_governed_etf_strategy_bars(symbols=list(frames), start="2024-01-30", end=cutoff, bundle_dir=bundle, adapter=FakeAdapter("yfinance", frames))

    class FrozenEvaluationReached(Exception):
        pass

    def reached(*args, **kwargs):
        raise FrozenEvaluationReached

    monkeypatch.setattr(replay, "fetch_cnn_fear_greed", reached)
    with pytest.raises(FrozenEvaluationReached):
        replay.verify_qqq_authoritative_replay(root, package_path=package, bundle_dir=bundle)
    manifest_path = bundle / "bundle_manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["contract_sha256"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="exact frozen Yahoo research source"):
        replay.verify_qqq_authoritative_replay(root, package_path=package, bundle_dir=bundle)


def test_professional_bundle_retains_distributions_splits_and_hashes(
    tmp_path: Path,
) -> None:
    primary = _primary_frames()
    primary["QQQI"].loc[10, "cash_distribution"] = 0.60
    primary["TQQQ"].loc[12, "split_factor"] = 2.0
    manifest = build_etf_reference_bundle(
        contract_path=CONTRACT,
        output_root=tmp_path,
        primary_adapter=FakeAdapter("tiingo", primary),
        fallback_adapter=FakeAdapter("yfinance", _fallback_frames()),
    )

    assert manifest["strategy_data_ready"] is True
    assert manifest["professional_source_ready"] is True
    assert set(manifest["reconciliation_status"].values()) == {"consensus"}
    assert set(manifest["selected_providers"].values()) == {"tiingo"}
    actions = pd.read_csv(tmp_path / "corporate_actions.csv")
    qqqi_cash = actions.loc[
        actions["symbol"].eq("QQQI"), "cash_distribution"
    ].tolist()
    tqqq_split = actions.loc[
        actions["symbol"].eq("TQQQ"), "split_factor"
    ].tolist()
    assert qqqi_cash == pytest.approx([0.60])
    assert tqqq_split == pytest.approx([2.0])

    bars, coverage, loaded = load_etf_reference_bundle(tmp_path)
    assert sorted(bars) == ["QQQ", "QQQI", "TQQQ"]
    assert len(coverage) == 3
    assert loaded["professional_source_ready"] is True
    assert loaded["provider_health"]["tiingo"]["success_ratio"] == 1.0


def test_rate_limit_is_distinct_from_missing_data(tmp_path: Path) -> None:
    manifest = build_etf_reference_bundle(
        contract_path=CONTRACT,
        output_root=tmp_path,
        primary_adapter=RateLimitedAdapter(),
        fallback_adapter=FakeAdapter("yfinance", _fallback_frames()),
    )

    health = manifest["provider_health"]["tiingo"]
    assert health["successful_symbols"] == 0
    assert health["failed_symbols"] == 3
    assert health["error_class_counts"] == {"rate_limited": 3}
    assert health["rate_limited_symbols"] == ["QQQ", "QQQI", "TQQQ"]
    coverage = pd.read_csv(tmp_path / "coverage.csv")
    attempts = coverage["primary_attempt"].map(__import__("json").loads)
    assert {attempt["error_class"] for attempt in attempts} == {"rate_limited"}
    assert {attempt["status_code"] for attempt in attempts} == {429}
    assert manifest["strategy_data_ready"] is True
    assert manifest["professional_source_ready"] is False


def test_unexplained_provider_disagreement_quarantines_primary(
    tmp_path: Path,
) -> None:
    primary = _primary_frames()
    primary["QQQ"].loc[8, ["open", "high", "low", "close"]] = [
        800.0,
        810.0,
        790.0,
        805.0,
    ]
    manifest = build_etf_reference_bundle(
        contract_path=CONTRACT,
        output_root=tmp_path,
        primary_adapter=FakeAdapter("tiingo", primary),
        fallback_adapter=FakeAdapter("yfinance", _fallback_frames()),
    )

    assert manifest["strategy_data_ready"] is True
    assert manifest["professional_source_ready"] is False
    assert manifest["reconciliation_status"]["QQQ"] == "quarantine"
    assert manifest["selected_providers"]["QQQ"] == "yfinance"


def test_sparse_open_vendor_noise_passes_when_economic_drift_is_bounded() -> None:
    fallback = _bars("QQQ", start="2023-01-03", periods=520)
    primary = _bars(
        "QQQ",
        start="2023-01-03",
        periods=520,
        professional=True,
    )
    for index, multiplier in ((100, 1.006), (350, 0.994)):
        primary.loc[index, "open"] *= multiplier
        primary.loc[index, "high"] = max(
            primary.loc[index, "high"],
            primary.loc[index, "open"] * 1.001,
        )
        primary.loc[index, "low"] = min(
            primary.loc[index, "low"],
            primary.loc[index, "open"] * 0.999,
        )

    result = reconcile_adjusted_bars(
        primary,
        fallback,
        symbol="QQQ",
        settings=_reconciliation_settings(),
    )

    assert result["status"] == "consensus"
    assert result["close_consensus"] is True
    assert result["open_execution_consensus"] is True
    assert result["max_abs_open_return_diff"] < 0.01
    assert result["max_abs_annual_compounded_open_return_drift"] < 0.002


def test_small_daily_open_bias_is_quarantined_by_compounded_drift() -> None:
    fallback = _bars("QQQ", start="2024-01-02", periods=260)
    primary = _bars(
        "QQQ",
        start="2024-01-02",
        periods=260,
        professional=True,
    )
    drift = np.power(1.00002, np.arange(len(primary), dtype=float))
    primary["open"] *= drift
    primary["high"] = np.maximum(primary["high"], primary["open"] * 1.001)
    primary["low"] = np.minimum(primary["low"], primary["open"] * 0.999)

    result = reconcile_adjusted_bars(
        primary,
        fallback,
        symbol="QQQ",
        settings=_reconciliation_settings(),
    )

    assert result["p99_abs_open_return_diff"] < 0.002
    assert result["max_abs_open_return_diff"] < 0.01
    assert result["max_abs_annual_compounded_open_return_drift"] > 0.002
    assert result["status"] == "quarantine"
    assert result["open_execution_consensus"] is False


def test_bundle_loader_rejects_modified_canonical_file(tmp_path: Path) -> None:
    build_etf_reference_bundle(
        contract_path=CONTRACT,
        output_root=tmp_path,
        primary_adapter=None,
        fallback_adapter=FakeAdapter("yfinance", _fallback_frames()),
    )
    path = tmp_path / "canonical" / "QQQ.csv"
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(ETFReferenceBundleError, match="hash mismatch"):
        load_etf_reference_bundle(tmp_path)


def test_strategy_loader_seals_one_six_symbol_governed_product(
    tmp_path: Path,
) -> None:
    build_etf_reference_bundle(
        contract_path=CONTRACT,
        output_root=tmp_path,
        primary_adapter=None,
        fallback_adapter=FakeAdapter("yfinance", _fallback_frames()),
    )
    supplemental = FakeAdapter(
        "yfinance",
        {
            "SGOV": _bars("SGOV", start="2024-01-29"),
            "^VIX": _bars("^VIX", start="2024-01-29"),
            "^VXN": _bars("^VXN", start="2024-01-29"),
        },
    )
    bars, coverage, identity = fetch_governed_etf_strategy_bars(
        symbols=["QQQI", "QQQ", "TQQQ", "SGOV", "^VIX", "^VXN"],
        start="2024-01-30",
        bundle_dir=tmp_path,
        adapter=supplemental,
    )

    assert sorted(bars) == ["QQQ", "QQQI", "SGOV", "TQQQ", "^VIX", "^VXN"]
    assert identity["mode"] == "governed_strategy_data_bundle"
    assert identity["strategy_data_ready"] is True
    assert identity["roles"]["SGOV"] == "tradable"
    assert identity["roles"]["^VIX"] == "signal_reference"
    assert identity["roles"]["^VXN"] == "signal_reference"
    assert set(coverage["data_mode"]) == {"governed_strategy_data_bundle"}
    assert (tmp_path / "strategy_data" / "strategy_data_manifest.json").is_file()


def test_reconciliation_can_explain_action_window_difference() -> None:
    fallback = _bars("QQQI", start="2024-01-30", periods=25)
    primary = _bars("QQQI", start="2024-01-30", periods=25, professional=True)
    primary.loc[10, "cash_distribution"] = 0.60
    primary.loc[10, ["open", "high", "low", "close"]] *= 1.02
    result = reconcile_adjusted_bars(
        primary,
        fallback,
        symbol="QQQI",
        settings=_reconciliation_settings(),
    )
    assert result["status"] == "explainable_corporate_action_difference"


def test_twelve_data_is_last_fallback_after_tiingo_and_yahoo(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("TWELVE_DATA_API_TOKEN", raising=False)
    yahoo = FailingAdapter("yfinance", DataFetchError("yahoo unavailable"))
    manifest = build_etf_reference_bundle(
        contract_path=CONTRACT,
        output_root=tmp_path,
        primary_adapter=FakeAdapter("tiingo", _primary_frames()),
        fallback_adapter=yahoo,
        twelve_data_adapter=FakeAdapter("twelve_data", _fallback_frames()),
    )

    assert manifest["provider_order"] == ["tiingo", "yfinance", "twelve_data"]
    assert manifest["selected_providers"] == {
        "QQQ": "tiingo",
        "QQQI": "tiingo",
        "TQQQ": "tiingo",
    }
    assert manifest["strategy_data_ready"] is True
    assert manifest["professional_source_ready"] is False
    assert manifest["provider_contracts"]["twelve_data"]["independent_group"] == "twelve_data"
    coverage = pd.read_csv(tmp_path / "coverage.csv")
    attempts = coverage["provider_attempts"].map(json.loads)
    assert {record["twelve_data"]["ok"] for record in attempts} == {True}
    assert {record["yfinance"]["error_class"] for record in attempts} == {"data_fetch_error"}
    assert any("twelve_data" in path for path in manifest["files"])


def test_yahoo_research_chain_uses_twelve_data_only_when_yahoo_fails(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("TIINGO_API_TOKEN", raising=False)
    monkeypatch.delenv("TWELVE_DATA_API_TOKEN", raising=False)
    manifest = build_etf_reference_bundle(
        contract_path=RESEARCH_CONTRACT,
        output_root=tmp_path,
        end="2024-03-15",
        fallback_adapter=FailingAdapter("yfinance", DataFetchError("yahoo rate limited")),
        twelve_data_adapter=FakeAdapter("twelve_data", _fallback_frames()),
    )

    assert manifest["provider_order"] == ["yfinance", "twelve_data"]
    assert set(manifest["selected_providers"].values()) == {"twelve_data"}
    assert manifest["strategy_data_ready"] is True
    assert manifest["professional_source_ready"] is False
    assert not any("tiingo" in path for path in manifest["files"])


def test_twelve_data_is_not_called_when_primary_and_yahoo_succeed(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("TWELVE_DATA_API_TOKEN", raising=False)
    twelve = FailingAdapter("twelve_data", DataFetchError("must not be called"))
    manifest = build_etf_reference_bundle(
        contract_path=CONTRACT,
        output_root=tmp_path,
        primary_adapter=FakeAdapter("tiingo", _primary_frames()),
        fallback_adapter=FakeAdapter("yfinance", _fallback_frames()),
        twelve_data_adapter=twelve,
    )

    assert twelve.calls == 0
    assert manifest["provider_order"] == ["tiingo", "yfinance", "twelve_data"]
    assert set(manifest["selected_providers"].values()) == {"tiingo"}
    assert manifest["professional_source_ready"] is True


@pytest.mark.parametrize("available", [True, False])
def test_exact_research_replay_ignores_ambient_backup_without_substitution(
    tmp_path, monkeypatch, available
):
    monkeypatch.setenv("TWELVE_DATA_API_TOKEN", "fixture")

    def unexpected():
        pytest.fail("Exact Yahoo replay must not instantiate the backup provider")

    monkeypatch.setattr("src.data.etf_reference_bundle.TwelveDataAdapter", unexpected)
    yahoo = (
        FakeAdapter("yfinance", _fallback_frames()) if available
        else FailingAdapter("yfinance", DataFetchError("unavailable"))
    )
    result = build_etf_reference_bundle(
        contract_path=RESEARCH_CONTRACT, output_root=tmp_path,
        end="2024-03-15", fallback_adapter=yahoo, require_yahoo_only=True,
    )
    assert result["provider_order"] == ["yfinance"]
    assert result["strategy_data_ready"] is available
    assert result["professional_source_ready"] is False
    if available:
        assert set(result["selected_providers"].values()) == {"yfinance"}


def test_exact_yahoo_policy_rejects_professional_contract(tmp_path):
    with pytest.raises(ETFReferenceBundleError, match="Yahoo-only replay"):
        build_etf_reference_bundle(
            contract_path=CONTRACT, output_root=tmp_path, require_yahoo_only=True,
            primary_adapter=FakeAdapter("tiingo", _primary_frames()),
        )
