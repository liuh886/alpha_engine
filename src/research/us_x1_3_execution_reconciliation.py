"""Frozen paired reconciliation of US x1.3 close-mark vs next-open semantics."""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

import numpy as np

REPORT_SCHEMA = "us_x1_3_execution_reconciliation_v1"


def paired_execution_reconciliation(
    *,
    periods: Sequence[Mapping[str, Any]],
    cost_bps: float = 20.0,
    holding_sessions: int = 10,
) -> dict[str, Any]:
    """Compute paired same-weight/same-cost returns for the two execution arms.

    Each period must provide:
      signal_date, holding_end_date, next_open_entry_date, next_open_exit_date,
      target_weights (symbol -> weight), close_entry_prices,
      close_exit_prices, open_entry_prices, open_exit_prices, turnover.
    Missing/non-finite prices mark that period as unavailable rather than being
    forward-filled or imputed.
    """

    usable: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for raw in periods:
        signal_date = str(raw.get("signal_date") or "")
        if raw.get("unavailable_reason"):
            skipped.append({"signal_date": signal_date, "reason": str(raw["unavailable_reason"])})
            continue
        weights = raw.get("target_weights")
        if not signal_date or not isinstance(weights, Mapping) or not weights:
            skipped.append({"signal_date": signal_date, "reason": "missing_signal_or_weights"})
            continue
        weight_sum = sum(float(value) for value in weights.values())
        if abs(weight_sum - 1.0) > 1e-6 or any(
            float(value) < 0 or not math.isfinite(float(value)) for value in weights.values()
        ):
            skipped.append({"signal_date": signal_date, "reason": "invalid_weights"})
            continue
        turnover = raw.get("turnover")
        if turnover is None or isinstance(turnover, bool) or not math.isfinite(float(turnover)) or float(turnover) < 0:
            skipped.append({"signal_date": signal_date, "reason": "invalid_turnover"})
            continue
        close_entry = raw.get("close_entry_prices") or {}
        close_exit = raw.get("close_exit_prices") or {}
        open_entry = raw.get("open_entry_prices") or {}
        open_exit = raw.get("open_exit_prices") or {}

        def _weighted(entry: Mapping[str, Any], exit: Mapping[str, Any]) -> float | None:
            total = 0.0
            for symbol, weight in weights.items():
                start = entry.get(symbol)
                end = exit.get(symbol)
                if start is None or end is None:
                    return None
                try:
                    start_f, end_f = float(start), float(end)
                except (TypeError, ValueError):
                    return None
                if not (math.isfinite(start_f) and math.isfinite(end_f)) or start_f <= 0 or end_f <= 0:
                    return None
                total += float(weight) * (end_f / start_f - 1.0)
            return total

        close_gross = _weighted(close_entry, close_exit)
        open_gross = _weighted(open_entry, open_exit)
        if close_gross is None or open_gross is None:
            skipped.append({"signal_date": signal_date, "reason": "missing_or_invalid_price"})
            continue
        cost = float(turnover) * float(cost_bps) / 10_000.0
        close_net = close_gross - cost
        open_net = open_gross - cost
        usable.append(
            {
                "signal_date": signal_date,
                "holding_end_date": str(raw.get("holding_end_date") or ""),
                "next_open_entry_date": str(raw.get("next_open_entry_date") or ""),
                "next_open_exit_date": str(raw.get("next_open_exit_date") or ""),
                "turnover": float(turnover),
                "close_arm_net_return": round(close_net, 10),
                "next_open_arm_net_return": round(open_net, 10),
                "paired_difference_next_open_minus_close": round(open_net - close_net, 10),
            }
        )
    if not usable:
        return {
            "schema_version": REPORT_SCHEMA,
            "status": "blocked_no_usable_periods",
            "reason": "no_paired_periods_with_finite_prices",
            "scheduled_periods": len(periods),
            "usable_periods": 0,
            "skipped_periods": skipped,
            "research_only": True,
            "trade_ready": False,
            "holding_sessions": holding_sessions,
            "cost_bps": cost_bps,
            "auto_promotion_allowed": False,
        }
    close = np.asarray([row["close_arm_net_return"] for row in usable], dtype=float)
    open_arm = np.asarray([row["next_open_arm_net_return"] for row in usable], dtype=float)
    deltas = np.asarray([row["paired_difference_next_open_minus_close"] for row in usable], dtype=float)
    std = float(deltas.std(ddof=1)) if len(deltas) > 1 else 0.0
    mean_delta = float(deltas.mean())
    by_year: dict[str, dict[str, Any]] = {}
    for year in sorted({row["signal_date"][:4] for row in usable}):
        rows = [row for row in usable if row["signal_date"].startswith(year)]
        vals = [row["paired_difference_next_open_minus_close"] for row in rows]
        by_year[year] = {
            "n_periods": len(rows),
            "mean_close_arm_net_return": round(float(np.mean([r["close_arm_net_return"] for r in rows])), 10),
            "mean_next_open_arm_net_return": round(float(np.mean([r["next_open_arm_net_return"] for r in rows])), 10),
            "mean_paired_difference": round(float(np.mean(vals)), 10),
            "positive_pair_share": round(float(np.mean([v > 0 for v in vals])), 6),
        }
    return {
        "schema_version": REPORT_SCHEMA,
        "status": "paired_reconciliation_partial" if skipped else "paired_reconciliation_complete",
        "research_only": True,
        "trade_ready": False,
        "auto_promotion_allowed": False,
        "holding_sessions": holding_sessions,
        "cost_bps": float(cost_bps),
        "scheduled_periods": len(periods),
        "usable_periods": len(usable),
        "skipped_periods": skipped,
        "summary": {
            "mean_close_arm_net_return": round(float(close.mean()), 10),
            "mean_next_open_arm_net_return": round(float(open_arm.mean()), 10),
            "mean_paired_difference_next_open_minus_close": round(mean_delta, 10),
            "median_paired_difference_next_open_minus_close": round(float(np.median(deltas)), 10),
            "std_paired_difference": round(std, 10),
            "t_stat_paired_difference": (
                round(mean_delta / (std / math.sqrt(len(deltas))), 6) if std > 1e-15 and len(deltas) > 1 else None
            ),
            "positive_pair_share": round(float((deltas > 0).mean()), 6),
            "worst_paired_difference": round(float(deltas.min()), 10),
            "best_paired_difference": round(float(deltas.max()), 10),
        },
        "by_year": by_year,
        "periods": usable,
        "caveats": [
            "Paired comparison uses identical sample, target weights, turnover and cost bps in both arms.",
            "Existing formal history is not overwritten; this is a separate frozen experiment.",
            "Static US87 membership survivorship bias remains disclosed.",
            "PIT is observation-cutoff only; adding knowledge-time fields today cannot retroactively certify historical PIT.",
            "Results are descriptive reconciliation only; no promotion or trade-readiness is implied.",
        ],
    }
