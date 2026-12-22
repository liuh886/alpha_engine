"""Reproduce US x1.3 preview and live current-target calendar anchors.

Read-only diagnostic for the 2026-12-21 formal-refresh failure: the provider
calendar is the union of source CSV dates (including VIX holiday rows), while
the live current-target path uses the official XNYS exchange calendar.  The
script prints both anchor lineages, the first grid divergence, contributing
extra dates, weight source and calendar identity.  It never edits ledgers,
evidence or provider data.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from src.artifacts.us_x1_3_anchor import (
    calendar_sha256,
    compare_calendars,
    compute_window_anchor,
    first_grid_divergence,
    live_current_target_due,
    load_formal_anchor,
    read_provider_calendar,
)
from src.artifacts.strategy_signal_ledger import read_latest_evaluation
from src.research.market_session_clock import EXCHANGE_CALENDAR_IDS, exchange_sessions

ROOT = Path(__file__).resolve().parents[1]
WINDOW_START = "2026-07-01"


def _live_signal_anchor(*, ledger_dir: Path | None, formal_root: Path) -> dict[str, Any]:
    if ledger_dir is not None and (ledger_dir / "latest.json").is_file():
        record = read_latest_evaluation(ledger_dir, model_version_id=ledger_dir.name)
        if record is not None and isinstance(record.get("signal"), dict):
            signal = record["signal"]
            anchor = str(signal.get("signal_date") or "")
            weights = signal.get("target_weights")
            if anchor and isinstance(weights, dict) and weights:
                return {
                    "anchor": anchor,
                    "weights": {str(k): float(v) for k, v in sorted(weights.items())},
                    "weight_source": "private_signal_ledger",
                    "source_path": str(ledger_dir / "latest.json"),
                }
    anchor, weights, evidence_cutoff = load_formal_anchor(formal_root)
    return {
        "anchor": anchor,
        "weights": weights,
        "weight_source": "formal_portfolio_latest_signal",
        "source_path": str(formal_root / "catalog.json"),
        "formal_evidence_cutoff": evidence_cutoff,
    }


def diagnose(*, provider_dir: Path, cutoff: str | None, formal_root: Path, ledger_dir: Path | None) -> dict[str, Any]:
    provider_dir = Path(provider_dir)
    provider_calendar = read_provider_calendar(provider_dir)
    manifest_path = provider_dir / "provider_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    manifest_cutoff = str((manifest.get("calendar") or {}).get("last_day") or provider_calendar[-1])
    effective_cutoff = cutoff or manifest_cutoff
    comparison = compare_calendars(provider_calendar, market="us")
    official_calendar = exchange_sessions("us", "2021-01-01", effective_cutoff)
    provider_anchor = compute_window_anchor(
        provider_calendar,
        window_start=WINDOW_START,
        window_end=effective_cutoff,
        cutoff=effective_cutoff,
        calendar_identity="provider_csv_source_union",
    )
    exchange_anchor = compute_window_anchor(
        official_calendar,
        window_start=WINDOW_START,
        window_end=effective_cutoff,
        cutoff=effective_cutoff,
        calendar_identity=(
            f"exchange_calendars:{EXCHANGE_CALENDAR_IDS.get('us')}"
        ),
        horizon_sessions=10,
        cadence_sessions=10,
    )
    divergence = first_grid_divergence(provider_anchor.grid_dates, exchange_anchor.grid_dates)
    extras_in_window = [
        day
        for day in comparison["extra_provider_dates"]
        if WINDOW_START <= day <= effective_cutoff
    ]
    live: dict[str, Any] | None = None
    try:
        live_anchor = _live_signal_anchor(ledger_dir=ledger_dir, formal_root=formal_root)
        due = live_current_target_due(
            anchor=live_anchor["anchor"],
            cutoff=effective_cutoff,
            market="us",
        )
        # Show where the live anchor's next due falls even when it is beyond
        # the current provider cutoff, without pretending it is due today.
        from src.research.ranker_current_target import next_due_session
        import pandas as pd

        year_end_sessions = exchange_sessions("us", live_anchor["anchor"][:4] + "-01-01", "2026-12-31")
        extrapolated = next_due_session(
            anchor=live_anchor["anchor"],
            sessions=pd.DatetimeIndex(pd.to_datetime(year_end_sessions)),
        )
        live = {
            **live_anchor,
            "holding_sessions": 10,
            "next_due_within_cutoff": due["due_signal"],
            "next_due_extrapolated": extrapolated,
            "calendar_identity": due["calendar_identity"],
            "calendar_sha256": due["calendar_sha256"],
            "cutoff": effective_cutoff,
        }
    except Exception as exc:  # noqa: BLE001 - diagnosis keeps the failure visible
        live = {"unavailable_reason": str(exc)}
    return {
        "schema_version": "us_x1_3_calendar_anchor_diagnosis_v1",
        "research_only": True,
        "trade_ready": False,
        "cutoff": effective_cutoff,
        "provider_calendar_file_sha256": calendar_sha256(provider_calendar),
        "calendar_comparison": comparison,
        "window": {"start": WINDOW_START, "end": effective_cutoff},
        "preview_anchor_with_provider_calendar": provider_anchor.to_dict(),
        "preview_anchor_with_exchange_calendar": exchange_anchor.to_dict(),
        "first_grid_divergence": divergence,
        "extra_provider_dates_in_window": extras_in_window,
        "live_current_target_anchor": live,
        "forward_signal_bounds_check": {
            "signal_date": "2026-12-07",
            "provider_calendar_due": provider_anchor.next_due_signal,
            "exchange_calendar_due": exchange_anchor.next_due_signal,
            "accepted_under_provider_calendar": (
                provider_anchor.next_due_signal is not None
                and provider_anchor.next_due_signal <= "2026-12-07" <= effective_cutoff
            ),
            "accepted_under_exchange_calendar": (
                exchange_anchor.next_due_signal is not None
                and exchange_anchor.next_due_signal <= "2026-12-07" <= effective_cutoff
                and "2026-12-07" in official_calendar
            ),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider-dir", type=Path, required=True)
    parser.add_argument("--formal-root", type=Path, default=ROOT / "data/research/formal_model_runs")
    parser.add_argument("--ledger-dir", type=Path, default=None)
    parser.add_argument("--cutoff", default=None)
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--require-aligned", action="store_true")
    args = parser.parse_args()
    payload = diagnose(
        provider_dir=args.provider_dir,
        cutoff=args.cutoff,
        formal_root=args.formal_root,
        ledger_dir=args.ledger_dir,
    )
    text = json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    print(text)
    if args.require_aligned:
        provider = payload["preview_anchor_with_provider_calendar"]
        exchange = payload["preview_anchor_with_exchange_calendar"]
        if (
            provider["last_realized_signal"] != exchange["last_realized_signal"]
            or provider["next_due_signal"] != exchange["next_due_signal"]
        ):
            return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
