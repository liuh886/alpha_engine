from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from scripts.diagnose_us_x1_3_calendar_anchor import diagnose
from src.artifacts.us_x1_3_preview import (
    MODEL_ID,
    USX13PreviewError,
    _forward_returns_on_sessions,
    _project_current_signal,
    _windows,
)
from src.artifacts.us_x1_3_anchor import (
    compare_calendars,
    compute_window_anchor,
    first_grid_divergence,
)
from src.research.market_session_clock import exchange_sessions


class _FakeRuntime:
    def __init__(self, dates: list[str]):
        self._dates = dates

    def calendar(self, start: str, end: str) -> list[pd.Timestamp]:
        return [
            pd.Timestamp(value)
            for value in self._dates
            if start <= value <= end
        ]


def _official(start: str = "2021-01-01", end: str = "2026-12-18") -> list[str]:
    return exchange_sessions("us", start, end)


def test_window_anchor_detects_extra_holiday_shifted_grid():
    official = _official()
    provider = sorted(set(official) | {"2026-07-03", "2026-09-07", "2026-11-26"})
    a = compute_window_anchor(
        provider,
        window_start="2026-07-01",
        window_end="2026-12-18",
        cutoff="2026-12-18",
        calendar_identity="provider",
    )
    b = compute_window_anchor(
        official,
        window_start="2026-07-01",
        window_end="2026-12-18",
        cutoff="2026-12-18",
        calendar_identity="XNYS",
    )
    assert a.last_realized_signal == "2026-12-02"
    assert a.next_due_signal == "2026-12-16"
    assert b.last_realized_signal == "2026-11-20"
    assert b.holding_end == "2026-12-07"
    assert b.next_due_signal == "2026-12-07"
    divergence = first_grid_divergence(a.grid_dates, b.grid_dates)
    assert divergence == {
        "index": 1,
        "left": "2026-07-15",
        "right": "2026-07-16",
        "common_prefix": ["2026-07-01"],
    }
    comparison = compare_calendars(provider, market="us")
    assert comparison["missing_provider_dates"] == []
    assert {"2026-07-03", "2026-09-07", "2026-11-26"}.issubset(
        set(comparison["extra_provider_dates"])
    )


def test_preview_windows_use_exchange_calendar_despite_holiday_rows():
    official = _official()
    provider = sorted(
        set(official)
        | {
            "2022-05-30",
            "2024-01-15",
            "2025-11-27",
            "2026-07-03",
            "2026-09-07",
            "2026-11-26",
        }
    )
    windows, dates = _windows(_FakeRuntime(provider), "2026-12-18")
    assert [window.label for window in windows] == [
        "2024H1",
        "2024H2",
        "2025H1",
        "2025H2",
        "2026H1",
        "2026H2",
    ]
    h2_grid = [value.date().isoformat() for value in dates["2026H2"][::10]]
    h1_grid = [value.date().isoformat() for value in dates["2026H1"][::10]]
    assert h2_grid[-1] == "2026-11-20"  # exchange calendar, not 2026-12-02
    assert h1_grid[-1] == "2026-06-11"
    assert h1_grid[:2] == ["2026-01-02", "2026-01-16"]


def test_preview_windows_fail_closed_when_provider_missing_official_session():
    official = _official()
    provider = [day for day in official if day != "2026-12-15"]
    with pytest.raises(USX13PreviewError, match="missing official XNYS sessions"):
        _windows(_FakeRuntime(provider), "2026-12-18")


def test_failing_run_forward_signal_is_accepted_after_calendar_alignment():
    official = _official()
    names = [f"S{i:02d}" for i in range(15)]
    weights = {name: 1.0 / 15.0 for name in names}
    sectors = {name: "Tech" for name in names}
    dates = ["2026-12-07", "2026-12-18"]
    idx = pd.MultiIndex.from_product([pd.to_datetime(dates), names], names=["datetime", "instrument"])
    panel = pd.DataFrame({"price": 100.0}, index=idx)
    canonical = {
        "model_version_id": MODEL_ID,
        "signal_date": "2026-12-07",
        "current_weights": weights,
        "target_weights": weights,
        "turnover_units": 0.0,
        "fingerprint": "f" * 64,
    }
    signal, positions, trades = _project_current_signal(
        canonical,
        expected_signal_date="2026-12-07",
        cutoff="2026-12-18",
        calendar=official,
        sectors=sectors,
        panel=panel,
    )
    assert signal["signal_date"] == "2026-12-07"
    assert len(positions) == len(trades) == 15
    # The old provider-calendar due date must still reject the same signal:
    # the fix aligns the grid, it does not loosen the bounds.
    with pytest.raises(USX13PreviewError, match="out of bounds"):
        _project_current_signal(
            canonical,
            expected_signal_date="2026-12-16",
            cutoff="2026-12-18",
            calendar=official,
            sectors=sectors,
            panel=panel,
        )


def test_calendar_diagnosis_reproduces_both_anchors_and_live_anchor(tmp_path: Path):
    official = _official()
    provider_dates = sorted(set(official) | {"2026-07-03", "2026-09-07", "2026-11-26"})
    provider_dir = tmp_path / "provider"
    (provider_dir / "calendars").mkdir(parents=True)
    (provider_dir / "calendars" / "day.txt").write_text("\n".join(provider_dates) + "\n", encoding="utf-8")
    (provider_dir / "provider_manifest.json").write_text(
        json.dumps({"calendar": {"last_day": "2026-12-18", "path": "calendars/day.txt"}}),
        encoding="utf-8",
    )

    formal_root = tmp_path / "formal"
    run_dir = formal_root / "us_ranker" / "us_x1_3" / "us_x1_3-through-2026_12_18"
    run_dir.mkdir(parents=True)
    (run_dir / "portfolio.json").write_text(
        json.dumps(
            {
                "positions": [
                    {"date": "2026-12-07", "instrument": "AAPL", "weight": 0.5},
                    {"date": "2026-12-07", "instrument": "MSFT", "weight": 0.5},
                ]
            }
        ),
        encoding="utf-8",
    )
    (run_dir / "manifest.json").write_text(
        json.dumps(
            {
                "model_version_id": "us_x1_3",
                "evidence_cutoff": "2026-12-18",
                "sections": [
                    {"section_id": "portfolio", "availability_status": "available", "path": "portfolio.json"}
                ],
            }
        ),
        encoding="utf-8",
    )
    (formal_root / "catalog.json").write_text(
        json.dumps(
            {
                "records": [
                    {
                        "model_version_id": "us_x1_3",
                        "manifest_path": "us_ranker/us_x1_3/us_x1_3-through-2026_12_18/manifest.json",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    payload = diagnose(
        provider_dir=provider_dir,
        cutoff="2026-12-18",
        formal_root=formal_root,
        ledger_dir=None,
    )
    provider_anchor = payload["preview_anchor_with_provider_calendar"]
    exchange_anchor = payload["preview_anchor_with_exchange_calendar"]
    assert provider_anchor["last_realized_signal"] == "2026-12-02"
    assert provider_anchor["next_due_signal"] == "2026-12-16"
    assert exchange_anchor["last_realized_signal"] == "2026-11-20"
    assert exchange_anchor["holding_end"] == "2026-12-07"
    assert exchange_anchor["next_due_signal"] == "2026-12-07"
    assert payload["first_grid_divergence"]["left"] == "2026-07-15"
    assert payload["first_grid_divergence"]["right"] == "2026-07-16"
    assert payload["extra_provider_dates_in_window"] == [
        "2026-07-03",
        "2026-09-07",
        "2026-11-26",
    ]
    bounds = payload["forward_signal_bounds_check"]
    assert bounds["accepted_under_provider_calendar"] is False
    assert bounds["accepted_under_exchange_calendar"] is True
    live = payload["live_current_target_anchor"]
    assert live["anchor"] == "2026-12-07"
    assert live["weight_source"] == "formal_portfolio_latest_signal"
    assert live["next_due_within_cutoff"] is None  # 2026-12-21 is after the cutoff
    assert live["next_due_extrapolated"] == "2026-12-21"


def test_forward_returns_ignore_vix_holiday_rows_in_provider_calendar():
    """2024-01-15 (MLK) and 2025-02-17 (Presidents' Day) must not shift 10d returns."""

    official = exchange_sessions("us", "2024-01-01", "2025-02-28")
    holidays = ["2024-01-15", "2025-02-17"]
    provider = sorted(set(official) | set(holidays))

    closes: dict[tuple[pd.Timestamp, str], float] = {}
    for index, day in enumerate(official):
        closes[(pd.Timestamp(day), "QQQ")] = 100.0 + index
    # Distinct jumps on the exact 10th XNYS endpoints vs shifted 9th/holiday bars
    closes[(pd.Timestamp("2024-01-02"), "QQQ")] = 100.0
    closes[(pd.Timestamp("2024-01-16"), "QQQ")] = 110.0  # 9th XNYS session
    closes[(pd.Timestamp("2024-01-17"), "QQQ")] = 120.0  # 10th XNYS session
    closes[(pd.Timestamp("2025-02-03"), "QQQ")] = 200.0
    closes[(pd.Timestamp("2025-02-18"), "QQQ")] = 220.0  # 10th XNYS session
    for holiday in holidays:
        closes[(pd.Timestamp(holiday), "QQQ")] = float("nan")

    class _CloseRuntime:
        def features(self, symbols, expressions, start, end):
            assert expressions == ["$close"]
            rows = [
                (pd.Timestamp(day), sym, closes[(pd.Timestamp(day), sym)])
                for day in provider
                if start <= day <= end
                for sym in symbols
            ]
            idx = pd.MultiIndex.from_tuples(
                [(d, s) for d, s, _ in rows], names=["datetime", "instrument"]
            )
            return pd.DataFrame({"$close": [v for _, _, v in rows]}, index=idx)

    result = _forward_returns_on_sessions(
        _CloseRuntime(),
        ["QQQ"],
        start="2024-01-01",
        end="2025-02-28",
        sessions=official,
        horizon=10,
    )
    assert result.loc[(pd.Timestamp("2024-01-02"), "QQQ"), "return"] == pytest.approx(0.20)
    assert result.loc[(pd.Timestamp("2025-02-03"), "QQQ"), "return"] == pytest.approx(0.10)
    assert pd.Timestamp("2025-02-17") not in result.index.get_level_values("datetime")
