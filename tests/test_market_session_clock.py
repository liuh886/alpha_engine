from __future__ import annotations

from datetime import datetime, timezone

import pytest

from src.research.market_session_clock import (
    MarketSessionClockError,
    completed_market_date,
    exchange_sessions,
)


def test_us_in_progress_session_is_excluded() -> None:
    assert completed_market_date(
        "us",
        "2026-08-13",
        now_utc=datetime(2026, 8, 13, 17, 30, tzinfo=timezone.utc),
    ) == "2026-08-12"


def test_us_session_is_admitted_after_regular_close() -> None:
    assert completed_market_date(
        "us",
        "2026-08-13",
        now_utc=datetime(2026, 8, 13, 20, 1, tzinfo=timezone.utc),
    ) == "2026-08-13"


def test_cn_in_progress_session_is_excluded() -> None:
    assert completed_market_date(
        "cn",
        "2026-08-13",
        now_utc=datetime(2026, 8, 13, 6, 30, tzinfo=timezone.utc),
    ) == "2026-08-12"


def test_cn_session_is_admitted_after_regular_close() -> None:
    assert completed_market_date(
        "cn",
        "2026-08-13",
        now_utc=datetime(2026, 8, 13, 7, 1, tzinfo=timezone.utc),
    ) == "2026-08-13"


def test_us_weekend_resolves_to_previous_weekday() -> None:
    assert completed_market_date(
        "us",
        "2026-08-23",
        now_utc=datetime(2026, 8, 23, 21, 0, tzinfo=timezone.utc),
    ) == "2026-08-21"


def test_cn_weekend_resolves_to_previous_weekday() -> None:
    assert completed_market_date(
        "cn",
        "2026-08-22",
        now_utc=datetime(2026, 8, 23, 1, 0, tzinfo=timezone.utc),
    ) == "2026-08-21"


def test_weekend_requested_as_of_is_excluded_even_after_weekend() -> None:
    assert completed_market_date(
        "us",
        "2026-08-22",
        now_utc=datetime(2026, 8, 24, 22, 0, tzinfo=timezone.utc),
    ) == "2026-08-21"


def test_cn_national_day_is_not_counted_as_a_session() -> None:
    assert exchange_sessions("cn", "2026-09-30", "2026-10-03") == ["2026-09-30"]


def test_us_exchange_holiday_is_not_counted_as_a_session() -> None:
    assert exchange_sessions("us", "2026-07-02", "2026-07-06") == ["2026-07-02", "2026-07-06"]


def test_unknown_market_calendar_fails_closed() -> None:
    with pytest.raises(MarketSessionClockError):
        exchange_sessions("invalid", "2026-09-30", "2026-10-03")


@pytest.mark.parametrize(
    ("now", "requested", "expected"),
    [
        ("2026-12-24T17:59:59+00:00", "2026-12-24", "2026-12-23"),
        ("2026-12-24T18:00:00+00:00", "2026-12-24", "2026-12-24"),
        ("2026-12-28T17:18:58+00:00", "2026-12-28", "2026-12-24"),
        ("2026-12-28T21:00:00+00:00", "2026-12-28", "2026-12-28"),
        ("2026-12-28T21:00:00+00:00", "2026-12-25", "2026-12-24"),
        ("2026-12-29T05:00:00+08:00", "2026-12-29", "2026-12-28"),
        ("2027-01-04T20:59:59+00:00", "2027-01-04", "2026-12-31"),
    ],
)
def test_special_close_holiday_and_requested_cap(now, requested, expected):
    assert completed_market_date("us", requested, now_utc=datetime.fromisoformat(now)) == expected


def test_sse_year_boundary_and_non_trading_makeup_weekends():
    from src.research.market_session_clock import signal_record_window

    assert signal_record_window("cn", "2026-12-31") == (
        datetime(2026, 12, 31, 7, tzinfo=timezone.utc),
        datetime(2027, 1, 4, 1, 30, tzinfo=timezone.utc),
    )
    assert (
        completed_market_date("cn", "2027-01-04", now_utc=datetime(2027, 1, 4, 6, 59))
        == "2026-12-31"
    )
    assert (
        completed_market_date("cn", "2027-02-14", now_utc=datetime(2027, 2, 14, 8)) == "2027-02-04"
    )
    assert exchange_sessions("cn", "2027-01-29", "2027-02-01") == ["2027-01-29", "2027-02-01"]
    assert signal_record_window("cn", "2027-02-04")[1] == datetime(
        2027, 2, 15, 1, 30, tzinfo=timezone.utc
    )
    assert exchange_sessions("cn", "2027-09-15", "2027-09-16") == ["2027-09-16"]
    assert exchange_sessions("cn", "2027-09-24", "2027-09-27") == ["2027-09-24", "2027-09-27"]
    assert exchange_sessions("cn", "2027-10-08", "2027-10-11") == ["2027-10-08", "2027-10-11"]
    with pytest.raises(MarketSessionClockError):
        completed_market_date("cn", "2040-01-04", now_utc=datetime(2040, 1, 4, 8))


def test_static_api_uses_same_sessions_and_exact_sse_notice():
    import json
    from pathlib import Path
    from datetime import date, timedelta
    from scripts.build_factor_market_schedule import build_schedule

    schedule = json.loads(Path("configs/factor_api/market_schedule.json").read_bytes())
    fresh = build_schedule(**schedule["range"])
    assert fresh["markets"] == schedule["markets"]
    # Independent ranges from SSE notice 4229, including weekends.
    holidays = (
        (101, 103),
        (205, 213),
        (403, 405),
        (501, 505),
        (609, 609),
        (915, 915),
        (1001, 1007),
    )
    expected = []
    for i in range(365):
        d = date(2027, 1, 1) + timedelta(days=i)
        if d.weekday() < 5 and not any(a <= 100 * d.month + d.day <= b for a, b in holidays):
            expected.append(d.isoformat())
    assert len(expected) == 243
    assert exchange_sessions("cn", "2027-01-01", "2027-12-31") == expected
    for market, payload in fresh["markets"].items():
        assert payload["first_session"] == payload["sessions"][0]["session"]
        assert payload["last_session"] == payload["sessions"][-1]["session"]
        assert exchange_sessions(market, **schedule["range"]) == [
            item["session"] for item in payload["sessions"]
        ]
    rows = fresh["markets"]["cn"]["sessions"]
    assert [x["session"] for x in rows if x["session"].startswith("2027-")] == expected
    assert all(x["close_utc"] == x["session"] + "T07:00:00Z" for x in rows)
    assert fresh["markets"]["us"]["sessions"][-1]["session"] == "2027-12-31"


def test_prior_shanghai_sessions_unchanged_by_supplement():
    import exchange_calendars as xcals
    from src.research.market_session_clock import exchange_calendar

    start, end = "2005-01-04", "2026-12-31"
    old = xcals.get_calendar("XSHG", start=start, end=end)
    extended = exchange_calendar("XSHG", start=start, end="2027-12-31")
    assert old.schedule.equals(extended.schedule.loc[:end])
    assert old is not extended
