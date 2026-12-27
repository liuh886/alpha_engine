"""Predictive factor validation diagnostics with explicit uncertainty.

Implements the report surface required for factor research:
- period-by-period Rank IC, phased/yearly stability, quantile spread, turnover,
  coverage, sector/size/momentum exposures (when metadata is supplied);
- net increment over equal-weight pool and simple momentum, cost stress and
  date-block bootstrap intervals;
- multiple-testing reporting: BH FDR, PSR/DSR with raw vs effective trial
  counts, PBO/CSCV and CPCV applicability;
- retrospective vs untouched/prospective classification and no automatic
  promotion.  Insufficient samples are recorded as uncertain, never promoted.
"""

from __future__ import annotations

import math
import random
from statistics import NormalDist
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from src.factor_api.contracts import assert_finite_json

REPORT_SCHEMA = "factor_validation_report_v1"
EULER_GAMMA = 0.5772156649015329


def _clean(value: float | int | None, digits: int = 10) -> float | None:
    if value is None:
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return round(number, digits)


def _spearman(left: Mapping[str, float], right: Mapping[str, float]) -> float | None:
    common = sorted(set(left) & set(right))
    if len(common) < 3:
        return None
    x = pd.Series([left[s] for s in common], dtype=float).rank(method="average")
    y = pd.Series([right[s] for s in common], dtype=float).rank(method="average")
    if x.std(ddof=0) <= 0 or y.std(ddof=0) <= 0:
        return None
    return float(np.corrcoef(x.to_numpy(), y.to_numpy())[0, 1])


def complete_forward_returns(
    frame: pd.DataFrame, day: pd.Timestamp, cohort: pd.Index,
    missing: dict[str, list[str]] | None = None,
) -> pd.Series | None:
    """Settle the entire signal-time cohort, never resize it using future availability."""
    if not cohort.is_unique or not frame.columns.is_unique or not frame.index.is_unique:
        raise ValueError("Duplicate forward-return or cohort identity")
    if cohort.empty:
        return None
    row = (frame.loc[day].reindex(cohort) if day in frame.index
           else pd.Series(index=cohort, dtype=float))
    valid = np.isfinite(row.to_numpy(dtype=float, na_value=np.nan))
    if not valid.all():
        if missing is not None:
            missing[str(day.date())] = sorted(str(s) for s in cohort[~valid])
        return None
    return row


def matured_training_dates(
    calendar: pd.DatetimeIndex, signals: pd.DatetimeIndex, first_test: pd.Timestamp, horizon: int,
) -> pd.DatetimeIndex:
    """Signal t settles at open t+h+1. Purge label overlap at each fold boundary."""
    if (horizon < 1 or not calendar.is_unique or not calendar.is_monotonic_increasing
            or not signals.is_unique or first_test not in calendar):
        raise ValueError("Invalid session calendar, fold or horizon")
    positions = calendar.get_indexer(signals)
    if (positions < 0).any():
        raise ValueError("Unknown signal session")
    return signals[positions + horizon + 1 < calendar.get_loc(first_test)]


def _finite_pairs(
    factor_values: Mapping[str, Mapping[str, float | None]],
    forward_returns: Mapping[str, Mapping[str, float | None]],
) -> list[tuple[str, dict[str, float], dict[str, float]]]:
    dates = sorted(set(factor_values) & set(forward_returns))
    aligned: list[tuple[str, dict[str, float], dict[str, float]]] = []
    for day in dates:
        factors = {
            str(symbol): float(value)
            for symbol, value in (factor_values[day] or {}).items()
            if value is not None and not isinstance(value, bool) and math.isfinite(float(value))
        }
        returns = {
            str(symbol): float(value)
            for symbol, value in (forward_returns[day] or {}).items()
            if value is not None and not isinstance(value, bool) and math.isfinite(float(value))
        }
        if factors and factors.keys() <= returns.keys():
            cohort = sorted(factors)
            aligned.append(
                (str(day), {s: factors[s] for s in cohort}, {s: returns[s] for s in cohort})
            )
    return aligned


def rank_ic_series(
    factor_values: Mapping[str, Mapping[str, float | None]],
    forward_returns: Mapping[str, Mapping[str, float | None]],
    *,
    min_names: int = 5,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for day, factors, returns in _finite_pairs(factor_values, forward_returns):
        if len(factors) < min_names:
            continue
        ic = _spearman(factors, returns)
        if ic is None or not math.isfinite(ic):
            continue
        records.append({"date": day, "rank_ic": _clean(ic), "n_symbols": len(factors)})
    return records


def _summary(values: Sequence[float]) -> dict[str, Any]:
    series = [float(v) for v in values if math.isfinite(float(v))]
    if not series:
        return {"n": 0, "mean": None, "std": None, "icir": None, "t_stat": None, "positive_ratio": None}
    arr = np.asarray(series, dtype=float)
    mean = float(arr.mean())
    std = float(arr.std(ddof=1)) if len(arr) > 1 else 0.0
    return {
        "n": len(series),
        "mean": _clean(mean),
        "std": _clean(std),
        "icir": _clean(mean / std) if std > 1e-12 else None,
        "t_stat": _clean(mean / (std / math.sqrt(len(arr)))) if std > 1e-12 and len(arr) > 1 else None,
        "positive_ratio": _clean(float((arr > 0).mean())),
    }


def _top_portfolio(
    factor_values: Mapping[str, Mapping[str, float | None]],
    forward_returns: Mapping[str, Mapping[str, float | None]],
    *,
    top_fraction: float = 0.2,
    cost_bps: float = 20.0,
) -> dict[str, Any]:
    if not 0 < top_fraction <= 1:
        raise ValueError("top_fraction must be in (0, 1]")
    aligned = _finite_pairs(factor_values, forward_returns)
    dates: list[str] = []
    gross: list[float] = []
    net: list[float] = []
    ew: list[float] = []
    turnover_values: list[float] = []
    previous: dict[str, float] | None = None
    for day, factors, returns in aligned:
        symbols = sorted(factors)
        ranked = sorted(symbols, key=lambda s: (-factors[s], s))
        k = max(1, int(math.ceil(len(ranked) * top_fraction)))
        chosen = ranked[:k]
        weight = 1.0 / len(chosen)
        weights = {symbol: weight for symbol in chosen}
        if previous is None:
            turnover = 1.0
        else:
            names = set(previous) | set(weights)
            turnover = 0.5 * sum(abs(weights.get(s, 0.0) - previous.get(s, 0.0)) for s in names)
        gross_ret = float(np.mean([returns[s] for s in chosen]))
        net_ret = gross_ret - turnover * (cost_bps / 10_000.0)
        dates.append(day)
        gross.append(gross_ret)
        net.append(net_ret)
        ew.append(float(np.mean([returns[s] for s in symbols])))
        turnover_values.append(turnover)
        previous = weights
    return {
        "dates": dates,
        "gross": gross,
        "net": net,
        "ew_pool": ew,
        "turnover": turnover_values,
        "top_fraction": top_fraction,
        "cost_bps": cost_bps,
    }


def _block_bootstrap_mean_ci(
    values: Sequence[float],
    *,
    block_size: int = 5,
    iterations: int = 500,
    seed: int = 42,
    alpha: float = 0.05,
) -> dict[str, Any] | None:
    series = [float(v) for v in values if math.isfinite(float(v))]
    n = len(series)
    if n == 0 or block_size < 1 or iterations < 1:
        return None
    if n < max(2, block_size):
        return None
    rng = random.Random(int(seed))
    block_count = int(math.ceil(n / block_size))
    samples: list[float] = []
    for _ in range(iterations):
        sample: list[float] = []
        for _block in range(block_count):
            start = rng.randint(0, max(0, n - block_size))
            sample.extend(series[start : start + block_size])
        sample = sample[:n]
        samples.append(sum(sample) / len(sample))
    samples.sort()
    low_index = max(0, int(math.floor((alpha / 2) * (iterations - 1))))
    high_index = min(iterations - 1, int(math.ceil((1 - alpha / 2) * (iterations - 1))))
    mean = sum(series) / n
    return {
        "status": "ok",
        "mean": _clean(mean),
        "ci_low": _clean(samples[low_index]),
        "ci_high": _clean(samples[high_index]),
        "confidence": _clean(1.0 - alpha, 4),
        "iterations": iterations,
        "block_size": block_size,
        "n_periods": n,
    }


def probabilistic_sharpe_ratio(
    returns: Sequence[float],
    *,
    benchmark_sr: float = 0.0,
) -> dict[str, Any]:
    series = [float(v) for v in returns if math.isfinite(float(v))]
    n = len(series)
    if n < 3:
        return {"status": "insufficient_sample", "n": n, "psr": None}
    arr = np.asarray(series, dtype=float)
    std = float(arr.std(ddof=1))
    if std <= 1e-15:
        return {"status": "degenerate_returns", "n": n, "psr": None}
    mean = float(arr.mean())
    sr = mean / std
    centered = arr - mean
    variance = float((centered**2).mean())
    skew = float((centered**3).mean() / variance**1.5) if variance > 0 else 0.0
    kurtosis = float((centered**4).mean() / variance**2) if variance > 0 else 3.0
    denom_term = 1.0 - skew * sr + ((kurtosis - 1.0) / 4.0) * sr * sr
    if denom_term <= 0:
        return {"status": "degenerate_moments", "n": n, "psr": None}
    statistic = (sr - benchmark_sr) * math.sqrt(n - 1) / math.sqrt(denom_term)
    psr = NormalDist().cdf(statistic)
    return {
        "status": "ok",
        "n": n,
        "sr_per_period": _clean(sr),
        "skewness": _clean(skew),
        "kurtosis": _clean(kurtosis),
        "psr": _clean(psr),
        "statistic": _clean(statistic),
    }


def deflated_sharpe_ratio(
    returns: Sequence[float],
    *,
    raw_trial_count: int,
    effective_independent_trials: int | None = None,
) -> dict[str, Any]:
    """DSR using the larger chosen trial count (effective if supplied else raw)."""

    if isinstance(raw_trial_count, bool) or not isinstance(raw_trial_count, int) or raw_trial_count < 1:
        raise ValueError("raw_trial_count must be a positive integer")
    if effective_independent_trials is not None:
        if (
            isinstance(effective_independent_trials, bool)
            or not isinstance(effective_independent_trials, int)
            or effective_independent_trials < 1
        ):
            raise ValueError("effective_independent_trials must be a positive integer or None")
    trials_used = effective_independent_trials or raw_trial_count
    base = probabilistic_sharpe_ratio(returns, benchmark_sr=0.0)
    if base.get("status") != "ok":
        return {**base, "raw_trial_count": raw_trial_count,
                "effective_independent_trials": effective_independent_trials,
                "dsr": None, "psr": base.get("psr")}
    n = int(base["n"])
    sr = float(base["sr_per_period"])
    skew = float(base["skewness"])
    kurtosis = float(base["kurtosis"])
    denom_term = 1.0 - skew * sr + ((kurtosis - 1.0) / 4.0) * sr * sr
    variance_sr = denom_term / (n - 1)
    normal = NormalDist()
    if trials_used <= 1:
        expected_max_sr = 0.0
    else:
        expected_max_sr = math.sqrt(max(0.0, variance_sr)) * (
            (1.0 - EULER_GAMMA) * normal.inv_cdf(1.0 - 1.0 / trials_used)
            + EULER_GAMMA * normal.inv_cdf(1.0 - 1.0 / (trials_used * math.e))
        )
    statistic = (sr - expected_max_sr) * math.sqrt(n - 1) / math.sqrt(denom_term)
    dsr = normal.cdf(statistic)
    return {
        "status": "ok",
        "n": n,
        "sr_per_period": base["sr_per_period"],
        "psr_zero_benchmark": base["psr"],
        "raw_trial_count": raw_trial_count,
        "effective_independent_trials": effective_independent_trials,
        "trials_used": trials_used,
        "trial_count_rule": (
            "effective_independent_trials supplied"
            if effective_independent_trials is not None
            else "raw_trial_count used as conservative count (no effective independent estimate supplied)"
        ),
        "expected_max_sharpe_under_trials": _clean(expected_max_sr),
        "dsr": _clean(dsr),
    }


def benjamini_hochberg(p_values: Sequence[float]) -> dict[str, Any]:
    values = [float(v) for v in p_values]
    if not values:
        raise ValueError("p_values must be non-empty")
    if any(not math.isfinite(v) or v < 0 or v > 1 for v in values):
        raise ValueError("p_values must be finite numbers in [0, 1]")
    m = len(values)
    order = sorted(range(m), key=lambda index: (values[index], index))
    q_values = [0.0] * m
    running = 1.0
    for rank in range(m, 0, -1):
        index = order[rank - 1]
        candidate = values[index] * m / rank
        running = min(running, candidate)
        q_values[index] = min(1.0, running)
    return {
        "method": "benjamini_hochberg",
        "m": m,
        "p_values": [_clean(v) for v in values],
        "q_values": [_clean(v) for v in q_values],
        "discoveries_q_le_0_10": sum(1 for q in q_values if q <= 0.10),
    }


def cpcv_plan(
    n_periods: int,
    *,
    n_groups: int = 6,
    n_test_groups: int = 2,
    purge_periods: int = 1,
    embargo_periods: int = 1,
) -> dict[str, Any]:
    if n_periods < 24:
        return {
            "status": "not_applicable",
            "reason": "insufficient_periods_for_cpcv",
            "n_periods": n_periods,
            "minimum_periods": 24,
        }
    if n_groups < 2 or n_test_groups < 1 or n_test_groups >= n_groups:
        raise ValueError("invalid CPCV group configuration")
    if purge_periods < 0 or embargo_periods < 0:
        raise ValueError("purge/embargo must be non-negative")
    group_size = n_periods // n_groups
    if group_size < 2:
        return {
            "status": "not_applicable",
            "reason": "group_size_too_small",
            "n_periods": n_periods,
            "n_groups": n_groups,
        }
    boundaries = [
        (index * group_size, (index + 1) * group_size if index < n_groups - 1 else n_periods)
        for index in range(n_groups)
    ]
    from itertools import combinations

    combinations_list = list(combinations(range(n_groups), n_test_groups))
    n_paths = len(combinations_list) * n_test_groups // n_groups
    splits = []
    for test_groups in combinations_list:
        test_set = set(test_groups)
        test_ranges = [boundaries[index] for index in sorted(test_set)]
        train_ranges = [boundaries[index] for index in range(n_groups) if index not in test_set]
        splits.append(
            {
                "test_groups": list(test_groups),
                "train_groups": [index for index in range(n_groups) if index not in test_set],
                "test_ranges": [list(item) for item in test_ranges],
                "train_ranges": [list(item) for item in train_ranges],
            }
        )
    return {
        "status": "ok",
        "n_periods": n_periods,
        "n_groups": n_groups,
        "n_test_groups": n_test_groups,
        "group_ranges": [list(item) for item in boundaries],
        "purge_periods": purge_periods,
        "embargo_periods": embargo_periods,
        "n_combinations": len(splits),
        "n_backtest_paths": int(n_paths),
        "splits": splits,
    }


def pbo_cscv(
    returns_by_trial: Mapping[str, Sequence[float]],
    *,
    n_blocks: int = 8,
) -> dict[str, Any]:
    from itertools import combinations

    trials = {str(key): [float(v) for v in values] for key, values in returns_by_trial.items()}
    if len(trials) < 2:
        return {"status": "not_applicable", "reason": "at_least_two_trials_required", "n_trials": len(trials)}
    lengths = {len(values) for values in trials.values()}
    if len(lengths) != 1:
        return {"status": "not_applicable", "reason": "unequal_trial_lengths"}
    n_periods = lengths.pop()
    if n_periods < 16:
        return {"status": "not_applicable", "reason": "insufficient_periods", "n_periods": n_periods}
    blocks = min(int(n_blocks), n_periods // 4)
    if blocks % 2 == 1:
        blocks -= 1
    if blocks < 4:
        return {"status": "not_applicable", "reason": "insufficient_blocks", "n_periods": n_periods}
    if any(not math.isfinite(v) for values in trials.values() for v in values):
        raise ValueError("trial returns must be finite")
    size = n_periods // blocks
    block_ranges = [
        (index * size, (index + 1) * size if index < blocks - 1 else n_periods)
        for index in range(blocks)
    ]

    def _sharpe(series: Sequence[float]) -> float:
        arr = np.asarray(series, dtype=float)
        std = float(arr.std(ddof=1))
        return float(arr.mean() / std) if std > 1e-15 else -1e9

    names = sorted(trials)
    half = blocks // 2
    below_median = 0
    total = 0
    for is_indices in combinations(range(blocks), half):
        is_set = set(is_indices)
        is_rows: list[int] = []
        oos_rows: list[int] = []
        for index, (start, end) in enumerate(block_ranges):
            (is_rows if index in is_set else oos_rows).extend(range(start, end))
        is_sharpes = {name: _sharpe([trials[name][i] for i in is_rows]) for name in names}
        selected = max(names, key=lambda name: (is_sharpes[name], name))
        oos_sharpes = {name: _sharpe([trials[name][i] for i in oos_rows]) for name in names}
        ordered_oos = sorted(names, key=lambda name: (-oos_sharpes[name], name))
        rank = ordered_oos.index(selected) + 1
        if rank > (len(names) + 1) / 2.0:
            below_median += 1
        total += 1
    return {
        "status": "ok",
        "pbo": _clean(below_median / total),
        "below_median_combinations": below_median,
        "n_combinations": total,
        "n_trials": len(names),
        "n_blocks": blocks,
        "n_periods": n_periods,
        "method": "CSCV",
    }


def _phase_summary(
    ic_records: Sequence[Mapping[str, Any]],
    *,
    n_phases: int = 3,
) -> dict[str, Any]:
    if not ic_records:
        return {"status": "insufficient_sample", "phases": []}
    n = len(ic_records)
    phases = []
    for index in range(n_phases):
        start = (index * n) // n_phases
        end = ((index + 1) * n) // n_phases
        chunk = ic_records[start:end]
        if not chunk:
            continue
        summary = _summary([row["rank_ic"] for row in chunk])
        phases.append(
            {
                "phase": index + 1,
                "start": chunk[0]["date"],
                "end": chunk[-1]["date"],
                **summary,
            }
        )
    return {"status": "ok", "n_phases": len(phases), "phases": phases}


def _exposures(
    factor_values: Mapping[str, Mapping[str, float | None]],
    *,
    sectors: Mapping[str, str] | None = None,
    market_caps: Mapping[str, float] | None = None,
    momentum_values: Mapping[str, Mapping[str, float | None]] | None = None,
) -> dict[str, Any]:
    report: dict[str, Any] = {"status": "ok"}
    aligned_dates = sorted(factor_values)
    if sectors:
        sector_tilts: dict[str, list[float]] = {}
        for day in aligned_dates:
            row = {
                str(s): float(v)
                for s, v in (factor_values[day] or {}).items()
                if v is not None and math.isfinite(float(v)) and str(s) in sectors
            }
            if len(row) < 3:
                continue
            series = pd.Series(row, dtype=float)
            std = float(series.std(ddof=0))
            if std <= 0:
                continue
            z = (series - float(series.mean())) / std
            for symbol, value in z.items():
                sector_tilts.setdefault(str(sectors[symbol]), []).append(float(value))
        if sector_tilts:
            means = {sector: sum(values) / len(values) for sector, values in sector_tilts.items()}
            max_sector = max(means, key=lambda key: (abs(means[key]), key))
            report["sector_exposure"] = {
                "max_abs_mean_z": _clean(means[max_sector]),
                "sector": max_sector,
                "mean_z_by_sector": {key: _clean(value) for key, value in sorted(means.items())},
            }
        else:
            report["sector_exposure"] = {"status": "insufficient_inputs"}
    else:
        report["sector_exposure"] = {"status": "insufficient_inputs", "reason": "sector_metadata_missing"}
    if market_caps:
        size_corrs: list[float] = []
        for day in aligned_dates:
            row = {
                str(s): float(v)
                for s, v in (factor_values[day] or {}).items()
                if v is not None and math.isfinite(float(v))
                and s in market_caps and float(market_caps[s]) > 0
            }
            if len(row) < 3:
                continue
            corr = _spearman(row, {s: math.log(float(market_caps[s])) for s in row})
            if corr is not None:
                size_corrs.append(corr)
        report["size_exposure"] = (
            {"mean_rank_corr_with_log_market_cap": _clean(sum(size_corrs) / len(size_corrs)),
             "n_periods": len(size_corrs)}
            if size_corrs
            else {"status": "insufficient_inputs"}
        )
    else:
        report["size_exposure"] = {"status": "insufficient_inputs", "reason": "market_cap_metadata_missing"}
    if momentum_values:
        momentum_corrs: list[float] = []
        for day in aligned_dates:
            if day not in momentum_values:
                continue
            factors = {
                str(s): float(v) for s, v in (factor_values[day] or {}).items()
                if v is not None and math.isfinite(float(v))
            }
            momentum = {
                str(s): float(v) for s, v in (momentum_values[day] or {}).items()
                if v is not None and math.isfinite(float(v))
            }
            corr = _spearman(factors, momentum)
            if corr is not None:
                momentum_corrs.append(corr)
        report["momentum_exposure"] = (
            {"mean_rank_corr_with_momentum": _clean(sum(momentum_corrs) / len(momentum_corrs)),
             "n_periods": len(momentum_corrs)}
            if momentum_corrs
            else {"status": "insufficient_inputs"}
        )
    else:
        report["momentum_exposure"] = {"status": "insufficient_inputs", "reason": "momentum_metadata_missing"}
    return report


def _reprice(portfolio: Mapping[str, Any], cost_bps: float) -> dict[str, Any]:
    """Reprice the same holdings under stress without repeating the selection."""
    net = [
        gross - turnover * (cost_bps / 10_000.0)
        for gross, turnover in zip(portfolio["gross"], portfolio["turnover"], strict=True)
    ]
    return {**portfolio, "net": net, "cost_bps": cost_bps}


def _portfolio_comparison(
    strategy: Mapping[str, Any],
    baseline: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    if baseline is None:
        return None
    baseline_days = set(baseline["dates"])
    dates = [day for day in strategy["dates"] if day in baseline_days]
    if not dates:
        return None
    by_day_strategy = dict(zip(strategy["dates"], strategy["net"]))
    by_day_baseline = dict(zip(baseline["dates"], baseline["net"]))
    deltas = [by_day_strategy[day] - by_day_baseline[day] for day in dates]
    summary = _summary(deltas)
    return {
        "n_periods": len(dates),
        "mean_per_period": summary["mean"],
        "t_stat": summary["t_stat"],
        "positive_ratio": summary["positive_ratio"],
        "cumulative_delta": _clean(float(np.prod([1.0 + d for d in deltas]) - 1.0)),
    }


def evaluate_factor_validation(
    *,
    factor_id: str,
    factor_values: Mapping[str, Mapping[str, float | None]],
    forward_returns: Mapping[str, Mapping[str, float | None]],
    momentum_values: Mapping[str, Mapping[str, float | None]] | None = None,
    benchmark_returns: Mapping[str, float | None] | None = None,
    sectors: Mapping[str, str] | None = None,
    market_caps: Mapping[str, float] | None = None,
    cost_bps: float = 20.0,
    stress_multipliers: Sequence[float] = (1.0, 2.0, 3.0),
    top_fraction: float = 0.2,
    quantiles: int = 5,
    n_phases: int = 3,
    bootstrap_iterations: int = 500,
    bootstrap_block_size: int = 5,
    seed: int = 42,
    raw_trial_count: int | None = None,
    effective_independent_trials: int | None = None,
    trial_returns: Mapping[str, Sequence[float]] | None = None,
    family_p_values: Sequence[float] | None = None,
    minimum_ic_periods: int = 24,
    sample_classification: str = "retrospective",
    data_seen_before: bool = True,
) -> dict[str, Any]:
    """Build the complete descriptive validation report; never auto-promotes."""

    if sample_classification not in {"retrospective", "untouched_holdout", "prospective"}:
        raise ValueError("unsupported sample_classification")
    if data_seen_before and sample_classification != "retrospective":
        raise ValueError("data_seen_before=True requires retrospective classification")
    ic_records = rank_ic_series(factor_values, forward_returns)
    ic_summary = _summary([row["rank_ic"] for row in ic_records])
    phases = _phase_summary(ic_records, n_phases=n_phases)
    by_year: dict[str, dict[str, Any]] = {}
    years = sorted({row["date"][:4] for row in ic_records})
    for year in years:
        rows = [row for row in ic_records if row["date"].startswith(year)]
        by_year[year] = _summary([row["rank_ic"] for row in rows])

    aligned = _finite_pairs(factor_values, forward_returns)
    quantile_dates: list[str] = []
    spreads: list[float] = []
    group_returns: dict[str, list[float]] = {f"Q{index + 1}": [] for index in range(quantiles)}
    for day, factors, returns in aligned:
        if len(factors) < max(quantiles, 3):
            continue
        ranked = sorted(factors, key=lambda s: (-factors[s], s))
        buckets: list[list[str]] = [[] for _ in range(quantiles)]
        for position, symbol in enumerate(ranked):
            bucket = min(quantiles - 1, int(position * quantiles / len(ranked)))
            buckets[bucket].append(symbol)
        means = [float(np.mean([returns[s] for s in bucket])) for bucket in buckets if bucket]
        if len(means) != quantiles:
            continue
        quantile_dates.append(day)
        for index, mean in enumerate(means):
            group_returns[f"Q{index + 1}"].append(mean)
        spreads.append(means[0] - means[-1])
    group_means = {key: float(np.mean(vals)) if vals else None for key, vals in group_returns.items()}
    spread_summary = _summary(spreads)
    spread_cumulative = _clean(float(np.prod([1.0 + s for s in spreads]) - 1.0)) if spreads else None
    monotonicity = None
    if all(value is not None for value in group_means.values()):
        ordered_means = {f"Q{index + 1}": group_means[f"Q{index + 1}"] for index in range(quantiles)}
        monotonicity = _spearman(
            {key: float(-index) for index, key in enumerate(ordered_means)},
            {key: float(value) for key, value in ordered_means.items()},
        )

    strategy = _top_portfolio(factor_values, forward_returns, top_fraction=top_fraction, cost_bps=cost_bps)
    ew_baseline = {
        "dates": strategy["dates"],
        "net": strategy["ew_pool"],
        "gross": strategy["ew_pool"],
    }
    momentum_portfolio = None
    if momentum_values is not None:
        momentum_portfolio = _top_portfolio(
            momentum_values, forward_returns, top_fraction=top_fraction, cost_bps=cost_bps
        )
    top_summary = _summary(strategy["net"])
    gross_summary = _summary(strategy["gross"])
    ew_summary = _summary(strategy["ew_pool"])
    vs_ew = _portfolio_comparison(strategy, ew_baseline)
    vs_momentum = _portfolio_comparison(strategy, momentum_portfolio)
    cost_stress = []
    for multiplier in stress_multipliers:
        stressed_cost = cost_bps * float(multiplier)
        scaled = _reprice(strategy, stressed_cost)
        vs_ew_scaled = _portfolio_comparison(scaled, ew_baseline)
        row = {
            "multiplier": _clean(multiplier, 4),
            "cost_bps": _clean(cost_bps * float(multiplier), 4),
            "mean_net_per_period": _summary(scaled["net"])["mean"],
            "mean_net_increment_vs_ew_pool": (
                vs_ew_scaled["mean_per_period"] if vs_ew_scaled is not None else None
            ),
        }
        if momentum_portfolio is not None:
            vs_momentum_scaled = _portfolio_comparison(scaled, _reprice(momentum_portfolio, stressed_cost))
            row["mean_net_increment_vs_simple_momentum"] = (
                vs_momentum_scaled["mean_per_period"] if vs_momentum_scaled is not None else None
            )
        cost_stress.append(row)
    deltas_ew = [
        net - ew for net, ew in zip(strategy["net"], strategy["ew_pool"])
    ]
    bootstrap = {
        "mean_rank_ic": _block_bootstrap_mean_ci(
            [row["rank_ic"] for row in ic_records],
            block_size=bootstrap_block_size,
            iterations=bootstrap_iterations,
            seed=seed,
        ),
        "mean_net_increment_vs_ew_pool": _block_bootstrap_mean_ci(
            deltas_ew,
            block_size=bootstrap_block_size,
            iterations=bootstrap_iterations,
            seed=seed,
        ),
    }
    if momentum_portfolio is not None:
        by_day_strategy = dict(zip(strategy["dates"], strategy["net"]))
        by_day_momentum = dict(zip(momentum_portfolio["dates"], momentum_portfolio["net"]))
        common_days = [day for day in strategy["dates"] if day in by_day_momentum]
        bootstrap["mean_net_increment_vs_simple_momentum"] = _block_bootstrap_mean_ci(
            [by_day_strategy[day] - by_day_momentum[day] for day in common_days],
            block_size=bootstrap_block_size,
            iterations=bootstrap_iterations,
            seed=seed,
        )
    coverage_values = [
        sum(1 for value in (factor_values[day] or {}).values() if value is not None and math.isfinite(float(value)))
        / max(1, len(factor_values[day] or {}))
        for day in sorted(factor_values)
    ]
    finite_returns = [
        math.isfinite(float(value)) for row in forward_returns.values() for value in (row or {}).values()
        if value is not None
    ]
    coverage = {
        "n_dates": len(factor_values),
        "mean_finite_ratio": _clean(sum(coverage_values) / len(coverage_values)) if coverage_values else None,
        "min_finite_ratio": _clean(min(coverage_values)) if coverage_values else None,
        "dates_with_sufficient_forward_returns": len(aligned),
        "unscored_dates": sorted(set(factor_values) - {day for day, _, _ in aligned}),
        "mean_valid_names": _clean(float(np.mean([len(f) for _, f, _ in aligned]))) if aligned else None,
        "finite_forward_return_ratio": _clean(sum(finite_returns) / len(finite_returns)) if finite_returns else None,
    }
    exposures = _exposures(
        factor_values, sectors=sectors, market_caps=market_caps, momentum_values=momentum_values
    )
    psr = probabilistic_sharpe_ratio(strategy["net"])
    dsr = (
        deflated_sharpe_ratio(
            strategy["net"],
            raw_trial_count=raw_trial_count,
            effective_independent_trials=effective_independent_trials,
        )
        if raw_trial_count is not None
        else {
            "status": "not_provided",
            "reason": "raw_trial_count_not_supplied",
            "dsr": None,
            "raw_trial_count": None,
            "effective_independent_trials": effective_independent_trials,
        }
    )
    pbo = (
        pbo_cscv(trial_returns)
        if trial_returns is not None
        else {"status": "not_applicable", "reason": "trial_returns_not_supplied", "pbo": None}
    )
    cpcv = cpcv_plan(len(strategy["dates"]))
    fdr = benjamini_hochberg(family_p_values) if family_p_values else {
        "status": "not_provided", "method": "benjamini_hochberg"
    }
    sufficient = len(ic_records) >= int(minimum_ic_periods)
    report = {
        "schema_version": REPORT_SCHEMA,
        "factor_id": factor_id,
        "research_only": True,
        "trade_ready": False,
        "auto_promotion_allowed": False,
        "sample": {
            "classification": sample_classification,
            "data_seen_before": bool(data_seen_before),
            "dates": len(aligned),
            "minimum_ic_periods": int(minimum_ic_periods),
            "uncertainty_recorded": not sufficient,
        },
        "status": "descriptive_complete" if sufficient else "insufficient_sample",
        "promotion_status": (
            "requires_preregistered_independent_evidence"
            if sufficient
            else "insufficient_sample_not_promotable"
        ),
        "rank_ic": {
            "summary": ic_summary,
            "phases": phases,
            "by_year": by_year,
            "periods": ic_records,
        },
        "quantile_spread": {
            "quantiles": quantiles,
            "spread_summary": spread_summary,
            "cumulative_spread": spread_cumulative,
            "group_mean_returns": {key: _clean(value) for key, value in group_means.items()},
            "monotonicity_spearman": _clean(monotonicity),
            "n_periods": len(quantile_dates),
        },
        "turnover": {
            "mean_turnover_per_period": _clean(float(np.mean(strategy["turnover"]))) if strategy["turnover"] else None,
            "n_periods": len(strategy["turnover"]),
        },
        "coverage": coverage,
        "exposures": exposures,
        "portfolio": {
            "top_fraction": top_fraction,
            "cost_bps": float(cost_bps),
            "net": top_summary,
            "gross": gross_summary,
            "equal_weight_pool": ew_summary,
            "net_increment_vs_ew_pool": vs_ew,
            "net_increment_vs_simple_momentum": vs_momentum,
            "cost_stress": cost_stress,
            "benchmark_returns_supplied": benchmark_returns is not None,
        },
        "uncertainty": {
            "block_bootstrap": bootstrap,
            "sample_sufficient": sufficient,
        },
        "statistics": {
            "psr": psr,
            "dsr": dsr,
            "pbo": pbo,
            "cpcv": cpcv,
            "fdr": fdr,
            "raw_trial_count": raw_trial_count,
            "effective_independent_trials": effective_independent_trials,
        },
        "caveats": [
            "Descriptive validation only; no alpha, tradability or promotion is implied.",
            "Static selected pools may carry survivorship/selection bias; PIT remains observation-cutoff only unless separately certified.",
        ],
    }
    assert_finite_json(report)
    return report
