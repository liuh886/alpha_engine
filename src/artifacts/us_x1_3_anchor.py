"""Deterministic US x1.3 calendar-anchor diagnostics.

The live current-target path schedules 10-session rebalances on the official
exchange calendar (``exchange_calendars`` XNYS).  The preview replay must use
the same session identity.  These pure helpers reproduce both anchor
lineages from explicit calendars so a diagnosis can show the first divergence
without mutating ledgers or loosening any bounds.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from src.research.market_session_clock import EXCHANGE_CALENDAR_IDS, exchange_sessions


@dataclass(frozen=True)
class AnchorResult:
    calendar_identity: str
    calendar_sha256: str
    window_start: str
    window_end: str
    cutoff: str
    sessions_in_window: int
    horizon_eligible_sessions: int
    grid_dates: tuple[str, ...]
    last_realized_signal: str | None
    holding_end: str | None
    next_due_signal: str | None
    next_due_outside_cutoff: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "calendar_identity": self.calendar_identity,
            "calendar_sha256": self.calendar_sha256,
            "window_start": self.window_start,
            "window_end": self.window_end,
            "cutoff": self.cutoff,
            "sessions_in_window": self.sessions_in_window,
            "horizon_eligible_sessions": self.horizon_eligible_sessions,
            "grid_dates": list(self.grid_dates),
            "last_realized_signal": self.last_realized_signal,
            "holding_end": self.holding_end,
            "next_due_signal": self.next_due_signal,
            "next_due_outside_cutoff": self.next_due_outside_cutoff,
        }


def _normalize_calendar(values: Iterable[str]) -> list[str]:
    return sorted({str(value)[:10] for value in values if str(value).strip()})


def calendar_sha256(values: Sequence[str]) -> str:
    payload = "\n".join(_normalize_calendar(values)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def compare_calendars(
    provider_calendar: Sequence[str], *, market: str = "us"
) -> dict[str, Any]:
    """Compare a provider calendar with official exchange sessions."""

    provider = _normalize_calendar(provider_calendar)
    if not provider:
        raise ValueError("provider calendar is empty")
    first, last = provider[0], provider[-1]
    official = _normalize_calendar(exchange_sessions(market, first, last))
    provider_set, official_set = set(provider), set(official)
    return {
        "market": market,
        "calendar_id": EXCHANGE_CALENDAR_IDS.get(market),
        "provider_first": first,
        "provider_last": last,
        "provider_session_count": len(provider),
        "official_session_count": len(official),
        "extra_provider_dates": sorted(provider_set - official_set),
        "missing_provider_dates": sorted(official_set - provider_set),
        "provider_calendar_sha256": calendar_sha256(provider),
        "official_calendar_sha256": calendar_sha256(official),
    }


def compute_window_anchor(
    calendar: Sequence[str],
    *,
    window_start: str,
    window_end: str,
    cutoff: str,
    calendar_identity: str,
    horizon_sessions: int = 10,
    cadence_sessions: int = 10,
) -> AnchorResult:
    """Replicate the preview window grid and next-due calculation on one calendar."""

    sessions = _normalize_calendar(calendar)
    window_dates = [day for day in sessions if window_start <= day <= window_end]
    eligible = (
        window_dates[:-horizon_sessions]
        if len(window_dates) > horizon_sessions
        else []
    )
    grid = eligible[::cadence_sessions]
    last_signal = grid[-1] if grid else None
    holding_end: str | None = None
    next_due: str | None = None
    next_due_outside: str | None = None
    if last_signal is not None:
        index = sessions.index(last_signal)
        end_index = index + horizon_sessions
        if end_index < len(sessions):
            holding_end = sessions[end_index]
        due_index = index + cadence_sessions
        if due_index < len(sessions):
            candidate = sessions[due_index]
            if candidate <= cutoff:
                next_due = candidate
            else:
                next_due_outside = candidate
    return AnchorResult(
        calendar_identity=calendar_identity,
        calendar_sha256=calendar_sha256(sessions),
        window_start=window_start,
        window_end=window_end,
        cutoff=cutoff,
        sessions_in_window=len(window_dates),
        horizon_eligible_sessions=len(eligible),
        grid_dates=tuple(grid),
        last_realized_signal=last_signal,
        holding_end=holding_end,
        next_due_signal=next_due,
        next_due_outside_cutoff=next_due_outside,
    )


def first_grid_divergence(left: Sequence[str], right: Sequence[str]) -> dict[str, Any] | None:
    """Return the first date where two sampled grids disagree."""

    a, b = list(left), list(right)
    for index in range(max(len(a), len(b))):
        left_value = a[index] if index < len(a) else None
        right_value = b[index] if index < len(b) else None
        if left_value != right_value:
            return {
                "index": index,
                "left": left_value,
                "right": right_value,
                "common_prefix": a[:index],
            }
    return None


def live_current_target_due(
    *,
    anchor: str,
    cutoff: str,
    market: str = "us",
    start: str | None = None,
) -> dict[str, Any]:
    """Compute the live current-target due date from an explicit anchor."""

    from src.research.ranker_current_target import next_due_session

    session_start = start or anchor[:4] + "-01-01"
    official = _normalize_calendar(exchange_sessions(market, session_start, cutoff))
    sessions = [day for day in official if day >= anchor[:4] + "-01-01"]
    import pandas as pd

    due = next_due_session(anchor=anchor, sessions=pd.DatetimeIndex(pd.to_datetime(sessions)))
    return {
        "anchor": anchor,
        "cutoff": cutoff,
        "due_signal": due,
        "due_within_cutoff": due is not None,
        "calendar_identity": (
            f"exchange_calendars:{EXCHANGE_CALENDAR_IDS.get(market)}"
        ),
        "calendar_sha256": calendar_sha256(sessions),
    }


def load_formal_anchor(formal_root: Path, model_version_id: str = "us_x1_3") -> tuple[str, dict[str, float], str]:
    """Read the latest anchor from the formal catalog's portfolio section."""

    catalog = json.loads((formal_root / "catalog.json").read_text(encoding="utf-8"))
    matches = [
        row
        for row in catalog.get("records", [])
        if isinstance(row, dict) and row.get("model_version_id") == model_version_id
    ]
    if len(matches) != 1:
        raise ValueError(f"expected one formal record for {model_version_id}, got {len(matches)}")
    manifest_path = formal_root / str(matches[0]["manifest_path"])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    portfolio_section = next(
        row for row in manifest.get("sections", []) if row.get("section_id") == "portfolio"
    )
    portfolio_path = manifest_path.parent / portfolio_section["path"]
    portfolio = json.loads(portfolio_path.read_text(encoding="utf-8"))
    positions = portfolio.get("positions") or []
    dates = sorted({str(row.get("date")) for row in positions if isinstance(row, dict) and row.get("date")})
    if not dates:
        raise ValueError("formal portfolio has no dated positions")
    anchor = dates[-1]
    weights = {
        str(row["instrument"]): float(row["weight"])
        for row in positions
        if isinstance(row, dict) and str(row.get("date")) == anchor
    }
    return anchor, dict(sorted(weights.items())), str(manifest.get("evidence_cutoff") or "")


def read_provider_calendar(provider_dir: Path) -> list[str]:
    path = provider_dir / "calendars" / "day.txt"
    if not path.is_file():
        raise FileNotFoundError(f"provider calendar is missing: {path}")
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
