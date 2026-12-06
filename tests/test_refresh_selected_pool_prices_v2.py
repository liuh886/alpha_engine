from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.data.refresh_selected_pool_prices_v2 import (
    COMPARISON_REFERENCE_AUXILIARIES,
    FORMAL_MARKET_AUXILIARIES,
    MANIFEST_RELATIVE_PATH,
    _decorate_manifest,
    build_hardened_router,
    refresh_selected_pool_prices_v2,
)
from src.data.selected_pool_price_publication import (
    PUBLICATION_MANIFEST_NAME,
    load_selected_pool_price_publication_manifest,
)
from tests.selected_pool_price_fixtures import selected_pool_price_source


def test_hardened_cn_router_uses_independent_sources_before_yahoo(monkeypatch):
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    router = build_hardened_router("cn")
    assert router.providers_for_market("cn") == [
        "tencent_qfq_history",
        "akshare_sina",
        "akshare",
        "baostock",
        "efinance",
        "yfinance",
        "akshare_sina_fund",
    ]


def test_selected_pool_router_does_not_circuit_break_across_symbols(monkeypatch):
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    router = build_hardened_router("cn")
    assert router.provider_health_snapshot() == {
        "failure_threshold": None,
        "source_family_failures": {},
        "open_source_families": [],
    }


def test_cn_readiness_cannot_select_quarantined_yahoo_for_candidates_or_benchmark(monkeypatch):
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    router = build_hardened_router("cn")
    for symbol in ("300017", "600519", "000300"):
        assert "yfinance" not in router.providers_for_request("cn", symbol)
    assert router.providers_for_request("cn", "300017")[0] == "tencent_qfq_history"
    assert router.providers_for_request("cn", "000300")[0] == "akshare"
    for symbol in FORMAL_MARKET_AUXILIARIES["cn"]:
        chain = router.providers_for_request("cn", symbol)
        # The governed Yahoo formal-auxiliary fallback stays reachable and is
        # considered before the raw Sina last resort.
        assert "yfinance" in chain
        assert chain[-1] == "akshare_sina_fund"
        assert chain.index("yfinance") < chain.index("akshare_sina_fund")


def test_formal_refresh_bounds_provider_process_without_threads_or_global_patches():
    workflow = Path(".github/workflows/formal-backtest-refresh.yml").read_text(
        encoding="utf-8"
    )

    assert "timeout --signal=TERM --kill-after=30s 30m" in workflow
    assert "refresh_selected_pool_prices_v2.py" in workflow


def test_hardened_cn_router_enables_tushare_only_with_token(monkeypatch):
    monkeypatch.setenv("TUSHARE_TOKEN", "test-token")
    router = build_hardened_router("cn")
    assert router.providers_for_market("cn") == [
        "tencent_qfq_history",
        "tushare",
        "akshare_sina",
        "akshare",
        "baostock",
        "efinance",
        "yfinance",
        "akshare_sina_fund",
    ]


def test_hardened_us_router_reserves_tiingo_for_professional_etf_bundle(monkeypatch):
    monkeypatch.setenv("TIINGO_API_TOKEN", "test-token")
    monkeypatch.delenv("APCA_API_KEY_ID", raising=False)
    monkeypatch.delenv("APCA_API_SECRET_KEY", raising=False)
    router = build_hardened_router("us")
    assert router.providers_for_market("us") == ["yfinance", "stooq"]
    assert "tiingo" not in router.providers_for_market("us")
    assert router.providers_for_request("us", "VIX") == ["cboe_public"]
    assert router.providers_for_request("us", "SPX") == ["yfinance"]
    assert router.providers_for_request("us", "^VXN") == ["yfinance"]


def test_hardened_us_router_enables_alpaca_sip_only_with_both_credentials(monkeypatch):
    monkeypatch.setenv("APCA_API_KEY_ID", "key-id")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "secret-key")
    router = build_hardened_router("us")
    assert router.providers_for_market("us") == ["yfinance", "alpaca_sip", "stooq"]
    assert router.providers_for_request("us", "VIX") == ["cboe_public"]
    assert router.providers_for_request("us", "SPX") == ["yfinance"]
    assert router.providers_for_request("us", "^VXN") == ["yfinance"]


def test_formal_auxiliary_universe_preserves_legacy_tygo_without_substitution():
    assert "TYGO" in FORMAL_MARKET_AUXILIARIES["us"]
    assert "TIGO" not in FORMAL_MARKET_AUXILIARIES["us"]
    assert set(FORMAL_MARKET_AUXILIARIES["us"]) == {"QQQI", "TQQQ", "SGOV", "TYGO"}
    assert FORMAL_MARKET_AUXILIARIES["cn"] == (
        "515180",
        "002156",
        "002281",
        "300274",
        "601939",
        "688183",
    )


def test_manifest_declares_only_materialized_comparison_references(
    tmp_path: Path,
) -> None:
    path = tmp_path / "manifest.json"
    payload = selected_pool_price_source("us")
    path.write_text(json.dumps(payload), encoding="utf-8")

    decorated = _decorate_manifest(path, build_hardened_router("us"))

    assert decorated["auxiliary_symbols"] == []
    assert decorated["comparison_reference_symbols"] == []


def test_manifest_moves_materialized_comparison_reference_to_its_own_role(
    tmp_path: Path,
) -> None:
    path = tmp_path / "manifest.json"
    payload = selected_pool_price_source("us")
    comparison_symbol = COMPARISON_REFERENCE_AUXILIARIES["us"][0]
    payload["auxiliary_symbols"] = ["SGOV", comparison_symbol]
    path.write_text(json.dumps(payload), encoding="utf-8")

    decorated = _decorate_manifest(path, build_hardened_router("us"))

    assert decorated["auxiliary_symbols"] == ["SGOV"]
    assert decorated["comparison_reference_symbols"] == [comparison_symbol]


def test_manifest_does_not_count_two_eastmoney_transports_as_independent(
    tmp_path: Path,
    monkeypatch,
):
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    path = tmp_path / "manifest.json"
    path.write_text(
        json.dumps(
            {
                "market": "cn",
                "status": "selected_pool_price_refresh_ready",
                "records": [
                    {
                        "symbol": "000001",
                        "action": "fetched_full_refresh",
                        "provider": "akshare",
                        "attempts": [
                            {
                                "provider": "akshare",
                                "ok": True,
                                "provider_symbol": "000001",
                            }
                        ],
                    }
                ],
                "failures": [],
            }
        ),
        encoding="utf-8",
    )
    payload = _decorate_manifest(path, build_hardened_router("cn"))
    assert payload["provider_architecture"]["independent_provider_order"] == [
        "tencent_qfq_history",
        "akshare_sina",
        "akshare",
        "baostock",
        "yfinance",
    ]
    assert payload["promotion_eligible"] is True
    attempt = payload["records"][0]["attempts"][0]
    assert attempt["provider_contract"]["source_family"] == "eastmoney"


def test_cn_yahoo_only_source_is_quarantined(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    path = tmp_path / "manifest.json"
    path.write_text(
        json.dumps(
            {
                "market": "cn",
                "status": "selected_pool_price_refresh_ready",
                "records": [
                    {
                        "symbol": "000063",
                        "action": "fetched_full_refresh",
                        "provider": "yfinance",
                        "attempts": [],
                    }
                ],
                "failures": [],
            }
        ),
        encoding="utf-8",
    )
    payload = _decorate_manifest(path, build_hardened_router("cn"))
    assert payload["promotion_eligible"] is False
    assert payload["quarantined_symbols"] == ["000063"]
    assert payload["formal_auxiliary_fallback_symbols"] == []
    assert payload["promotion_blocker"] == "CN symbols rely on Yahoo-only adjusted data"


@pytest.mark.parametrize(
    "action",
    ["fetched_full_refresh", "fetched_incremental_update", "fetched_replacement"],
)
def test_cn_formal_auxiliary_allows_proven_last_resort_yahoo_fallback(
    tmp_path: Path,
    monkeypatch,
    action: str,
):
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    path = tmp_path / "manifest.json"
    path.write_text(
        json.dumps(
            {
                "market": "cn",
                "status": "selected_pool_price_refresh_ready",
                "records": [
                    {
                        "symbol": "515180",
                        "action": action,
                        "provider": "yfinance",
                        "attempts": [
                            {"provider": "akshare_sina", "ok": False},
                            {"provider": "akshare", "ok": False},
                            {"provider": "akshare_sina_fund", "ok": False},
                            {"provider": "baostock", "ok": False},
                            {"provider": "efinance", "ok": False},
                            {"provider": "tencent_qfq_history", "ok": False},
                            {
                                "provider": "yfinance",
                                "ok": True,
                                "provider_symbol": "515180.SS",
                            },
                        ],
                    }
                ],
                "failures": [],
            }
        ),
        encoding="utf-8",
    )
    payload = _decorate_manifest(path, build_hardened_router("cn"))
    record = payload["records"][0]
    assert payload["promotion_eligible"] is True
    assert payload["quarantined_symbols"] == []
    assert payload["formal_auxiliary_fallback_symbols"] == ["515180"]
    assert payload["promotion_blocker"] is None
    assert record["promotion_status"] == "formal_auxiliary_governed_yahoo_fallback"


def test_cn_formal_auxiliary_does_not_bypass_missing_preferred_attempts(
    tmp_path: Path,
    monkeypatch,
):
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    path = tmp_path / "manifest.json"
    path.write_text(
        json.dumps(
            {
                "market": "cn",
                "status": "selected_pool_price_refresh_ready",
                "records": [
                    {
                        "symbol": "515180",
                        "action": "fetched_full_refresh",
                        "provider": "yfinance",
                        "attempts": [
                            {"provider": "akshare_sina", "ok": False},
                            {"provider": "akshare", "ok": False},
                            {
                                "provider": "yfinance",
                                "ok": True,
                                "provider_symbol": "515180.SS",
                            },
                        ],
                    }
                ],
                "failures": [],
            }
        ),
        encoding="utf-8",
    )
    payload = _decorate_manifest(path, build_hardened_router("cn"))
    assert payload["promotion_eligible"] is False
    assert payload["quarantined_symbols"] == ["515180"]
    assert payload["formal_auxiliary_fallback_symbols"] == []


def test_stale_selected_pool_symbols_block_promotion(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    path = tmp_path / "manifest.json"
    path.write_text(
        json.dumps(
            {
                "market": "us",
                "status": "selected_pool_price_refresh_ready",
                "cutoff": "2026-08-19",
                "stale_symbols": ["FIX"],
                "records": [
                    {
                        "symbol": "FIX",
                        "action": "retained_stale_source",
                        "provider": "yfinance",
                        "attempts": [],
                    }
                ],
                "failures": [],
            }
        ),
        encoding="utf-8",
    )
    payload = _decorate_manifest(path, build_hardened_router("us"))
    assert payload["promotion_eligible"] is False
    assert payload["unresolved_stale_symbols"] == ["FIX"]
    assert payload["promotion_blocker"] == (
        "stale selected-pool sources without an explicit lifecycle declaration"
    )


def test_terminal_listing_stale_symbol_does_not_block_promotion(
    tmp_path: Path,
    monkeypatch,
):
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    path = tmp_path / "manifest.json"
    path.write_text(
        json.dumps(
            {
                "market": "us",
                "status": "selected_pool_price_refresh_ready",
                "cutoff": "2026-08-19",
                "stale_symbols": ["EA"],
                "records": [
                    {
                        "symbol": "EA",
                        "action": "retained_stale_source",
                        "provider": "yfinance",
                        "attempts": [],
                    }
                ],
                "failures": [],
            }
        ),
        encoding="utf-8",
    )
    payload = _decorate_manifest(path, build_hardened_router("us"))
    assert payload["lifecycle_declared_terminal_symbols"] == ["EA"]
    assert payload["unresolved_stale_symbols"] == []
    assert payload["promotion_eligible"] is True
    assert payload["promotion_blocker"] is None
    assert payload["terminal_listing_evidence"]["EA"]["terminal_date"] == "2026-08-04"


def test_governed_terminal_history_is_explicitly_promotable(
    tmp_path: Path,
    monkeypatch,
):
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    path = tmp_path / "manifest.json"
    path.write_text(
        json.dumps(
            {
                "market": "us",
                "status": "selected_pool_price_refresh_ready",
                "cutoff": "2026-08-19",
                "stale_symbols": ["EA"],
                "records": [
                    {
                        "symbol": "EA",
                        "action": "retained_governed_terminal_history",
                        "last_date": "2026-08-04",
                        "attempts": [],
                    }
                ],
                "failures": [],
            }
        ),
        encoding="utf-8",
    )

    payload = _decorate_manifest(path, build_hardened_router("us"))

    assert payload["promotion_eligible"] is True
    assert payload["terminal_history_symbols"] == ["EA"]
    assert payload["records"][0]["promotion_status"] == "governed_terminal_history"


def test_mixed_terminal_and_unresolved_stale_symbols_remain_blocked(
    tmp_path: Path,
    monkeypatch,
):
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    path = tmp_path / "manifest.json"
    path.write_text(
        json.dumps(
            {
                "market": "us",
                "status": "selected_pool_price_refresh_ready",
                "cutoff": "2026-08-19",
                "stale_symbols": ["EA", "FIX"],
                "records": [
                    {
                        "symbol": "EA",
                        "action": "retained_stale_source",
                        "provider": "yfinance",
                        "attempts": [],
                    }
                ],
                "failures": [],
            }
        ),
        encoding="utf-8",
    )
    payload = _decorate_manifest(path, build_hardened_router("us"))
    assert payload["lifecycle_declared_terminal_symbols"] == ["EA"]
    assert payload["unresolved_stale_symbols"] == ["FIX"]
    assert payload["promotion_eligible"] is False


def test_current_selected_pool_remains_promotable_without_stale(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    path = tmp_path / "manifest.json"
    path.write_text(
        json.dumps(
            {
                "market": "us",
                "status": "selected_pool_price_refresh_ready",
                "stale_symbols": [],
                "records": [
                    {
                        "symbol": "AAPL",
                        "action": "fetched_incremental_update",
                        "provider": "yfinance",
                        "attempts": [],
                    }
                ],
                "failures": [],
            }
        ),
        encoding="utf-8",
    )
    payload = _decorate_manifest(path, build_hardened_router("us"))
    assert payload["promotion_eligible"] is True
    assert payload["unresolved_stale_symbols"] == []
    assert payload["promotion_blocker"] is None


def test_successful_refresh_writes_stable_publication_manifest(
    tmp_path: Path, monkeypatch
) -> None:
    source_payload = selected_pool_price_source("cn")

    def fake_refresh(**kwargs):
        destination = Path(kwargs["output_root"])
        manifest_path = destination / "artifacts" / MANIFEST_RELATIVE_PATH.name
        manifest_path.parent.mkdir(parents=True)
        manifest_path.write_text(json.dumps(source_payload), encoding="utf-8")
        return source_payload

    monkeypatch.setattr(
        "scripts.data.refresh_selected_pool_prices_v2.refresh_selected_pool_prices",
        fake_refresh,
    )
    output = tmp_path / "provider-cn"
    result = refresh_selected_pool_prices_v2(
        root=Path.cwd(),
        market="cn",
        source_csv_dir=tmp_path / "unused",
        output_root=output,
        start="2021-01-01",
        cutoff="2026-08-21",
        router=build_hardened_router("cn"),
    )

    publication = load_selected_pool_price_publication_manifest(
        output / "artifacts" / PUBLICATION_MANIFEST_NAME
    )
    assert result["records"][-1]["attempts"][0]["error"]
    assert "attempts" not in publication["records"][-1]
    assert "action" not in publication["records"][-1]


def test_repair_only_us_refresh_publishes_without_unrequested_comparison_reference(
    tmp_path: Path, monkeypatch
) -> None:
    source_payload = selected_pool_price_source("us")
    source_payload.update(
        {
            "all_sources_current": True,
            "candidate_count": 1,
            "candidate_symbols": ["AAA"],
            "lifecycle_declared_terminal_symbols": [],
            "records": source_payload["records"][:1],
            "stale_symbols": [],
            "target_count": 1,
            "targets": ["AAA"],
            "terminal_history_symbols": [],
            "terminal_listing_evidence": {},
        }
    )

    def fake_refresh(**kwargs):
        destination = Path(kwargs["output_root"])
        manifest_path = destination / "artifacts" / MANIFEST_RELATIVE_PATH.name
        manifest_path.parent.mkdir(parents=True)
        manifest_path.write_text(json.dumps(source_payload), encoding="utf-8")
        return source_payload

    monkeypatch.setattr(
        "scripts.data.refresh_selected_pool_prices_v2.refresh_selected_pool_prices",
        fake_refresh,
    )
    output = tmp_path / "provider-us"

    result = refresh_selected_pool_prices_v2(
        root=Path.cwd(),
        market="us",
        source_csv_dir=tmp_path / "unused",
        output_root=output,
        start="2021-01-01",
        cutoff="2026-08-21",
        router=build_hardened_router("us"),
    )

    publication = load_selected_pool_price_publication_manifest(
        output / "artifacts" / PUBLICATION_MANIFEST_NAME
    )
    assert result["comparison_reference_symbols"] == []
    assert publication["comparison_reference_symbols"] == []
    assert {record["symbol"] for record in publication["records"]} == {"AAA"}


def test_failed_refresh_removes_stale_publication_manifest(
    tmp_path: Path, monkeypatch
) -> None:
    output = tmp_path / "provider-cn"
    publication_path = output / "artifacts" / PUBLICATION_MANIFEST_NAME
    publication_path.parent.mkdir(parents=True)
    publication_path.write_text("stale", encoding="utf-8")

    def failed_refresh(**kwargs):
        raise RuntimeError("refresh failed")

    monkeypatch.setattr(
        "scripts.data.refresh_selected_pool_prices_v2.refresh_selected_pool_prices",
        failed_refresh,
    )
    with pytest.raises(RuntimeError, match="refresh failed"):
        refresh_selected_pool_prices_v2(
            root=Path.cwd(),
            market="cn",
            source_csv_dir=tmp_path / "unused",
            output_root=output,
            start="2021-01-01",
            cutoff="2026-08-21",
            router=build_hardened_router("cn"),
        )

    assert not publication_path.exists()


@pytest.mark.parametrize("case", ["complete", "failed_full", "tail_only", "missing_cutoff", "preferred"])
def test_formal_yahoo_auxiliary_fetches_real_full_history_without_broad_refresh(tmp_path, monkeypatch, case):
    import pandas as pd
    from test_refresh_selected_pool_prices import _prepare_contract, _frame, _write_csv
    from src.data.adapters.base import FetchResult
    from src.data.router import RouterAttempt, RouterResponse

    _prepare_contract(tmp_path, monkeypatch)
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    source = tmp_path / "seed"
    for symbol in ("000001", "000002", "000300", "515180"):
        _write_csv(source / f"{symbol}.csv", _frame(9.0))
    original = (source / "515180.csv").read_bytes()
    router = build_hardened_router("cn")
    calls = []

    def fetch(*, symbol, market, start, end, **kwargs):
        calls.append((symbol, start, end))
        auxiliary = symbol == "515180" and case != "preferred"
        provider = "yfinance" if auxiliary else "akshare"
        provider_symbol = "515180.SS" if auxiliary else symbol
        is_full = start == "2021-01-01"
        dates = ("2021-01-04", "2021-01-05", "2021-01-06") if is_full else ("2021-01-05", "2021-01-06")
        if auxiliary and is_full and case == "tail_only":
            dates = ("2021-01-05", "2021-01-06")
        if auxiliary and is_full and case == "missing_cutoff":
            dates = ("2021-01-04", "2021-01-05")
        success = not (auxiliary and is_full and case == "failed_full")
        frame = _frame(2.0, dates=dates)
        attempts = ([RouterAttempt(provider=name, ok=False, provider_symbol=symbol, error="synthetic unavailable")
                    for name in router.providers_for_request(market, symbol) if name != "yfinance"] if auxiliary else [])
        attempts.append(RouterAttempt(provider=provider, ok=success, provider_symbol=provider_symbol,
                                      rows=len(frame) if success else 0))
        result = FetchResult(provider=provider, symbol=symbol, market=market, start=start, end=end,
                             df=frame, provider_symbol=provider_symbol) if success else None
        return RouterResponse(result=result, attempts=attempts)

    monkeypatch.setattr(router, "fetch_daily_bars", fetch)
    output = tmp_path / "provider"
    arguments = dict(root=tmp_path, market="cn", source_csv_dir=source, output_root=output,
                     start="2021-01-01", cutoff="2021-01-06", max_rounds=1,
                     auxiliary_symbols=["515180"], router=router)
    if case in {"tail_only", "missing_cutoff", "failed_full"}:
        with pytest.raises((ValueError, RuntimeError)):
            refresh_selected_pool_prices_v2(**arguments)
        assert not (output / "artifacts" / PUBLICATION_MANIFEST_NAME).exists()
    else:
        result = refresh_selected_pool_prices_v2(**arguments)
        record = next(record for record in result["records"] if record["symbol"] == "515180")
        assert record["action"] == ("fetched_incremental_update" if case == "preferred" else "fetched_full_refresh")
        publication = load_selected_pool_price_publication_manifest(output / "artifacts" / PUBLICATION_MANIFEST_NAME)
        assert publication["formal_auxiliary_fallback_symbols"] == ([] if case == "preferred" else ["515180"])
        materialized = pd.read_csv(output / "data" / "csv_source" / "515180.csv")
        # Full source vintage replaces all factors; an incremental seed+tail cannot pass.
        assert materialized["factor"].tolist() == ([9.0, 2.0, 2.0] if case == "preferred" else [2.0, 2.0, 2.0])
    assert (source / "515180.csv").read_bytes() == original
    assert all(start == "2021-01-05" for symbol, start, _ in calls if symbol != "515180")
    auxiliary_calls = [start for symbol, start, _ in calls if symbol == "515180"]
    assert auxiliary_calls == (["2021-01-05"] if case == "preferred" else ["2021-01-05", "2021-01-01"])


def test_full_history_fallback_cannot_target_a_selected_candidate(tmp_path, monkeypatch):
    from test_refresh_selected_pool_prices import _prepare_contract
    from scripts.data.refresh_selected_pool_prices import refresh_selected_pool_prices
    _prepare_contract(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="scoped to requested auxiliaries"):
        refresh_selected_pool_prices(root=tmp_path, market="cn", source_csv_dir=tmp_path / "unused",
            output_root=tmp_path / "out", start="2021-01-01", cutoff="2021-01-06",
            full_history_fallback_symbols=("000001",))


def test_cn_auxiliary_515180_materializes_from_fund_etf_fixture(
    tmp_path: Path, monkeypatch
) -> None:
    import sys
    from types import SimpleNamespace

    import pandas as pd

    from src.data.adapters.akshare_adapter import AkShareAdapter
    from src.data.router import MarketDataRouter
    from test_refresh_selected_pool_prices import _prepare_contract

    _prepare_contract(tmp_path, monkeypatch)
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)

    def eastmoney_frame(closes: tuple[float, ...]) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "日期": ["2021-01-04", "2021-01-05", "2021-01-06"],
                "开盘": [value - 0.01 for value in closes],
                "收盘": list(closes),
                "最高": [value + 0.02 for value in closes],
                "最低": [value - 0.02 for value in closes],
                "成交量": [1000.0, 1100.0, 1200.0],
                "成交额": [100000.0, 110000.0, 120000.0],
            }
        )

    index_frame = pd.DataFrame(
        {
            "date": ["2021-01-04", "2021-01-05", "2021-01-06"],
            "open": [5200.0, 5210.0, 5220.0],
            "high": [5210.0, 5220.0, 5230.0],
            "low": [5190.0, 5200.0, 5210.0],
            "close": [5205.0, 5215.0, 5225.0],
            "volume": [100.0, 110.0, 120.0],
        }
    )

    calls: list[tuple[str, str]] = []

    def stock_zh_a_hist(**kwargs: object) -> pd.DataFrame:
        calls.append(("stock", str(kwargs["symbol"])))
        return eastmoney_frame((10.0, 10.5, 11.0))

    def fund_etf_hist_em(**kwargs: object) -> pd.DataFrame:
        calls.append(("fund", str(kwargs["symbol"])))
        return eastmoney_frame((1.340, 1.352, 1.373))

    def stock_zh_index_daily(*, symbol: str) -> pd.DataFrame:
        calls.append(("index", symbol))
        return index_frame

    monkeypatch.setitem(
        sys.modules,
        "akshare",
        SimpleNamespace(
            stock_zh_a_hist=stock_zh_a_hist,
            fund_etf_hist_em=fund_etf_hist_em,
            stock_zh_index_daily=stock_zh_index_daily,
        ),
    )

    router = MarketDataRouter(
        adapters=[AkShareAdapter()],
        policy={"cn": ["akshare"]},
    )
    output = tmp_path / "provider"

    result = refresh_selected_pool_prices_v2(
        root=tmp_path,
        market="cn",
        source_csv_dir=tmp_path / "unused",
        output_root=output,
        start="2021-01-01",
        cutoff="2021-01-06",
        max_rounds=1,
        full_refresh=True,
        auxiliary_symbols=["515180"],
        router=router,
    )

    record = next(record for record in result["records"] if record["symbol"] == "515180")
    assert record["action"] == "fetched_full_refresh"
    assert record["provider"] == "akshare"

    assert ("fund", "515180") in calls
    assert ("stock", "515180") not in calls
    assert {symbol for kind, symbol in calls if kind == "stock"} == {"000001", "000002"}

    materialized = pd.read_csv(output / "data" / "csv_source" / "515180.csv")
    assert materialized["date"].tolist() == ["2021-01-04", "2021-01-05", "2021-01-06"]
    assert materialized["close"].tolist() == [1.340, 1.352, 1.373]
    # The fund endpoint retains provider lots on the governed CN ETF basis.
    assert materialized["volume"].tolist() == [1000.0, 1100.0, 1200.0]
    assert materialized["amount"].tolist() == [100000.0, 110000.0, 120000.0]
    assert materialized["factor"].eq(1.0).all()


class _SyntheticBaoStockAdapter:
    """Synthetic working provider for non-515180 symbols in fallback tests."""

    name = "baostock"

    def fetch_daily_bars(self, req):
        import pandas as pd

        from src.data.adapters.base import FetchResult
        from test_refresh_selected_pool_prices import _frame

        frame = _frame(2.0, dates=("2021-01-05", "2021-01-06"))
        frame["date"] = pd.to_datetime(frame["date"])
        return FetchResult(
            provider="baostock",
            symbol=req.symbol,
            market=req.market,
            start=req.start,
            end=req.end,
            df=frame,
            provider_symbol=req.symbol,
        )


def _install_515180_fallback_akshare(
    monkeypatch,
    *,
    fund_error: Exception,
    sina_frame,
    fund_calls: list[dict[str, object]] | None = None,
    sina_calls: list[str] | None = None,
) -> None:
    import sys
    from types import SimpleNamespace

    import pandas as pd

    calls = fund_calls if fund_calls is not None else []
    sina = sina_calls if sina_calls is not None else []

    def fund_etf_hist_em(**kwargs: object) -> pd.DataFrame:
        calls.append(kwargs)
        raise fund_error

    def fund_etf_hist_sina(*, symbol: str) -> pd.DataFrame:
        sina.append(symbol)
        return sina_frame

    monkeypatch.setitem(
        sys.modules,
        "akshare",
        SimpleNamespace(
            fund_etf_hist_em=fund_etf_hist_em,
            fund_etf_hist_sina=fund_etf_hist_sina,
            stock_zh_a_hist=lambda **_: pd.DataFrame(),
            stock_zh_index_daily=lambda **_: pd.DataFrame(),
        ),
    )


def _no_delay_retry(max_attempts: int = 3):
    from src.data.provider_retry import RetryPolicy

    return RetryPolicy(
        max_attempts=max_attempts,
        base_delay_seconds=0.0,
        max_delay_seconds=0.0,
        max_honored_retry_after_seconds=30.0,
        jitter_ratio=0.0,
    )


def test_cn_515180_retry_exhaustion_falls_back_to_sina_with_normalized_lot_volume(
    tmp_path: Path, monkeypatch
) -> None:
    import datetime as dt

    import pandas as pd

    from src.data.adapters.akshare_adapter import AkShareAdapter
    from src.data.adapters.akshare_sina_fund_adapter import AkShareSinaFundAdapter
    from src.data.router import MarketDataRouter
    from test_refresh_selected_pool_prices import _prepare_contract, _write_csv

    _prepare_contract(tmp_path, monkeypatch)
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)

    source = tmp_path / "seed"
    from test_refresh_selected_pool_prices import _frame

    # The pool and benchmark are stale and refreshed by the synthetic provider
    # so every required symbol reaches the cutoff.
    for symbol in ("000001", "000002", "000300"):
        _write_csv(source / f"{symbol}.csv", _frame())
    # Governed 515180 seed: provider-reported lots and synthetic amount.
    _write_csv(
        source / "515180.csv",
        pd.DataFrame(
            {
                "date": ["2021-01-04", "2021-01-05"],
                "open": [1.330, 1.342],
                "high": [1.350, 1.362],
                "low": [1.320, 1.332],
                "close": [1.340, 1.352],
                "volume": [1000.0, 1100.0],
                "amount": [1340.0, 1487.2],
                "factor": [1.0, 1.0],
            }
        ),
    )

    fund_calls: list[dict[str, object]] = []
    sina_calls: list[str] = []
    _install_515180_fallback_akshare(
        monkeypatch,
        fund_error=ConnectionResetError("Remote end closed connection without response"),
        sina_frame=pd.DataFrame(
            {
                "date": [dt.date(2021, 1, 5), dt.date(2021, 1, 6)],
                "open": [1.342, 1.360],
                "high": [1.362, 1.380],
                "low": [1.332, 1.350],
                "close": [1.352, 1.373],
                "volume": [110000.0, 120000.0],
                "amount": [148720.0, 164760.0],
                "postVol": [0.0, 0.0],
                "postAmt": [0.0, 0.0],
            }
        ),
        fund_calls=fund_calls,
        sina_calls=sina_calls,
    )

    router = MarketDataRouter(
        adapters=[
            _SyntheticBaoStockAdapter(),
            AkShareAdapter(fund_retry_policy=_no_delay_retry(3)),
            AkShareSinaFundAdapter(min_interval_seconds=0.0),
        ],
        policy={
            "cn": ["baostock", "akshare", "akshare_sina_fund"],
            "cn:515180": ["akshare", "akshare_sina_fund"],
        },
    )
    output = tmp_path / "provider"

    result = refresh_selected_pool_prices_v2(
        root=tmp_path,
        market="cn",
        source_csv_dir=source,
        output_root=output,
        start="2021-01-01",
        cutoff="2021-01-06",
        max_rounds=1,
        auxiliary_symbols=["515180"],
        router=router,
    )

    assert result["status"] == "selected_pool_price_refresh_ready"
    assert result["promotion_eligible"] is True
    assert result["unresolved_stale_symbols"] == []
    # The Eastmoney fund endpoint is retried three times before the fallback.
    assert len(fund_calls) == 3
    record = next(record for record in result["records"] if record["symbol"] == "515180")
    akshare_attempt = next(
        attempt for attempt in record["attempts"] if attempt["provider"] == "akshare"
    )
    assert "after 3 attempt(s) (exhausted)" in akshare_attempt["error"]
    assert sina_calls == ["sh515180"]

    assert record["action"] == "fetched_incremental_update"
    assert record["provider"] == "akshare_sina_fund"
    assert record["provider_symbol"] == "sh515180"
    provenance = record["source_provenance"]
    assert provenance["provider"] == "akshare_sina_fund"
    assert provenance["price_basis"] == "provider_reported_raw"
    assert (
        provenance["volume_basis"]
        == "lots_normalized_from_sina_shares_100_to_1"
    )
    assert provenance["amount_basis"] == "CNY_vendor_reported"
    assert provenance["research_only"] is True
    assert provenance["trade_ready"] is False

    publication = load_selected_pool_price_publication_manifest(
        output / "artifacts" / PUBLICATION_MANIFEST_NAME
    )
    assert publication["selected_providers"]["515180"] == "akshare_sina_fund"
    published_record = next(
        row for row in publication["records"] if row["symbol"] == "515180"
    )
    assert published_record["source_provenance"]["volume_basis"] == (
        "lots_normalized_from_sina_shares_100_to_1"
    )
    assert published_record["source_provenance"]["amount_basis"] == (
        "CNY_vendor_reported"
    )

    materialized = pd.read_csv(output / "data" / "csv_source" / "515180.csv")
    assert materialized["date"].tolist() == ["2021-01-04", "2021-01-05", "2021-01-06"]
    assert materialized["close"].tolist() == [1.340, 1.352, 1.373]
    # The governed overlap is preserved exactly; only the new session is appended.
    # Sina reported shares are divided by 100 onto the governed lot basis.
    assert materialized["volume"].iloc[:2].tolist() == [1000.0, 1100.0]
    assert materialized["volume"].iloc[2] == pytest.approx(1200.0)
    assert materialized["amount"].iloc[:2].tolist() == [1340.0, 1487.2]
    assert materialized["amount"].iloc[2] == pytest.approx(164760.0)


def test_cn_515180_sina_fallback_cannot_replace_governed_history(
    tmp_path: Path, monkeypatch
) -> None:
    import pandas as pd

    from src.data.adapters.akshare_adapter import AkShareAdapter
    from src.data.adapters.akshare_sina_fund_adapter import AkShareSinaFundAdapter
    from src.data.router import MarketDataRouter
    from test_refresh_selected_pool_prices import _frame, _prepare_contract, _write_csv

    _prepare_contract(tmp_path, monkeypatch)
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)

    source = tmp_path / "seed"
    for symbol in ("000001", "000002", "000300", "515180"):
        _write_csv(source / f"{symbol}.csv", _frame())

    _install_515180_fallback_akshare(
        monkeypatch,
        fund_error=ConnectionResetError("closed"),
        sina_frame=pd.DataFrame(
            {
                "date": ["2021-01-04", "2021-01-05"],
                "open": [1.0, 1.1],
                "high": [1.2, 1.3],
                "low": [0.9, 1.0],
                "close": [1.1, 1.2],
                "volume": [1000.0, 1100.0],
                "amount": [1100.0, 1320.0],
                "postVol": [0.0, 0.0],
                "postAmt": [0.0, 0.0],
            }
        ),
    )

    router = MarketDataRouter(
        adapters=[
            _SyntheticBaoStockAdapter(),
            AkShareAdapter(fund_retry_policy=_no_delay_retry(1)),
            AkShareSinaFundAdapter(min_interval_seconds=0.0),
        ],
        policy={
            "cn": ["baostock", "akshare", "akshare_sina_fund"],
            "cn:515180": ["akshare", "akshare_sina_fund"],
        },
    )
    output = tmp_path / "provider"

    with pytest.raises(RuntimeError, match="selected-pool refresh failed for symbols"):
        refresh_selected_pool_prices_v2(
            root=tmp_path,
            market="cn",
            source_csv_dir=source,
            output_root=output,
            start="2021-01-01",
            cutoff="2021-01-06",
            max_rounds=1,
            full_refresh=True,
            auxiliary_symbols=["515180"],
            router=router,
        )
    manifest = json.loads((output / MANIFEST_RELATIVE_PATH).read_text(encoding="utf-8"))
    failure = next(row for row in manifest["failures"] if row["symbol"] == "515180")
    assert "raw-price incremental tail fallback" in failure["error"]
    assert not (output / "artifacts" / PUBLICATION_MANIFEST_NAME).exists()

