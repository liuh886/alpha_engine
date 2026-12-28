"""Use one exchange clock for completed bars, signal windows and static API schedules."""

from __future__ import annotations

from datetime import date, datetime, timezone
from functools import lru_cache
from typing import Any

EXCHANGE_CALENDAR_IDS = {"us": "XNYS", "cn": "XSHG"}

# SSE notice 4229 (2026-12-23), 2027 weekday closures only. Weekend
# government working days remain closed. Remove this supplement once the
# locked dependency carries the same sessions.
# https://www.sse.com.cn/disclosure/announcement/general/c/c_20261223_10841920.shtml
_XSHG_CLOSED_2027 = (
    "2027-01-01",
    "2027-02-05",
    "2027-02-08",
    "2027-02-09",
    "2027-02-10",
    "2027-02-11",
    "2027-02-12",
    "2027-04-05",
    "2027-05-03",
    "2027-05-04",
    "2027-05-05",
    "2027-06-09",
    "2027-09-15",
    "2027-10-01",
    "2027-10-04",
    "2027-10-05",
    "2027-10-06",
    "2027-10-07",
)


class MarketSessionClockError(ValueError):
    """Raised when a market/session cutoff cannot be resolved."""


@lru_cache(maxsize=16)
def exchange_calendar(calendar_id: str, *, start: str | None = None, end: str | None = None) -> Any:
    """Return the project calendar without mutating the package's global registry."""
    import exchange_calendars as xcals

    if calendar_id == "XNYS" and end is None:
        # Cover the whole coming year, including the tail of the published API schedule.
        end = f"{max(2027, date.today().year + 1)}-12-31"
    if calendar_id != "XSHG":
        return xcals.get_calendar(calendar_id, start=start, end=end)

    import pandas as pd
    from exchange_calendars.exchange_calendar_xshg import XSHGExchangeCalendar

    upstream = pd.DatetimeIndex(XSHGExchangeCalendar.precomputed_holidays())
    closures = pd.DatetimeIndex(_XSHG_CLOSED_2027)
    if XSHGExchangeCalendar.bound_max().year >= 2027:
        weekday = upstream[(upstream.year == 2027) & (upstream.dayofweek < 5)]
        if list(weekday.sort_values().date) != list(closures.date):
            raise MarketSessionClockError("XSHG 2027 holidays changed; review the SSE notice")
        return xcals.get_calendar(calendar_id, start=start, end=end)
    if XSHGExchangeCalendar.bound_max().year != 2026:
        raise MarketSessionClockError("Unexpected XSHG calendar boundary")

    class Shanghai2027(XSHGExchangeCalendar):
        @classmethod
        def precomputed_holidays(cls) -> Any:
            return upstream.union(closures)

    return Shanghai2027(start=start, end=end or "2027-12-31")


def exchange_sessions(market: str, start: str, end: str) -> list[str]:
    """Return exchange sessions, without treating a weekday as an observed bar.

    The locked exchange calendar supplies scheduling only. Provider coverage
    and completed-session guards must still pass before data can be admitted.
    Unsupported calendar ranges fail closed rather than inventing weekdays.
    """

    calendar_id = EXCHANGE_CALENDAR_IDS.get(market)
    if calendar_id is None:
        raise MarketSessionClockError(f"unsupported market clock: {market}")
    try:
        sessions = exchange_calendar(calendar_id).sessions_in_range(start, end)
    except Exception as exc:
        raise MarketSessionClockError(
            f"cannot resolve {calendar_id} sessions from {start} through {end}: {exc}"
        ) from exc
    return [session.date().isoformat() for session in sessions]


def signal_record_window(market: str, session: str) -> tuple[datetime, datetime]:
    """Return [market close, following exchange open) as UTC instants."""

    try:
        exchange = exchange_calendar(EXCHANGE_CALENDAR_IDS[market])
        close = exchange.session_close(session)
        following = exchange.session_open(exchange.next_session(session))
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        raise MarketSessionClockError(f"no decision window for {market}/{session}") from exc
    return close.to_pydatetime(), following.to_pydatetime()


def completed_market_date(
    market: str,
    requested_as_of: str,
    *,
    now_utc: datetime | None = None,
) -> str:
    """Return the latest closed session on or before the requested local date.

    A calendar cutoff only schedules a provider check. It cannot certify
    market data or substitute for a verified provider watermark.
    """
    key = str(market).strip().lower()
    if key not in EXCHANGE_CALENDAR_IDS:
        raise MarketSessionClockError(f"unsupported market clock: {market}")
    try:
        requested = date.fromisoformat(requested_as_of)
    except (TypeError, ValueError) as exc:
        raise MarketSessionClockError(f"invalid requested_as_of date: {requested_as_of}") from exc
    current = now_utc or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    try:
        exchange = exchange_calendar(EXCHANGE_CALENDAR_IDS[key])
        cap = min(requested, current.astimezone(exchange.tz).date())
        session = exchange.date_to_session(cap.isoformat(), direction="previous")
        if exchange.session_close(session).to_pydatetime() > current:
            session = exchange.previous_session(session)
        return str(session.date().isoformat())
    except (ValueError, TypeError, IndexError, KeyError) as exc:
        raise MarketSessionClockError(
            f"cannot resolve completed {key} session for {requested_as_of}"
        ) from exc
