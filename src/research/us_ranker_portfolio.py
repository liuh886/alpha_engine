"""US rank ordering, sector-constrained selection and historical attribution.

The signal path only uses ranking and selection on its eligible cross-section.
The historical evaluator preserves the old missing-return redistribution for
reproduction. It must never supply targets for a current or next-open signal.
"""

from __future__ import annotations

from typing import Any, NamedTuple

import numpy as np
import pandas as pd

REBALANCE_DAYS = 10
TOP_N = 15
MAX_NAMES_PER_SECTOR = 4


def rank_day(frame: pd.DataFrame) -> pd.DataFrame:
    ranked = frame.sort_values(
        ["score", "instrument"],
        ascending=[False, True],
        kind="mergesort",
    ).copy()
    ranked["rank"] = np.arange(1, len(ranked) + 1, dtype=int)
    return ranked


def max_drawdown(nav: list[float]) -> float:
    values = np.asarray(nav, dtype=float)
    return float((values / np.maximum.accumulate(values) - 1).min())


def historical_return_weights(
    target: dict[str, float],
    available_returns: dict[str, float],
) -> dict[str, float]:
    """Match canonical PortfolioIntent handling of missing forward returns.

    The target gross exposure is preserved, while names without a valid return
    are excluded and the remaining target weights are proportionally
    re-normalized. For the ordinary fully invested baseline this is exactly the
    legacy `valid_weight / total_valid_weight` rule.
    """

    gross_target = float(sum(target.values()))
    valid = {
        name: weight
        for name, weight in target.items()
        if name in available_returns and np.isfinite(available_returns[name])
    }
    valid_total = float(sum(valid.values()))
    if gross_target <= 0 or valid_total <= 0:
        return {}
    return {
        name: weight / valid_total * gross_target for name, weight in valid.items()
    }


class HistoricalPeriod(NamedTuple):
    deltas: dict[str, float]
    absolute_change: float
    turnover: float
    cost: float
    effective_weights: dict[str, float]
    gross_return: float
    net_return: float


def historical_period(
    holdings: dict[str, float], target: dict[str, float],
    date_returns: dict[str, float], cost_bps: float,
) -> HistoricalPeriod:
    """Charge intended turnover even when the legacy return basis differs."""
    deltas = {
        name: target.get(name, 0.0) - holdings.get(name, 0.0)
        for name in sorted(set(holdings) | set(target))
    }
    absolute = float(sum(abs(value) for value in deltas.values()))
    turnover = absolute / 2
    cost = turnover * cost_bps / 10_000
    effective = historical_return_weights(target, date_returns)
    gross = float(sum(weight * date_returns[name] for name, weight in effective.items()))
    return HistoricalPeriod(deltas, absolute, turnover, cost, effective, gross, gross - cost)


def ranked_day(scores: pd.DataFrame, date: pd.Timestamp) -> pd.DataFrame:
    daily = scores.loc[scores["datetime"] == date, ["instrument", "score"]].copy()
    if daily.empty:
        raise ValueError(f"no scores for {date.date()}")
    return rank_day(daily)


def select_names(
    ranked: pd.DataFrame,
    sector_by_symbol: dict[str, str],
    *,
    sector_cap: bool,
    excluded_names: frozenset[str] = frozenset(),
    excluded_sectors: frozenset[str] = frozenset(),
) -> tuple[list[str], pd.DataFrame, pd.DataFrame]:
    """Return selected names, complete rank audit and replacement pairs."""

    baseline = ranked.head(TOP_N)["instrument"].astype(str).tolist()
    selected: list[str] = []
    sector_counts: dict[str, int] = {}
    audit_rows: list[dict[str, Any]] = []

    for row in ranked.itertuples(index=False):
        instrument = str(row.instrument)
        sector = sector_by_symbol.get(instrument, "")
        if not sector:
            raise ValueError(f"missing governed sector for {instrument}")
        reason = "not_reached"
        admitted = False
        if instrument in excluded_names:
            reason = "excluded_name"
        elif sector in excluded_sectors:
            reason = "excluded_sector"
        elif len(selected) >= TOP_N:
            reason = "after_portfolio_filled"
        elif sector_cap and sector_counts.get(sector, 0) >= MAX_NAMES_PER_SECTOR:
            reason = "sector_cap"
        else:
            selected.append(instrument)
            sector_counts[sector] = sector_counts.get(sector, 0) + 1
            admitted = True
            reason = "selected"
        audit_rows.append(
            {
                "instrument": instrument,
                "rank": int(row.rank),
                "score": float(row.score),
                "sector": sector,
                "baseline_selected": instrument in baseline,
                "challenger_selected": admitted,
                "selection_reason": reason,
            }
        )

    if len(selected) != TOP_N:
        raise ValueError(
            f"selection contract filled {len(selected)} names, expected {TOP_N}"
        )
    if sector_cap and max(sector_counts.values()) > MAX_NAMES_PER_SECTOR:
        raise ValueError("sector-cap selection exceeds maximum names per sector")

    rejected = [
        row
        for row in audit_rows
        if row["baseline_selected"] and not row["challenger_selected"]
    ]
    incoming = [
        row
        for row in audit_rows
        if row["challenger_selected"] and not row["baseline_selected"]
    ]
    if len(rejected) != len(incoming):
        raise ValueError("replacement ledger does not balance")
    replacement_rows = []
    for replacement_index, (out_row, in_row) in enumerate(
        zip(rejected, incoming, strict=True), start=1
    ):
        replacement_rows.append(
            {
                "replacement_index": replacement_index,
                "out_instrument": out_row["instrument"],
                "out_rank": out_row["rank"],
                "out_sector": out_row["sector"],
                "out_reason": out_row["selection_reason"],
                "in_instrument": in_row["instrument"],
                "in_rank": in_row["rank"],
                "in_sector": in_row["sector"],
                "rank_displacement": int(in_row["rank"] - out_row["rank"]),
            }
        )
    return selected, pd.DataFrame(audit_rows), pd.DataFrame(replacement_rows)


def evaluate_historical(
    scores: pd.DataFrame,
    returns: dict[pd.Timestamp, dict[str, float]],
    benchmark: dict[pd.Timestamp, float],
    sector_by_symbol: dict[str, str],
    *,
    cost_bps: int,
    sector_cap: bool,
    excluded_names: frozenset[str] = frozenset(),
    excluded_sectors: frozenset[str] = frozenset(),
) -> tuple[
    dict[str, Any],
    pd.DataFrame,
    pd.DataFrame,
    pd.DataFrame,
    pd.DataFrame,
]:
    dates = [
        pd.Timestamp(value)
        for value in sorted(scores["datetime"].unique())
    ][:: REBALANCE_DAYS]
    holdings: dict[str, float] = {}
    nav = [1.0]
    benchmark_nav = [1.0]
    period_rows: list[dict[str, Any]] = []
    contribution_rows: list[dict[str, Any]] = []
    selection_rows: list[pd.DataFrame] = []
    replacement_rows: list[pd.DataFrame] = []
    total_turnover = 0.0
    total_cost = 0.0

    for period_index, date in enumerate(dates):
        ranked = ranked_day(scores, date)
        selected, selection, replacements = select_names(
            ranked,
            sector_by_symbol,
            sector_cap=sector_cap,
            excluded_names=excluded_names,
            excluded_sectors=excluded_sectors,
        )
        selection.insert(0, "period_index", period_index)
        selection.insert(1, "rebalance_date", date)
        selection_rows.append(selection)
        if not replacements.empty:
            replacements.insert(0, "period_index", period_index)
            replacements.insert(1, "rebalance_date", date)
            replacement_rows.append(replacements)

        target = {name: 1 / TOP_N for name in selected}
        date_returns = returns.get(date, {})
        deltas, abs_delta, turnover, cost, effective, gross_return, net_return = historical_period(
            holdings, target, date_returns, cost_bps
        )
        union = list(deltas)
        benchmark_return = float(benchmark.get(date, 0.0))
        nav.append(nav[-1] * (1 + net_return))
        benchmark_nav.append(benchmark_nav[-1] * (1 + benchmark_return))
        total_turnover += turnover
        total_cost += cost

        ranked_index = ranked.set_index("instrument")
        for name in union:
            target_weight = target.get(name, 0.0)
            effective_weight = effective.get(name, 0.0)
            forward_return = date_returns.get(name)
            has_return = forward_return is not None and np.isfinite(forward_return)
            gross_contribution = (
                effective_weight * float(forward_return) if has_return else 0.0
            )
            allocated_cost = (
                cost * abs(deltas[name]) / abs_delta if abs_delta > 0 else 0.0
            )
            contribution_rows.append(
                {
                    "period_index": period_index,
                    "rebalance_date": date,
                    "instrument": name,
                    "sector": sector_by_symbol[name],
                    "rank": (
                        int(ranked_index.loc[name, "rank"])
                        if name in ranked_index.index
                        else None
                    ),
                    "score": (
                        float(ranked_index.loc[name, "score"])
                        if name in ranked_index.index
                        else None
                    ),
                    "target_weight": target_weight,
                    "effective_return_weight": effective_weight,
                    "trade_delta": deltas[name],
                    "forward_10d_return": forward_return,
                    "gross_contribution": gross_contribution,
                    "allocated_cost": allocated_cost,
                    "net_contribution": gross_contribution - allocated_cost,
                    "position_role": (
                        "exit_cost_only"
                        if target_weight <= 0
                        else (
                            "held_valid_return"
                            if has_return
                            else "held_missing_return"
                        )
                    ),
                }
            )

        sector_weights = (
            pd.Series(target, dtype=float)
            .groupby(pd.Series({name: sector_by_symbol[name] for name in target}))
            .sum()
        )
        period_rows.append(
            {
                "period_index": period_index,
                "rebalance_date": date,
                "cost_bps": cost_bps,
                "turnover": turnover,
                "cost": cost,
                "gross_return": gross_return,
                "net_return": net_return,
                "benchmark_return": benchmark_return,
                "excess_return": net_return - benchmark_return,
                "nav": nav[-1],
                "benchmark_nav": benchmark_nav[-1],
                "qqq_regime": "QQQ_UP" if benchmark_return >= 0 else "QQQ_DOWN",
                "max_sector_weight": float(sector_weights.max()),
                "sector_hhi": float(np.square(sector_weights).sum()),
                "active_sector_count": int(len(sector_weights)),
            }
        )
        holdings = target

    periods = pd.DataFrame(period_rows)
    contributions = pd.DataFrame(contribution_rows)
    selections = pd.concat(selection_rows, ignore_index=True)
    replacements = (
        pd.concat(replacement_rows, ignore_index=True)
        if replacement_rows
        else pd.DataFrame(
            columns=[
                "period_index",
                "rebalance_date",
                "replacement_index",
                "out_instrument",
                "out_rank",
                "out_sector",
                "out_reason",
                "in_instrument",
                "in_rank",
                "in_sector",
                "rank_displacement",
            ]
        )
    )
    reconciled = contributions.groupby("period_index")["net_contribution"].sum()
    expected = periods.set_index("period_index")["net_return"]
    if not np.allclose(
        reconciled.reindex(expected.index).to_numpy(dtype=float),
        expected.to_numpy(dtype=float),
        atol=1e-12,
        rtol=0,
    ):
        raise ValueError("contribution ledger does not reconcile")

    selected_audit = selections.loc[selections["challenger_selected"]]
    if sector_cap:
        counts = selected_audit.groupby(["period_index", "sector"]).size()
        if int(counts.max()) > MAX_NAMES_PER_SECTOR:
            raise ValueError("selection audit violates sector cap")
    if not selected_audit.groupby("period_index").size().eq(TOP_N).all():
        raise ValueError("selection audit does not retain exactly 15 names")

    result = {
        "strategy_id": (
            "top15_equal_rank_aware_sector_cap"
            if sector_cap
            else "baseline_top15_equal"
        ),
        "cost_bps": cost_bps,
        "total_return": float(nav[-1] - 1),
        "benchmark_return": float(benchmark_nav[-1] - 1),
        "excess_return": float((nav[-1] - 1) - (benchmark_nav[-1] - 1)),
        "max_drawdown": max_drawdown(nav),
        "turnover": total_turnover,
        "costs": total_cost,
        "n_periods": int(len(periods)),
        "positive_excess_periods": int((periods["excess_return"] > 0).sum()),
    }
    return result, periods, contributions, selections, replacements
