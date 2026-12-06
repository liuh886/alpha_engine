from __future__ import annotations

import json
import time
from pathlib import Path
from threading import Barrier, Lock

import pandas as pd
import requests
import yaml

from src.data import cn_selected_pool_event_sources as sources
from src.data.exact_frame_cache import write_exact_frame_snapshot
from src.data.fundamentals.event_store import FundamentalEvent
from src.data.provider_timeout import bounded_requests_timeout
from src.data.selected_pool_event_population import (
    publish_selected_pool_event_bundle,
    verify_selected_pool_event_bundle,
)


RETRIEVED = "2026-08-20T00:00:00+00:00"


def test_provider_lanes_overlap_but_symbols_remain_sequential(monkeypatch) -> None:
    symbols = ["000425", "600000"]
    barriers = {symbol: Barrier(3) for symbol in symbols}
    progress_order: list[str] = []
    statement_started: set[str] = set()
    lock = Lock()

    def enter_lane(symbol: str) -> None:
        if symbol == symbols[1]:
            assert progress_order == [symbols[0]]
        barriers[symbol].wait(timeout=2)

    class FinancialClient:
        def fetch_disclosures(self, *, symbol: str, **_kwargs):
            enter_lane(symbol)
            return pd.DataFrame()

        def fetch_statement(self, *, symbol: str, **_kwargs):
            with lock:
                first_statement = symbol not in statement_started
                statement_started.add(symbol)
            if first_statement:
                enter_lane(symbol)
            return pd.DataFrame()

    class ActionClient:
        def fetch_dividends(self, *, symbol: str):
            enter_lane(symbol)
            return pd.DataFrame()

    client = FinancialClient()
    monkeypatch.setattr(sources, "AsharePublicFinancialClient", lambda: client)
    monkeypatch.setattr(sources, "AsharePublicActionClient", lambda: ActionClient())

    result = sources.populate_cn_selected_pool_event_sources(
        symbols,
        {},
        RETRIEVED,
        start_date="2021-01-01",
        end_date="2026-07-31",
        progress=lambda message: progress_order.append(json.loads(message)["symbol"]),
    )

    assert progress_order == symbols
    assert result.source_reuse["execution"] == {
        "symbol_order": "selected_pool_order",
        "cross_symbol_concurrency": 1,
        "provider_lane_count": 3,
        "max_concurrency_per_provider": 1,
        "elapsed_ms": result.source_reuse["execution"]["elapsed_ms"],
    }
    assert all(result.fundamentals[symbol].status == "partial" for symbol in symbols)
    assert all(
        result.corporate_actions[symbol].status == "no_event_observed"
        for symbol in symbols
    )


def test_successful_lanes_are_reused_after_sibling_failure(monkeypatch, tmp_path: Path) -> None:
    class DisclosureClient:
        def fetch_disclosures(self, **_kwargs):
            return pd.DataFrame()

    class FailingStatementClient:
        def __init__(self):
            self.calls = 0

        def fetch_statement(self, **_kwargs):
            self.calls += 1
            if self.calls == 3:
                raise RuntimeError("statement lane failed")
            return pd.DataFrame()

    class ActionClient:
        def fetch_dividends(self, **_kwargs):
            return pd.DataFrame()

    first_clients = iter([DisclosureClient(), FailingStatementClient()])
    monkeypatch.setattr(
        sources,
        "AsharePublicFinancialClient",
        lambda: next(first_clients),
    )
    monkeypatch.setattr(sources, "AsharePublicActionClient", lambda: ActionClient())

    first = sources.populate_cn_selected_pool_event_sources(
        ["000425"],
        {},
        RETRIEVED,
        start_date="2021-01-01",
        end_date="2026-07-31",
        source_cache_root=tmp_path,
        progress=lambda _message: None,
    )

    assert first.fundamentals["000425"].status == "provider_missing"
    assert (tmp_path / "fundamentals/000425/cninfo/metadata.json").is_file()
    assert not (tmp_path / "fundamentals/000425/sina/metadata.json").exists()
    assert (tmp_path / "corporate_actions/000425/metadata.json").is_file()

    class NoDisclosureFetch:
        def fetch_disclosures(self, **_kwargs):
            raise AssertionError("CNINFO lane should be reused")

    class HealthyStatementClient:
        def fetch_statement(self, **_kwargs):
            return pd.DataFrame()

    class NoActionFetch:
        def fetch_dividends(self, **_kwargs):
            raise AssertionError("Eastmoney lane should be reused")

    second_clients = iter([NoDisclosureFetch(), HealthyStatementClient()])
    monkeypatch.setattr(
        sources,
        "AsharePublicFinancialClient",
        lambda: next(second_clients),
    )
    monkeypatch.setattr(sources, "AsharePublicActionClient", lambda: NoActionFetch())

    second = sources.populate_cn_selected_pool_event_sources(
        ["000425"],
        {},
        "2026-08-21T00:00:00+00:00",
        start_date="2021-01-01",
        end_date="2026-07-31",
        source_cache_root=tmp_path,
        progress=lambda _message: None,
    )

    lanes = second.source_reuse["provider_lanes"]
    assert lanes["cninfo_disclosures"]["exact_cutoff_reuse_count"] == 1
    assert lanes["sina_statements"]["source_fetch_count"] == 1
    assert lanes["eastmoney_dividends"]["exact_cutoff_reuse_count"] == 1
    assert second.source_reuse["fundamentals"]["mixed_source_reuse_count"] == 1
    assert second.fundamentals["000425"].status == "partial"


def test_legacy_combined_fundamental_cache_is_migrated_without_network(
    monkeypatch,
    tmp_path: Path,
) -> None:
    symbol = "000425"
    base_identity = {
        "market": "cn",
        "symbol": symbol,
        "exchange": "SZSE",
        "start": "2021-01-01",
        "cutoff": "2026-07-31",
    }
    empty = pd.DataFrame()
    write_exact_frame_snapshot(
        tmp_path / "fundamentals" / symbol,
        identity={
            **base_identity,
            "source_provider": "akshare_sina_financial_report_cninfo_time",
        },
        retrieved_at=RETRIEVED,
        frames={
            "disclosures": empty,
            "balance_sheet": empty,
            "income_statement": empty,
            "cash_flow_statement": empty,
        },
    )
    write_exact_frame_snapshot(
        tmp_path / "corporate_actions" / symbol,
        identity={**base_identity, "source_provider": "akshare_eastmoney_dividend"},
        retrieved_at=RETRIEVED,
        frames={"dividends": empty},
    )

    class NoFinancialFetch:
        def fetch_disclosures(self, **_kwargs):
            raise AssertionError("legacy CNINFO cache should be reused")

        def fetch_statement(self, **_kwargs):
            raise AssertionError("legacy Sina cache should be reused")

    class NoActionFetch:
        def fetch_dividends(self, **_kwargs):
            raise AssertionError("Eastmoney cache should be reused")

    monkeypatch.setattr(
        sources,
        "AsharePublicFinancialClient",
        lambda: NoFinancialFetch(),
    )
    monkeypatch.setattr(sources, "AsharePublicActionClient", lambda: NoActionFetch())

    result = sources.populate_cn_selected_pool_event_sources(
        [symbol],
        {},
        "2026-08-21T00:00:00+00:00",
        start_date="2021-01-01",
        end_date="2026-07-31",
        source_cache_root=tmp_path,
        progress=lambda _message: None,
    )

    lanes = result.source_reuse["provider_lanes"]
    assert lanes["cninfo_disclosures"]["legacy_exact_cutoff_reuse_count"] == 1
    assert lanes["sina_statements"]["legacy_exact_cutoff_reuse_count"] == 1
    assert lanes["eastmoney_dividends"]["exact_cutoff_reuse_count"] == 1
    assert (tmp_path / "fundamentals/000425/cninfo/metadata.json").is_file()
    assert (tmp_path / "fundamentals/000425/sina/metadata.json").is_file()


def test_cold_and_warm_fundamentals_are_byte_identical_and_progress_uses_stderr(
    monkeypatch,
    tmp_path: Path,
    capsys,
) -> None:
    class FinancialClient:
        def fetch_disclosures(self, **_kwargs):
            return pd.DataFrame()

        def fetch_statement(self, **_kwargs):
            return pd.DataFrame()

    class ActionClient:
        def fetch_dividends(self, **_kwargs):
            return pd.DataFrame()

    def events(*_args, symbol: str, exchange: str, retrieved_at: str, **_kwargs):
        return [
            FundamentalEvent(
                market="cn",
                symbol=symbol,
                exchange=exchange,
                entity_id=symbol,
                fiscal_period_end="2025-12-31",
                fiscal_year=2025,
                fiscal_period="FY",
                reported_at="2026-03-31",
                available_at="2026-03-31T00:00:00+00:00",
                filing_type="annual_report",
                source_provider="fixture",
                source_document_id="fixture-2025",
                source_endpoint="fixture://financials",
                field="revenue",
                value=1.0,
                unit="CNY",
                currency="CNY",
                is_quarterly=False,
                is_derived=False,
                derivation_rule="none",
                revision_sequence=0,
                supersedes_event_id="",
                retrieved_at=retrieved_at,
                source_hash="a" * 64,
                event_id="fixture-event-1",
            )
        ]

    monkeypatch.setattr(sources, "AsharePublicFinancialClient", lambda: FinancialClient())
    monkeypatch.setattr(sources, "AsharePublicActionClient", lambda: ActionClient())
    monkeypatch.setattr(sources, "cninfo_period_disclosures", lambda _frame: {})
    monkeypatch.setattr(sources, "sina_statement_to_events", events)

    cold = sources.populate_cn_selected_pool_event_sources(
        ["000425"],
        {},
        RETRIEVED,
        start_date="2021-01-01",
        end_date="2026-07-31",
        source_cache_root=tmp_path,
    )
    warm = sources.populate_cn_selected_pool_event_sources(
        ["000425"],
        {},
        "2026-08-21T00:00:00+00:00",
        start_date="2021-01-01",
        end_date="2026-07-31",
        source_cache_root=tmp_path,
    )

    assert [event.to_dict() for event in warm.fundamentals["000425"].events] == [
        event.to_dict() for event in cold.fundamentals["000425"].events
    ]
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "cn_selected_pool_symbol_complete" in captured.err


def test_workflow_restores_only_the_latest_rolling_cache_generation() -> None:
    workflow = yaml.safe_load(
        Path(".github/workflows/selected-pool-event-population-ci.yml").read_text(
            encoding="utf-8"
        )
    )
    steps = workflow["jobs"]["live-population"]["steps"]
    restore = next(
        step
        for step in steps
        if step.get("name") == "Restore exact-cutoff event source snapshots"
    )
    populate = next(
        step for step in steps if step.get("name") == "Populate public primary event stores"
    )

    assert restore["uses"] == "actions/cache/restore@v6"
    assert "matrix.market == 'cn'" in restore["if"]
    assert "run" not in restore
    assert "env" not in restore
    assert "selected-pool-events-cn-v2-generation-" in restore["with"]["key"]
    assert restore["with"]["key"].endswith("-${{ github.run_id }}")
    restore_keys = restore["with"]["restore-keys"].splitlines()
    assert len(restore_keys) == 1
    assert "selected-pool-events-cn-v2-generation-" in restore_keys[0]
    assert restore_keys[0].endswith("-")
    assert "${{ github.run_id }}" not in restore_keys[0]
    assert "selected-pool-events-cn-v2-${{ hashFiles(" not in restore["with"][
        "restore-keys"
    ]
    assert "selected-pool-events-cn-${{ hashFiles(" not in restore["with"][
        "restore-keys"
    ]
    assert "uses" not in populate
    assert "populate_selected_pool_events.py" in populate["run"]


def test_consecutive_cutoff_delta_reuses_sina_and_appends_only_new_disclosures(
    monkeypatch,
    tmp_path: Path,
) -> None:
    symbols = [f"0000{i:02d}" for i in range(1, 11)]
    new_disclosure_symbol = symbols[0]
    field_map = {"营业收入": {"field": "revenue", "unit": "CNY", "currency": "CNY"}}
    cninfo_ranges: list[tuple[str, str, str]] = []
    sina_calls: list[str] = []
    phase = {"step": "T1"}

    class FinancialClient:
        def fetch_disclosures(self, *, symbol: str, start_date: str, end_date: str):
            cninfo_ranges.append((symbol, start_date, end_date))
            if phase["step"] == "T1":
                return pd.DataFrame(
                    [
                        {
                            "公告标题": f"{symbol}2025年年度报告",
                            "公告时间": "2026-03-28",
                            "公告链接": f"https://www.cninfo.com.cn/{symbol}/2025fy",
                        }
                    ]
                )
            if symbol == new_disclosure_symbol:
                return pd.DataFrame(
                    [
                        {
                            "公告标题": f"{symbol}2026年半年度报告",
                            "公告时间": "2026-08-25",
                            "公告链接": f"https://www.cninfo.com.cn/{symbol}/2026q2",
                        }
                    ]
                )
            return pd.DataFrame()

        def fetch_statement(self, *, symbol: str, statement: str, **_kwargs):
            sina_calls.append(f"{symbol}:{statement}")
            if phase["step"] == "T1":
                if statement == "利润表":
                    return pd.DataFrame(
                        [{"报告日": "20251231", "类型": "合并期末", "营业收入": 100.0}]
                    )
                return pd.DataFrame(
                    [{"报告日": "20251231", "类型": "合并期末", "资产总计": 500.0}]
                )
            # Simulate upstream trying to alter sealed 20251231 row alongside new 20260630 row.
            if statement == "利润表":
                return pd.DataFrame(
                    [
                        {"报告日": "20251231", "类型": "合并期末", "营业收入": 999.0},
                        {"报告日": "20260630", "类型": "合并期末", "营业收入": 250.0},
                    ]
                )
            return pd.DataFrame(
                [
                    {"报告日": "20251231", "类型": "合并期末", "资产总计": 999.0},
                    {"报告日": "20260630", "类型": "合并期末", "资产总计": 600.0},
                ]
            )

    class ActionClient:
        def fetch_dividends(self, **_kwargs):
            return pd.DataFrame()

    client = FinancialClient()
    monkeypatch.setattr(sources, "AsharePublicFinancialClient", lambda: client)
    monkeypatch.setattr(sources, "AsharePublicActionClient", lambda: ActionClient())

    t1 = sources.populate_cn_selected_pool_event_sources(
        symbols,
        field_map,
        "2026-08-01T00:00:00+00:00",
        start_date="2021-01-01",
        end_date="2026-07-31",
        source_cache_root=tmp_path,
        progress=lambda _msg: None,
    )
    assert len(sina_calls) == 30
    assert all(len(t1.fundamentals[sym].events) == 1 for sym in symbols)
    assert t1.fundamentals[new_disclosure_symbol].events[0].value == 100.0

    # Advance cutoff T1 (2026-07-31) -> T2 (2026-08-31).
    phase["step"] = "T2"
    cninfo_ranges.clear()
    sina_calls.clear()

    t2 = sources.populate_cn_selected_pool_event_sources(
        symbols,
        field_map,
        "2026-09-01T00:00:00+00:00",
        start_date="2021-01-01",
        end_date="2026-08-31",
        source_cache_root=tmp_path,
        progress=lambda _msg: None,
    )

    # Every CNINFO call at T2 must query ONLY the delta window (2026-08-01 .. 2026-08-31).
    assert cninfo_ranges == [(sym, "20260801", "20260831") for sym in symbols]
    # 9 of 10 symbols had zero new disclosures -> 90% of Sina calls skipped!
    assert len(sina_calls) == 3
    assert all(call.startswith(f"{new_disclosure_symbol}:") for call in sina_calls)

    reuse = t2.source_reuse
    assert reuse["cache_reuse_summary"]["sina_calls_skipped_no_new_disclosure"] == 9
    assert reuse["provider_lanes"]["cninfo_disclosures"]["delta_hit_count"] == 10
    assert reuse["provider_lanes"]["cninfo_disclosures"]["prior_cutoffs"][new_disclosure_symbol] == "2026-07-31"
    assert reuse["provider_lanes"]["sina_statements"]["delta_reused_no_new_disclosure_count"] == 9
    assert reuse["provider_lanes"]["sina_statements"]["delta_hit_count"] == 10
    assert reuse["provider_lanes"]["sina_statements"]["modes"][new_disclosure_symbol] == "delta_hit"
    assert reuse["provider_lanes"]["sina_statements"]["modes"][symbols[1]] == "delta_reused_no_new_disclosure"

    # Sealed 2025-12-31 row remains 100.0 (NOT overwritten with 999.0), and 2026-06-30 (250.0) appended!
    updated_by_period = {
        event.fiscal_period_end: event.value
        for event in t2.fundamentals[new_disclosure_symbol].events
    }
    assert updated_by_period == {"2025-12-31": 100.0, "2026-06-30": 250.0}
    for unchanged_symbol in symbols[1:]:
        assert {
            event.fiscal_period_end: event.value
            for event in t2.fundamentals[unchanged_symbol].events
        } == {"2025-12-31": 100.0}


def test_corrupt_prior_cache_sha256_fails_closed_and_performs_clean_full_fetch(
    monkeypatch,
    tmp_path: Path,
) -> None:
    cninfo_calls: list[tuple[str, str]] = []
    sina_calls = {"count": 0}
    field_map = {"营业收入": {"field": "revenue", "unit": "CNY", "currency": "CNY"}}

    class FinancialClient:
        def fetch_disclosures(self, *, start_date: str, end_date: str, **_kwargs):
            cninfo_calls.append((start_date, end_date))
            return pd.DataFrame(
                [
                    {
                        "公告标题": "某公司2025年年度报告",
                        "公告时间": "2026-03-28",
                        "公告链接": "https://www.cninfo.com.cn/report/1",
                    }
                ]
            )

        def fetch_statement(self, *, statement: str, **_kwargs):
            sina_calls["count"] += 1
            if statement != "利润表":
                return pd.DataFrame()
            return pd.DataFrame(
                [{"报告日": "20251231", "类型": "合并期末", "营业收入": 123.0}]
            )

    class ActionClient:
        def fetch_dividends(self, **_kwargs):
            return pd.DataFrame()

    client = FinancialClient()
    monkeypatch.setattr(sources, "AsharePublicFinancialClient", lambda: client)
    monkeypatch.setattr(sources, "AsharePublicActionClient", lambda: ActionClient())

    sources.populate_cn_selected_pool_event_sources(
        ["000425"],
        field_map,
        "2026-08-01T00:00:00+00:00",
        start_date="2021-01-01",
        end_date="2026-07-31",
        source_cache_root=tmp_path,
        progress=lambda _msg: None,
    )
    # Tamper with prior cache payloads (breaking SHA256 digest).
    (tmp_path / "fundamentals/000425/cninfo/disclosures.json").write_text(
        "{\"tampered\": true}",
        encoding="utf-8",
    )
    (tmp_path / "fundamentals/000425/sina/income_statement.json").write_text(
        "{\"tampered\": true}",
        encoding="utf-8",
    )
    cninfo_calls.clear()
    sina_calls["count"] = 0

    recovered = sources.populate_cn_selected_pool_event_sources(
        ["000425"],
        field_map,
        "2026-08-02T00:00:00+00:00",
        start_date="2021-01-01",
        end_date="2026-08-01",
        source_cache_root=tmp_path,
        progress=lambda _msg: None,
    )
    assert cninfo_calls == [("20210101", "20260801")]
    assert sina_calls["count"] == 3
    assert recovered.source_reuse["provider_lanes"]["cninfo_disclosures"]["source_fetch_count"] == 1
    assert recovered.source_reuse["provider_lanes"]["sina_statements"]["source_fetch_count"] == 1
    assert recovered.fundamentals["000425"].status == "ready"
    assert recovered.fundamentals["000425"].events[0].value == 123.0


def test_hanging_symbol_301309_aborts_within_bounded_timeout_without_silent_drop(
    monkeypatch,
    tmp_path: Path,
) -> None:
    symbols = ["000425", "301309", "301666"]
    field_map = {"营业收入": {"field": "revenue", "unit": "CNY", "currency": "CNY"}}

    class FinancialClient:
        def fetch_disclosures(self, *, symbol: str, **_kwargs):
            return pd.DataFrame(
                [
                    {
                        "公告标题": f"{symbol}2025年年度报告",
                        "公告时间": "2026-03-28",
                        "公告链接": f"https://www.cninfo.com.cn/{symbol}/1",
                    }
                ]
            )

        def fetch_statement(self, *, symbol: str, statement: str, **_kwargs):
            if symbol == "301309":
                time.sleep(5.0)
            if statement != "利润表":
                return pd.DataFrame()
            return pd.DataFrame(
                [{"报告日": "20251231", "类型": "合并期末", "营业收入": 50.0}]
            )

    class ActionClient:
        def fetch_dividends(self, **_kwargs):
            return pd.DataFrame()

    client = FinancialClient()
    monkeypatch.setattr(sources, "AsharePublicFinancialClient", lambda: client)
    monkeypatch.setattr(sources, "AsharePublicActionClient", lambda: ActionClient())

    started = time.perf_counter()
    result = sources.populate_cn_selected_pool_event_sources(
        symbols,
        field_map,
        RETRIEVED,
        start_date="2021-01-01",
        end_date="2026-07-31",
        source_cache_root=tmp_path / "cache",
        per_symbol_timeout_seconds=0.15,
        request_timeout_seconds=0.15,
        progress=lambda _msg: None,
    )
    elapsed = time.perf_counter() - started

    # Must abort 301309 promptly without waiting for the 5.0s hang.
    assert elapsed < 2.0
    assert result.fundamentals["000425"].status == "ready"
    assert result.fundamentals["301666"].status == "ready"
    assert result.fundamentals["301309"].status == "provider_timeout"
    assert result.fundamentals["301309"].error is not None
    assert "sina_statements" in result.fundamentals["301309"].error
    assert result.corporate_actions["301309"].status == "no_event_observed"

    # Timed-out lane must NOT write a corrupt/partial cache entry.
    assert not (tmp_path / "cache/fundamentals/301309/sina/metadata.json").exists()
    assert (tmp_path / "cache/fundamentals/301309/cninfo/metadata.json").is_file()

    # Structured receipt in source_reuse and honest coverage in published bundle (zero silent drop).
    assert result.source_reuse["provider_lanes"]["sina_statements"]["provider_timeout_count"] == 1
    assert result.source_reuse["provider_lanes"]["sina_statements"]["timed_out_symbols"] == ["301309"]
    assert len(result.source_reuse["timed_out_symbols"]) == 1
    assert result.source_reuse["timed_out_symbols"][0]["symbol"] == "301309"
    assert result.source_reuse["timed_out_symbols"][0]["lane"] == "sina_statements"
    assert result.source_reuse["timed_out_symbols"][0]["status"] == "provider_timeout"

    bundle_root = tmp_path / "bundle"
    manifest = publish_selected_pool_event_bundle(
        market="cn",
        pool_id="fixture_cn_pool",
        symbols=symbols,
        fundamentals=result.fundamentals,
        corporate_actions=result.corporate_actions,
        evidence_cutoff="2026-07-31",
        output_root=bundle_root,
        source_reuse=result.source_reuse,
        evidence_class="contract_fixture",
    )
    assert manifest["expected_symbol_count"] == 3
    fundamental_component = json.loads(
        (bundle_root / "fundamentals/component_manifest.json").read_text(encoding="utf-8")
    )
    assert fundamental_component["missing_symbols"] == ["301309"]
    assert fundamental_component["details"]["timed_out_symbols"] == ["301309"]
    assert fundamental_component["details"]["status_counts"]["provider_timeout"] == 1
    assert fundamental_component["details"]["status_counts"]["ready"] == 2
    verify_selected_pool_event_bundle(
        bundle_root,
        expected_market="cn",
        expected_pool_id="fixture_cn_pool",
        expected_symbols=symbols,
        expected_cutoff="2026-07-31",
    )


def test_pit_guard_strictly_excludes_future_events_and_preserves_boundary_disclosure(
    monkeypatch,
    tmp_path: Path,
) -> None:
    field_map = {"营业收入": {"field": "revenue", "unit": "CNY", "currency": "CNY"}}
    phase = {"step": "T1"}

    class FinancialClient:
        def fetch_disclosures(self, **_kwargs):
            if phase["step"] == "T1":
                return pd.DataFrame(
                    [
                        {
                            "公告标题": "某公司2025年年度报告",
                            "公告时间": "2026-03-28",
                            "公告链接": "https://www.cninfo.com.cn/r/2025",
                        },
                        {
                            # Announced on T1 (2026-07-31) -> available_at = 2026-08-01 (> T1, <= T2).
                            "公告标题": "某公司2026年半年度报告",
                            "公告时间": "2026-07-31",
                            "公告链接": "https://www.cninfo.com.cn/r/2026q2",
                        },
                        {
                            # Future lookahead > T1 and > T2 -> strictly excluded!
                            "公告标题": "某公司2026年第三季度报告",
                            "公告时间": "2026-10-25",
                            "公告链接": "https://www.cninfo.com.cn/r/2026q3",
                        },
                    ]
                )
            return pd.DataFrame(
                [
                    {
                        "公告标题": "某公司2026年第三季度报告",
                        "公告时间": "2026-10-25",
                        "公告链接": "https://www.cninfo.com.cn/r/2026q3",
                    }
                ]
            )

        def fetch_statement(self, *, statement: str, **_kwargs):
            if statement != "利润表":
                return pd.DataFrame()
            return pd.DataFrame(
                [
                    {"报告日": "20251231", "类型": "合并期末", "营业收入": 100.0},
                    {"报告日": "20260630", "类型": "合并期末", "营业收入": 200.0},
                    {"报告日": "20260930", "类型": "合并期末", "营业收入": 300.0},
                ]
            )

    class ActionClient:
        def fetch_dividends(self, **_kwargs):
            return pd.DataFrame(
                [
                    {
                        "报告期": "2025-12-31",
                        "最新公告日期": "2026-05-20",
                        "除权除息日": "2026-05-28",
                        "现金分红-现金分红比例": 5.0,
                        "送转股份-送转总比例": 0.0,
                    },
                    {
                        # Future dividend > T1 and > T2 -> strictly excluded!
                        "报告期": "2026-06-30",
                        "最新公告日期": "2026-08-15",
                        "除权除息日": "2026-08-25",
                        "现金分红-现金分红比例": 3.0,
                        "送转股份-送转总比例": 0.0,
                    },
                ]
            )

    client = FinancialClient()
    monkeypatch.setattr(sources, "AsharePublicFinancialClient", lambda: client)
    monkeypatch.setattr(sources, "AsharePublicActionClient", lambda: ActionClient())

    t1 = sources.populate_cn_selected_pool_event_sources(
        ["000425"],
        field_map,
        "2026-08-01T00:00:00+00:00",
        start_date="2021-01-01",
        end_date="2026-07-31",
        source_cache_root=tmp_path,
        progress=lambda _msg: None,
    )
    assert [e.fiscal_period_end for e in t1.fundamentals["000425"].events] == ["2025-12-31"]
    assert [e.effective_date for e in t1.corporate_actions["000425"].events] == ["2026-05-28"]

    phase["step"] = "T2"
    t2 = sources.populate_cn_selected_pool_event_sources(
        ["000425"],
        field_map,
        "2026-08-02T00:00:00+00:00",
        start_date="2021-01-01",
        end_date="2026-08-01",
        source_cache_root=tmp_path,
        progress=lambda _msg: None,
    )
    # Boundary 2026-07-31 disclosure is now knowable at T2 (available_at=2026-08-01); 2026-10-25 stays excluded.
    assert sorted(e.fiscal_period_end for e in t2.fundamentals["000425"].events) == [
        "2025-12-31",
        "2026-06-30",
    ]
    assert [e.effective_date for e in t2.corporate_actions["000425"].events] == ["2026-05-28"]


def test_bounded_requests_timeout_injects_default_timeout(monkeypatch) -> None:
    seen_timeouts: list[object] = []

    def fake_send(self, request, **kwargs):
        seen_timeouts.append(kwargs.get("timeout"))
        response = requests.Response()
        response.status_code = 200
        response._content = b"{}"
        return response

    monkeypatch.setattr(requests.sessions.Session, "send", fake_send)

    with bounded_requests_timeout(12.5, connect_timeout_seconds=5.0):
        requests.get("https://example.invalid/test")
    requests.get("https://example.invalid/unbounded")

    assert seen_timeouts == [(5.0, 12.5), None]


def test_sina_lag_on_t1_boundary_disclosure_forces_t2_sina_fetch_and_emits_period(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """QA Probe 1a: CNINFO discloses 2026-06-30 on T1, Sina lags on T1 -> T2 MUST fetch Sina."""

    field_map = {"营业收入": {"field": "revenue", "unit": "CNY", "currency": "CNY"}}
    phase = {"step": "T1"}
    sina_calls: list[str] = []

    class FinancialClient:
        def fetch_disclosures(self, **_kwargs):
            if phase["step"] == "T1":
                return pd.DataFrame(
                    [
                        {
                            "公告标题": "某公司2025年年度报告",
                            "公告时间": "2026-03-28",
                            "公告链接": "https://www.cninfo.com.cn/r/2025",
                        },
                        {
                            # Boundary disclosure on T1 (available_at = 2026-08-01).
                            "公告标题": "某公司2026年半年度报告",
                            "公告时间": "2026-07-31",
                            "公告链接": "https://www.cninfo.com.cn/r/2026q2",
                        },
                    ]
                )
            # Zero new CNINFO disclosures in (2026-07-31, 2026-08-01].
            return pd.DataFrame()

        def fetch_statement(self, *, statement: str, **_kwargs):
            sina_calls.append(f"{phase['step']}:{statement}")
            if phase["step"] == "T1":
                # Sina lags by 1 day and does NOT have 20260630 yet at T1.
                if statement == "利润表":
                    return pd.DataFrame(
                        [{"报告日": "20251231", "类型": "合并期末", "营业收入": 100.0}]
                    )
                return pd.DataFrame(
                    [{"报告日": "20251231", "类型": "合并期末", "资产总计": 500.0}]
                )
            # On T2, Sina has ingested 20260630 (and tries to alter 20251231 -> must stay 100.0).
            if statement == "利润表":
                return pd.DataFrame(
                    [
                        {"报告日": "20251231", "类型": "合并期末", "营业收入": 999.0},
                        {"报告日": "20260630", "类型": "合并期末", "营业收入": 250.0},
                    ]
                )
            return pd.DataFrame(
                [
                    {"报告日": "20251231", "类型": "合并期末", "资产总计": 999.0},
                    {"报告日": "20260630", "类型": "合并期末", "资产总计": 600.0},
                ]
            )

    class ActionClient:
        def fetch_dividends(self, **_kwargs):
            return pd.DataFrame()

    client = FinancialClient()
    monkeypatch.setattr(sources, "AsharePublicFinancialClient", lambda: client)
    monkeypatch.setattr(sources, "AsharePublicActionClient", lambda: ActionClient())

    t1 = sources.populate_cn_selected_pool_event_sources(
        ["000425"],
        field_map,
        "2026-07-31T16:00:00+00:00",
        start_date="2021-01-01",
        end_date="2026-07-31",
        source_cache_root=tmp_path,
        progress=lambda _msg: None,
    )
    assert {e.fiscal_period_end: e.value for e in t1.fundamentals["000425"].events} == {
        "2025-12-31": 100.0
    }

    phase["step"] = "T2"
    sina_calls.clear()
    t2 = sources.populate_cn_selected_pool_event_sources(
        ["000425"],
        field_map,
        "2026-08-01T16:00:00+00:00",
        start_date="2021-01-01",
        end_date="2026-08-01",
        source_cache_root=tmp_path,
        progress=lambda _msg: None,
    )
    # T2 MUST fetch Sina (NOT skip!) because 2026-06-30 was missing from sina_prior.
    assert len(sina_calls) == 3
    assert t2.source_reuse["provider_lanes"]["sina_statements"]["modes"]["000425"] == "delta_hit"
    assert {e.fiscal_period_end: e.value for e in t2.fundamentals["000425"].events} == {
        "2025-12-31": 100.0,
        "2026-06-30": 250.0,
    }


def test_cninfo_summary_to_full_report_update_triggers_sina_refresh(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """QA Probe 1b: CNINFO summary at T1 superseded by full report at T2 triggers Sina refresh."""

    field_map = {"营业收入": {"field": "revenue", "unit": "CNY", "currency": "CNY"}}
    phase = {"step": "T1"}
    sina_calls: list[str] = []

    class FinancialClient:
        def fetch_disclosures(self, **_kwargs):
            if phase["step"] == "T1":
                return pd.DataFrame(
                    [
                        {
                            "公告标题": "某公司2026年半年度报告摘要",
                            "公告时间": "2026-07-28",
                            "公告链接": "https://www.cninfo.com.cn/r/2026q2-summary",
                        }
                    ]
                )
            return pd.DataFrame(
                [
                    {
                        "公告标题": "某公司2026年半年度报告",
                        "公告时间": "2026-08-01",
                        "公告链接": "https://www.cninfo.com.cn/r/2026q2-full",
                    }
                ]
            )

        def fetch_statement(self, *, statement: str, **_kwargs):
            sina_calls.append(f"{phase['step']}:{statement}")
            if statement == "利润表":
                return pd.DataFrame(
                    [{"报告日": "20260630", "类型": "合并期末", "营业收入": 250.0}]
                )
            return pd.DataFrame(
                [{"报告日": "20260630", "类型": "合并期末", "资产总计": 600.0}]
            )

    class ActionClient:
        def fetch_dividends(self, **_kwargs):
            return pd.DataFrame()

    client = FinancialClient()
    monkeypatch.setattr(sources, "AsharePublicFinancialClient", lambda: client)
    monkeypatch.setattr(sources, "AsharePublicActionClient", lambda: ActionClient())

    sources.populate_cn_selected_pool_event_sources(
        ["000425"],
        field_map,
        "2026-08-01T00:00:00+00:00",
        start_date="2021-01-01",
        end_date="2026-07-31",
        source_cache_root=tmp_path,
        progress=lambda _msg: None,
    )
    phase["step"] = "T2"
    sina_calls.clear()
    t2 = sources.populate_cn_selected_pool_event_sources(
        ["000425"],
        field_map,
        "2026-08-02T00:00:00+00:00",
        start_date="2021-01-01",
        end_date="2026-08-02",
        source_cache_root=tmp_path,
        progress=lambda _msg: None,
    )
    assert len(sina_calls) == 3
    assert t2.source_reuse["provider_lanes"]["sina_statements"]["modes"]["000425"] == "delta_hit"
    assert (
        t2.fundamentals["000425"].events[0].source_document_id
        == "https://www.cninfo.com.cn/r/2026q2-full"
    )


def test_phase2_sina_timeout_at_t2_recovers_on_t3_without_silent_drop(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """QA Probe 2: T2 Phase-2 Sina timeout leaves cutoff mismatch -> T3 fetches Sina & emits 2026-06-30."""

    field_map = {"营业收入": {"field": "revenue", "unit": "CNY", "currency": "CNY"}}
    phase = {"step": "T1"}
    sina_calls: list[str] = []

    class FinancialClient:
        def fetch_disclosures(self, **_kwargs):
            if phase["step"] == "T1":
                return pd.DataFrame(
                    [
                        {
                            "公告标题": "某公司2025年年度报告",
                            "公告时间": "2026-03-28",
                            "公告链接": "https://www.cninfo.com.cn/r/2025",
                        }
                    ]
                )
            if phase["step"] == "T2":
                return pd.DataFrame(
                    [
                        {
                            "公告标题": "某公司2026年半年度报告",
                            "公告时间": "2026-08-25",
                            "公告链接": "https://www.cninfo.com.cn/r/2026q2",
                        }
                    ]
                )
            # Zero new CNINFO disclosures in (2026-08-31, 2026-09-01].
            return pd.DataFrame()

        def fetch_statement(self, *, statement: str, **_kwargs):
            sina_calls.append(f"{phase['step']}:{statement}")
            if phase["step"] == "T2":
                time.sleep(3.0)
            if phase["step"] == "T1":
                if statement == "利润表":
                    return pd.DataFrame(
                        [{"报告日": "20251231", "类型": "合并期末", "营业收入": 100.0}]
                    )
                return pd.DataFrame(
                    [{"报告日": "20251231", "类型": "合并期末", "资产总计": 500.0}]
                )
            if statement == "利润表":
                return pd.DataFrame(
                    [
                        {"报告日": "20251231", "类型": "合并期末", "营业收入": 999.0},
                        {"报告日": "20260630", "类型": "合并期末", "营业收入": 250.0},
                    ]
                )
            return pd.DataFrame(
                [
                    {"报告日": "20251231", "类型": "合并期末", "资产总计": 999.0},
                    {"报告日": "20260630", "类型": "合并期末", "资产总计": 600.0},
                ]
            )

    class ActionClient:
        def fetch_dividends(self, **_kwargs):
            return pd.DataFrame()

    client = FinancialClient()
    monkeypatch.setattr(sources, "AsharePublicFinancialClient", lambda: client)
    monkeypatch.setattr(sources, "AsharePublicActionClient", lambda: ActionClient())

    # T1: complete baseline at 2026-07-31.
    t1 = sources.populate_cn_selected_pool_event_sources(
        ["000425"],
        field_map,
        "2026-08-01T00:00:00+00:00",
        start_date="2021-01-01",
        end_date="2026-07-31",
        source_cache_root=tmp_path,
        progress=lambda _msg: None,
    )
    assert t1.fundamentals["000425"].status == "ready"

    # T2: CNINFO writes 2026-08-31 (with 2026-06-30 disclosure), Phase-2 Sina times out -> Sina stays at 2026-07-31.
    phase["step"] = "T2"
    t2 = sources.populate_cn_selected_pool_event_sources(
        ["000425"],
        field_map,
        "2026-09-01T00:00:00+00:00",
        start_date="2021-01-01",
        end_date="2026-08-31",
        source_cache_root=tmp_path,
        per_symbol_timeout_seconds=0.15,
        request_timeout_seconds=0.15,
        progress=lambda _msg: None,
    )
    assert t2.fundamentals["000425"].status == "provider_timeout"
    cninfo_meta = json.loads(
        (tmp_path / "fundamentals/000425/cninfo/metadata.json").read_text(encoding="utf-8")
    )
    sina_meta = json.loads(
        (tmp_path / "fundamentals/000425/sina/metadata.json").read_text(encoding="utf-8")
    )
    assert cninfo_meta["identity"]["cutoff"] == "2026-08-31"
    assert sina_meta["identity"]["cutoff"] == "2026-07-31"

    # T3: cutoff mismatch (cninfo=2026-08-31 vs sina=2026-07-31) MUST fetch Sina and emit 2026-06-30!
    phase["step"] = "T3"
    sina_calls.clear()
    t3 = sources.populate_cn_selected_pool_event_sources(
        ["000425"],
        field_map,
        "2026-09-02T00:00:00+00:00",
        start_date="2021-01-01",
        end_date="2026-09-01",
        source_cache_root=tmp_path,
        progress=lambda _msg: None,
    )
    assert len(sina_calls) == 3
    assert t3.fundamentals["000425"].status == "ready"
    assert t3.source_reuse["provider_lanes"]["sina_statements"]["modes"]["000425"] == "delta_hit"
    assert {e.fiscal_period_end: e.value for e in t3.fundamentals["000425"].events} == {
        "2025-12-31": 100.0,
        "2026-06-30": 250.0,
    }


def test_request_timeout_seconds_forwarded_to_real_clients(monkeypatch) -> None:
    seen_timeouts: list[float] = []

    def fake_fetch_disclosures(self, **_kwargs):
        seen_timeouts.append(self.request_timeout_seconds)
        return pd.DataFrame()

    def fake_fetch_statement(self, **_kwargs):
        seen_timeouts.append(self.request_timeout_seconds)
        return pd.DataFrame()

    def fake_fetch_dividends(self, **_kwargs):
        seen_timeouts.append(self.request_timeout_seconds)
        return pd.DataFrame()

    monkeypatch.setattr(
        sources.AsharePublicFinancialClient,
        "fetch_disclosures",
        fake_fetch_disclosures,
    )
    monkeypatch.setattr(
        sources.AsharePublicFinancialClient,
        "fetch_statement",
        fake_fetch_statement,
    )
    monkeypatch.setattr(
        sources.AsharePublicActionClient,
        "fetch_dividends",
        fake_fetch_dividends,
    )

    sources.populate_cn_selected_pool_event_sources(
        ["000425"],
        {},
        RETRIEVED,
        start_date="2021-01-01",
        end_date="2026-07-31",
        per_symbol_timeout_seconds=60.0,
        request_timeout_seconds=35.0,
        progress=lambda _msg: None,
    )
    assert seen_timeouts == [35.0, 35.0, 35.0, 35.0, 35.0]


def test_bounded_requests_timeout_self_heals_after_session_request_monkeypatch(
    monkeypatch,
) -> None:
    seen_timeouts: list[object] = []

    def fake_send(self, request, **kwargs):
        seen_timeouts.append(kwargs.get("timeout"))
        response = requests.Response()
        response.status_code = 200
        response._content = b"{}"
        return response

    monkeypatch.setattr(requests.sessions.Session, "send", fake_send)

    with bounded_requests_timeout(12.5, connect_timeout_seconds=5.0):
        requests.get("https://example.invalid/before")

    # Simulate another test monkeypatching Session.request and later restoring it.
    saved = requests.sessions.Session.request
    requests.sessions.Session.request = lambda self, method, url, *a, **kw: fake_send(
        self, None, **kw
    )
    try:
        with bounded_requests_timeout(8.0, connect_timeout_seconds=4.0):
            requests.get("https://example.invalid/during")
    finally:
        requests.sessions.Session.request = saved

    assert seen_timeouts == [(5.0, 12.5), (4.0, 8.0)]
