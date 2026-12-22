from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from scripts import build_factor_results_daily as daily
from src.factor_api.contracts import load_allowlist
from src.factor_api.freshness import MarketSchedule
from src.factor_api.store import FactorSnapshotStore, FileSystemBackend
from src.factors.ohlcv_results import FactorComputationBlocked, build_synthetic_factor_result

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST = ROOT / "configs/factor_api/publication_allowlist.json"
SCHEDULE = ROOT / "configs/factor_api/market_schedule.json"
FIXTURE = ROOT / "tests/fixtures/factor_api/synthetic_ret5d_us_pool.json"
FIXTURE_VOLUME = ROOT / "tests/fixtures/factor_api/synthetic_volatility_volume_us_pool.json"
FACTOR_VOLATILITY = "ohlcv.volatility.std_ret_20d"
FACTOR_VOLUME = "ohlcv.liquidity.volume_vs_ma_20d"
POOL = "us_selected_equities_v2"


def _entry(factor_id: str = "ohlcv.momentum.ret_5d") -> dict:
    return next(row for row in load_allowlist(ALLOWLIST)["entries"] if row["factor_id"] == factor_id)


def test_select_target_session_respects_delay_deadline_early_close_and_weekend():
    schedule = MarketSchedule.from_file(SCHEDULE)
    entry = _entry()
    def utc(y: int, m: int, d: int, h: int, mi: int = 0) -> datetime:
        return datetime(y, m, d, h, mi, tzinfo=timezone.utc)
    # 2026-11-27 is an early close (18:00 UTC); data available +90m = 19:30 UTC.
    assert daily.select_target_session(schedule=schedule, entry=entry, now_utc=utc(2026, 11, 27, 19, 29)) == "2026-11-25"
    assert daily.select_target_session(schedule=schedule, entry=entry, now_utc=utc(2026, 11, 27, 19, 30)) == "2026-11-27"
    # Weekend resolves to Friday's session.
    assert daily.select_target_session(schedule=schedule, entry=entry, now_utc=utc(2026, 12, 19, 12)) == "2026-12-18"
    assert daily.select_target_session(schedule=schedule, entry=entry, now_utc=utc(2026, 12, 20, 23)) == "2026-12-18"
    # Monday 2026-12-21 regular close 21:00 UTC; available 22:30 UTC.
    assert daily.select_target_session(schedule=schedule, entry=entry, now_utc=utc(2026, 12, 21, 22, 29)) == "2026-12-18"
    assert daily.select_target_session(schedule=schedule, entry=entry, now_utc=utc(2026, 12, 21, 22, 30)) == "2026-12-21"


def test_daily_batch_is_independent_per_factor_and_records_failure(tmp_path: Path, monkeypatch):
    store = FactorSnapshotStore(FileSystemBackend(tmp_path / "store"))
    allowlist = load_allowlist(ALLOWLIST)
    schedule = MarketSchedule.from_file(SCHEDULE)
    now = datetime(2026, 12, 21, 23, 20, tzinfo=timezone.utc)

    def fake_governed(*, root, factor_id, factor_version, pool_id, market, as_of):
        if factor_id == "ohlcv.momentum.ret_5d":
            raise FactorComputationBlocked(["research_slice_blocked:DATA_MISSING_FOR_DATE_RANGE:AAPL"])
        fixture = FIXTURE_VOLUME if factor_id in (FACTOR_VOLATILITY, FACTOR_VOLUME) else FIXTURE
        result = build_synthetic_factor_result(
            root=ROOT, factor_id=factor_id, factor_version=factor_version,
            pool_id=pool_id, market=market, fixture_path=fixture,
        )
        assert result["as_of"] == as_of == "2026-12-21"
        return result

    monkeypatch.setattr(daily, "build_governed_factor_result", fake_governed)
    results = daily.run_daily(
        root=ROOT, allowlist=allowlist, schedule=schedule, store=store, now_utc=now
    )
    by_factor = {row["factor_id"]: row for row in results}
    assert by_factor["ohlcv.momentum.ret_5d"]["status"] == "blocked"
    assert by_factor["ohlcv.momentum.ret_5d"]["reasons"] == [
        "research_slice_blocked:DATA_MISSING_FOR_DATE_RANGE:AAPL"
    ]
    assert store.backend.exists(by_factor["ohlcv.momentum.ret_5d"]["failure_receipt_key"])
    assert store.read_pointer("ohlcv.momentum.ret_5d", "1.0", POOL) is None
    for published_factor in ("ohlcv.momentum.ret_3d", FACTOR_VOLATILITY, FACTOR_VOLUME):
        assert by_factor[published_factor]["status"] == "published"
        assert by_factor[published_factor]["as_of"] == "2026-12-21"
        pointer = store.read_pointer(published_factor, "1.0", POOL)
        assert pointer is not None and pointer["as_of"] == "2026-12-21"
    # Re-running is idempotent for all published factors and reuses the same snapshots.
    second = daily.run_daily(
        root=ROOT, allowlist=allowlist, schedule=schedule, store=store, now_utc=now
    )
    for published_factor in ("ohlcv.momentum.ret_3d", FACTOR_VOLATILITY, FACTOR_VOLUME):
        published_again = next(row for row in second if row["factor_id"] == published_factor)
        assert published_again["status"] == "already_published"
        assert published_again["snapshot_id"] == by_factor[published_factor]["snapshot_id"]


def test_daily_batch_before_first_available_session_records_failures(tmp_path: Path, monkeypatch):
    store = FactorSnapshotStore(FileSystemBackend(tmp_path / "store"))
    schedule = MarketSchedule.from_file(SCHEDULE)
    results = daily.run_daily(
        root=ROOT,
        allowlist=load_allowlist(ALLOWLIST),
        schedule=schedule,
        store=store,
        now_utc=datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc),
    )
    assert all(row["status"] == "blocked" for row in results)
    assert all(row["reasons"] == ["no_data_available_session_yet"] for row in results)
    assert all(store.backend.exists(row["failure_receipt_key"]) for row in results)
    for factor in (
        "ohlcv.momentum.ret_5d",
        "ohlcv.momentum.ret_3d",
        FACTOR_VOLATILITY,
        FACTOR_VOLUME,
    ):
        assert store.read_pointer(factor, "1.0", POOL) is None
