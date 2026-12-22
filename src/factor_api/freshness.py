"""Request-time freshness from static market schedule + per-factor deadline."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from src.factor_api.contracts import SCHEDULE_SCHEMA, load_json_file


class FactorScheduleError(ValueError):
    """Raised when the static market schedule is missing or malformed."""


def parse_utc(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value or "").strip()
        if not text:
            raise FactorScheduleError("UTC timestamp is empty")
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise FactorScheduleError(f"invalid ISO timestamp: {value}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def iso_z(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class ScheduleSession:
    session: str
    close_utc: datetime


class MarketSchedule:
    """Static official-calendar sessions with UTC close timestamps."""

    def __init__(self, markets: Mapping[str, list[ScheduleSession]]):
        self._markets = {market: list(sessions) for market, sessions in markets.items()}

    @classmethod
    def from_dict(cls, payload: Any) -> "MarketSchedule":
        if not isinstance(payload, dict) or payload.get("schema_version") != SCHEDULE_SCHEMA:
            raise FactorScheduleError(f"schedule requires schema_version={SCHEDULE_SCHEMA}")
        raw_markets = payload.get("markets")
        if not isinstance(raw_markets, dict) or not raw_markets:
            raise FactorScheduleError("schedule markets are required")
        markets: dict[str, list[ScheduleSession]] = {}
        for market, raw in raw_markets.items():
            sessions_raw = raw.get("sessions") if isinstance(raw, dict) else None
            if not isinstance(sessions_raw, list) or not sessions_raw:
                raise FactorScheduleError(f"schedule sessions missing for {market}")
            sessions: list[ScheduleSession] = []
            previous = ""
            for row in sessions_raw:
                if not isinstance(row, dict):
                    raise FactorScheduleError(f"invalid schedule row for {market}")
                session = str(row.get("session") or "")
                try:
                    if len(session) != 10:
                        raise ValueError
                    datetime.fromisoformat(session)
                except ValueError as exc:
                    raise FactorScheduleError(f"invalid session date: {session}") from exc
                close = parse_utc(str(row.get("close_utc") or ""))
                if previous and session <= previous:
                    raise FactorScheduleError(f"schedule sessions not ordered for {market}")
                previous = session
                sessions.append(ScheduleSession(session=session, close_utc=close))
            markets[str(market)] = sessions
        return cls(markets)

    @classmethod
    def from_file(cls, path: Path) -> "MarketSchedule":
        return cls.from_dict(load_json_file(Path(path)))

    def sessions(self, market: str) -> list[ScheduleSession]:
        sessions = self._markets.get(str(market))
        if not sessions:
            raise FactorScheduleError(f"market not in schedule: {market}")
        return sessions

    def session_close(self, market: str, session: str) -> datetime:
        for row in self.sessions(market):
            if row.session == session:
                return row.close_utc
        raise FactorScheduleError(f"session not in schedule: {market}/{session}")

    def available_at(self, entry: Mapping[str, Any], session: str) -> datetime:
        return self.session_close(entry["market"], session) + timedelta(
            minutes=int(entry["data_available_delay_minutes"])
        )

    def deadline_utc(self, entry: Mapping[str, Any], session: str) -> datetime:
        return self.session_close(entry["market"], session) + timedelta(
            minutes=int(entry["update_deadline_minutes"])
        )

    def expected_session(self, entry: Mapping[str, Any], now_utc: datetime) -> dict[str, str | None]:
        now = parse_utc(now_utc)
        expected: ScheduleSession | None = None
        for row in self.sessions(entry["market"]):
            deadline = row.close_utc + timedelta(minutes=int(entry["update_deadline_minutes"]))
            if deadline <= now:
                expected = row
            else:
                break
        if expected is None:
            return {
                "expected_session": None,
                "deadline_utc": None,
                "close_utc": None,
                "available_at": None,
            }
        return {
            "expected_session": expected.session,
            "deadline_utc": iso_z(self.deadline_utc(entry, expected.session)),
            "close_utc": iso_z(expected.close_utc),
            "available_at": iso_z(self.available_at(entry, expected.session)),
        }


def evaluate_freshness(
    *,
    as_of: str,
    entry: Mapping[str, Any],
    schedule: MarketSchedule,
    now_utc: datetime,
) -> dict[str, Any]:
    """Fresh iff the verified snapshot is at least the current expected session."""

    state = schedule.expected_session(entry, now_utc)
    expected = state["expected_session"]
    if expected is None:
        freshness = "fresh"
    elif str(as_of) >= str(expected):
        freshness = "fresh"
    else:
        freshness = "stale"
    return {**state, "freshness": freshness}
