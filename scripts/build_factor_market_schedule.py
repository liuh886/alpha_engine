"""Generate the static market session schedule used by the factor API runtime.

The online API process must not import pandas/Qlib/market SDKs.  This batch
tool converts official exchange-calendar sessions and close timestamps
(including DST, weekends, holidays and early closes) into a plain JSON file.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from src.research.market_session_clock import EXCHANGE_CALENDAR_IDS

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "configs" / "factor_api" / "market_schedule.json"


def build_schedule(start: str, end: str, markets: tuple[str, ...] = ("us", "cn")) -> dict:
    import exchange_calendars as xcals
    import pandas as pd

    sessions_by_market: dict[str, dict] = {}
    for market in markets:
        calendar_id = EXCHANGE_CALENDAR_IDS[market]
        calendar = xcals.get_calendar(calendar_id)
        last_session = calendar.last_session.date().isoformat()
        first_session = calendar.first_session.date().isoformat()
        effective_start = max(start, first_session)
        effective_end = min(end, last_session)
        sessions: list[dict[str, str]] = []
        for session in calendar.sessions_in_range(effective_start, effective_end):
            close = calendar.session_close(session).tz_convert("UTC")
            sessions.append(
                {
                    "session": session.date().isoformat(),
                    "close_utc": close.strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            )
        sessions_by_market[market] = {
            "calendar_id": calendar_id,
            "first_session": effective_start,
            "last_session": effective_end,
            "sessions": sessions,
        }
    return {
        "schema_version": "factor_market_schedule_v1",
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "range": {"start": start, "end": end},
        "markets": sessions_by_market,
        "research_only": True,
        "trade_ready": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="2024-01-01")
    parser.add_argument("--end", default="2027-12-31")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    payload = build_schedule(args.start, args.end)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(payload, indent=1, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {args.output} ({args.output.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
