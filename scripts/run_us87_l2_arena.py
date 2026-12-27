"""Track A (US87) L2 Stress-Test & Champion-vs-Challenger Arena.

Evaluates Candidate A2 (+pv_corr_20d + pv_ret_vol_corr_20d + intraday_mom_20d
+ pit_asset_turnover + pit_net_margin) and Candidate A1 (OHLCV-only 3-factor)
on US87 (us_selected_equities_v2, 2021-01-04 to 2026-11-19) under:
  1. Hysteresis Buffer Band (H in [10, 15, 20, 25])
  2. Strictly Causal Regime & Volatility Risk-Budget Overlays
  3. Transaction Cost Stress (15, 25, 35 bps one-way)
  4. Head-to-Head vs Formal Champion US x1.3 on the exact overlapping window

Governance:
- Authoritative market data: src.data.research_slice.get_research_data_slice
- Strict execution realism: signal at close[t], executable return open[t+1] -> open[t+11]
- Non-overlapping 10-trading-day rebalance grid after 120d warmup
- Strictly causal regime/volatility overlays (no look-ahead)
- research_only=True, trade_ready=False
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import scipy.stats as stats

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.run_dual_track_alpha_screen import (
    _compute_ohlcv_factors,
    _compute_us_pit_fundamentals,
    _cross_sectional_rank_z,
    _load_pool_symbols,
)
from src.data.research_slice import DataSliceRequest, get_research_data_slice
from src.research.factor_validation import complete_forward_returns

OUT_PATH = (
    ROOT
    / "artifacts"
    / "research_studies"
    / "champion_challenger_20261216"
    / "us87_l2_challenger.json"
)
US_X1_3_PERF_PATH = (
    ROOT
    / "data"
    / "research"
    / "formal_model_runs"
    / "us_ranker"
    / "us_x1_3"
    / "us_x1_3-through-2026_11_19"
    / "performance.json"
)
US_X1_3_SUMMARY_PATH = (
    ROOT
    / "data"
    / "research"
    / "formal_model_runs"
    / "us_ranker"
    / "us_x1_3"
    / "us_x1_3-through-2026_11_19"
    / "summary.json"
)
POOL_YAML = ROOT / "configs" / "research_universes" / "us_selected_equities_v2.yaml"
PIT_EVENTS_PATH = ROOT / "artifacts" / "autonomy-next" / "us-events-inspect" / "fundamentals" / "events.jsonl"

HORIZON = 10
WARMUP_DAYS = 120
TOP_K = 10
PERIODS_PER_YEAR = 252.0 / HORIZON


def _build_composites(
    factors: dict[str, pd.DataFrame],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build Candidate A1 (3 OHLCV) and Candidate A2 (3 OHLCV + 2 PIT) rank-z composites."""
    f_pv_corr = _cross_sectional_rank_z(-factors["pv_corr_20d_inv"])
    f_pv_rv = _cross_sectional_rank_z(-factors["pv_ret_vol_corr_20d_inv"])
    f_intraday_mom = _cross_sectional_rank_z(-factors["micro_intraday_rev_20d"])
    f_pit_at = _cross_sectional_rank_z(factors["pit_asset_turnover"])
    f_pit_nm = _cross_sectional_rank_z(factors["pit_net_margin"])

    a1_list = [f_pv_corr, f_pv_rv, f_intraday_mom]
    a1_sum = sum(m.fillna(0.0) for m in a1_list)
    a1_cnt = sum(m.notna().astype(float) for m in a1_list)
    a1 = (a1_sum / a1_cnt.replace(0.0, np.nan)).where(a1_cnt >= 2)

    a2_list = [f_pv_corr, f_pv_rv, f_intraday_mom, f_pit_at, f_pit_nm]
    a2_sum = sum(m.fillna(0.0) for m in a2_list)
    a2_cnt = sum(m.notna().astype(float) for m in a2_list)
    # Require at least 3 of 5 factors valid so OHLCV-only names still score neutrally on missing PIT
    a2 = (a2_sum / a2_cnt.replace(0.0, np.nan)).where(a2_cnt >= 3)
    return a1, a2


def _compute_causal_regime_signals(close_wide: pd.DataFrame) -> pd.DataFrame:
    """Compute strictly causal regime and volatility state at close[t]."""
    ret1 = close_wide.pct_change(fill_method=None)
    ew_ret1 = ret1.mean(axis=1)
    ew_idx = (1.0 + ew_ret1.fillna(0.0)).cumprod()
    ew_ma100 = ew_idx.rolling(100, min_periods=60).mean()
    trend_above_ma100 = (ew_idx > ew_ma100).astype(float)

    ma60 = close_wide.rolling(60, min_periods=45).mean()
    valid_ma60 = close_wide.notna() & ma60.notna()
    above_ma60 = (close_wide > ma60) & valid_ma60
    breadth_ma60 = above_ma60.sum(axis=1) / valid_ma60.sum(axis=1).replace(0, np.nan)

    realized_ew_vol_20d = ew_ret1.rolling(20, min_periods=15).std(ddof=1) * math.sqrt(252.0)

    # Causal exposures
    exp_breadth = pd.Series(1.0, index=close_wide.index, dtype=float)
    exp_breadth = exp_breadth.mask(breadth_ma60 < 0.50, 0.70)
    exp_breadth = exp_breadth.mask(breadth_ma60 < 0.35, 0.30)

    exp_trend = pd.Series(1.0, index=close_wide.index, dtype=float)
    exp_trend = exp_trend.mask(ew_idx <= ew_ma100, 0.30)

    exp_vol18 = (0.18 / realized_ew_vol_20d.replace(0.0, np.nan)).clip(lower=0.0, upper=1.0).fillna(1.0)
    exp_combined = np.minimum(exp_breadth, exp_vol18)

    return pd.DataFrame(
        {
            "ew_idx": ew_idx,
            "ew_ma100": ew_ma100,
            "trend_above_ma100": trend_above_ma100,
            "breadth_ma60": breadth_ma60,
            "realized_ew_vol_20d": realized_ew_vol_20d,
            "exp_None": 1.0,
            "exp_Regime_Breadth": exp_breadth,
            "exp_Regime_TrendMA100": exp_trend,
            "exp_VolTarget_18": exp_vol18,
            "exp_Combined_RiskBudget": exp_combined,
        },
        index=close_wide.index,
    )


def _select_with_hysteresis(
    scores: pd.Series,
    prev_holdings: set[str],
    top_k: int,
    hysteresis_rank: int,
) -> list[str]:
    """Entry top-K; keep existing holdings while rank <= hysteresis_rank."""
    ordered = scores.sort_values(ascending=False)
    ranks = pd.Series(np.arange(1, len(ordered) + 1), index=ordered.index)

    kept = [s for s in ordered.index if s in prev_holdings and int(ranks.loc[s]) <= hysteresis_rank]
    if len(kept) > top_k:
        kept = kept[:top_k]

    selected = list(kept)
    selected_set = set(selected)
    for s in ordered.index:
        if len(selected) >= top_k:
            break
        if s not in selected_set:
            selected.append(s)
            selected_set.add(s)
    return selected


def _summarize_return_series(
    net_s: pd.Series,
    ew_s: pd.Series,
    to_s: pd.Series,
    exp_s: pd.Series,
    ic_s: pd.Series | None = None,
    q_mono: float | None = None,
) -> dict[str, Any]:
    """Compute standardized portfolio and year-by-year metrics."""
    n = len(net_s)
    if n < 5:
        return {"valid": False, "n_periods": n}

    ex_s = net_s - ew_s
    ann_net = float((1.0 + net_s).prod() ** (PERIODS_PER_YEAR / n) - 1.0)
    ann_ew = float((1.0 + ew_s).prod() ** (PERIODS_PER_YEAR / n) - 1.0)
    ann_ex = ann_net - ann_ew
    ann_vol = float(net_s.std(ddof=1) * math.sqrt(PERIODS_PER_YEAR))
    sharpe = float((net_s.mean() / net_s.std(ddof=1)) * math.sqrt(PERIODS_PER_YEAR)) if net_s.std(ddof=1) > 1e-12 else 0.0
    ir_ex = float((ex_s.mean() / ex_s.std(ddof=1)) * math.sqrt(PERIODS_PER_YEAR)) if ex_s.std(ddof=1) > 1e-12 else 0.0
    nav = (1.0 + net_s).cumprod()
    max_dd = float((nav / nav.cummax() - 1.0).min())
    calmar = float(ann_net / abs(max_dd)) if abs(max_dd) > 1e-8 else 0.0

    by_year: dict[str, dict[str, float]] = {}
    for yr in sorted(net_s.index.year.unique()):
        if yr < 2022:
            continue
        ns = net_s[net_s.index.year == yr]
        es = ew_s[ew_s.index.year == yr]
        if len(ns) == 0:
            continue
        yr_net = float((1.0 + ns).prod() - 1.0)
        yr_ew = float((1.0 + es).prod() - 1.0)
        by_year[str(yr)] = {
            "n_periods": int(len(ns)),
            "net_ret": round(yr_net, 4),
            "ew_ret": round(yr_ew, 4),
            "excess_ret": round(yr_net - yr_ew, 4),
        }

    out: dict[str, Any] = {
        "valid": True,
        "n_periods": int(n),
        "start_date": str(net_s.index[0].date()),
        "end_date": str(net_s.index[-1].date()),
        "ann_net_ret": round(ann_net, 4),
        "ew_ann_ret": round(ann_ew, 4),
        "ann_excess_net": round(ann_ex, 4),
        "ann_vol": round(ann_vol, 4),
        "net_sharpe": round(sharpe, 3),
        "ir_excess": round(ir_ex, 3),
        "max_dd": round(max_dd, 4),
        "calmar": round(calmar, 3),
        "avg_10d_turnover": round(float(to_s.mean()), 3),
        "avg_exposure": round(float(exp_s.mean()), 3),
        "by_year": by_year,
    }
    if ic_s is not None and len(ic_s) >= 5:
        m_ic = float(ic_s.mean())
        s_ic = float(ic_s.std(ddof=1))
        out["mean_rank_ic"] = round(m_ic, 4)
        out["ic_ir"] = round(m_ic / s_ic, 3) if s_ic > 1e-12 else 0.0
    if q_mono is not None:
        out["quintile_mono"] = round(float(q_mono), 3)
    return out


def _run_variant(
    score_mat: pd.DataFrame,
    fwd_open_ret: pd.DataFrame,
    rebal_dates: pd.DatetimeIndex,
    regime_df: pd.DataFrame,
    *,
    overlay: str,
    hysteresis_rank: int,
    cost_bps_one_way: float,
    top_k: int = TOP_K,
) -> tuple[dict[str, Any], pd.DataFrame]:
    """Run one strictly causal backtest variant."""
    exp_col = f"exp_{overlay}"
    cost_rate = cost_bps_one_way / 10000.0

    prev_weights: dict[str, float] = {}
    prev_holdings: set[str] = set()

    rows: list[dict[str, Any]] = []
    ics: list[tuple[pd.Timestamp, float]] = []
    q_means: list[list[float]] = []

    missing: dict[str, list[str]] = {}
    for d in rebal_dates:
        if d not in score_mat.index:
            continue
        sc = score_mat.loc[d].dropna()
        if len(sc) < max(20, top_k * 2):
            continue
        rv = complete_forward_returns(fwd_open_ret, d, sc.index, missing)
        if rv is None:
            continue
        if sc.nunique() < 5:
            continue

        ic, _ = stats.spearmanr(sc, rv)
        if math.isfinite(ic):
            ics.append((d, float(ic)))
        try:
            q_bins = pd.qcut(sc.rank(method="first"), 5, labels=False)
            q_means.append([float(rv[q_bins == q].mean()) for q in range(5)])
        except ValueError:
            pass

        selected = _select_with_hysteresis(sc, prev_holdings, top_k=top_k, hysteresis_rank=hysteresis_rank)
        exposure = float(regime_df.loc[d, exp_col])
        target_weights = {s: exposure / float(len(selected)) for s in selected}

        all_syms = set(prev_weights.keys()) | set(target_weights.keys())
        traded_notional = sum(abs(target_weights.get(s, 0.0) - prev_weights.get(s, 0.0)) for s in all_syms)
        one_way_to = 0.5 * traded_notional
        # Exact execution cost: one-way cost rate applied to every dollar bought or sold
        tx_cost = cost_rate * traded_notional

        gross_equity = float(rv.loc[selected].mean())
        gross_port = exposure * gross_equity
        net_port = gross_port - tx_cost
        ew_ret = float(rv.mean())

        prev_weights = target_weights
        prev_holdings = set(selected)

        rows.append(
            {
                "date": d,
                "gross_ret": gross_port,
                "net_ret": net_port,
                "ew_ret": ew_ret,
                "one_way_to": one_way_to,
                "tx_cost": tx_cost,
                "exposure": exposure,
                "holdings": selected,
            }
        )

    if not rows:
        raise ValueError(f"No complete US87 windows. Missing labels: {missing}")
    trace = pd.DataFrame(rows).set_index("date")
    ic_s = pd.Series([x[1] for x in ics], index=pd.DatetimeIndex([x[0] for x in ics]))
    q_mono = float(stats.spearmanr(np.arange(5), np.mean(q_means, axis=0))[0]) if q_means else 0.0

    summary = _summarize_return_series(
        trace["net_ret"],
        trace["ew_ret"],
        trace["one_way_to"],
        trace["exposure"],
        ic_s=ic_s,
        q_mono=q_mono,
    )
    summary["incomplete_labels"] = missing
    return summary, trace


def _evaluate_us_x1_3_head_to_head(
    challenger_traces: dict[str, pd.DataFrame],
) -> dict[str, Any]:
    """Compare formal US x1.3 champion vs L2 challengers on exact overlapping dates."""
    perf = json.loads(US_X1_3_PERF_PATH.read_text(encoding="utf-8"))
    formal_summary = json.loads(US_X1_3_SUMMARY_PATH.read_text(encoding="utf-8"))
    report = perf["report"]

    settled = [r for r in report if not r.get("provisional_mtm", False)]
    all_rows = report

    def _stats_from_formal_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
        dates = pd.DatetimeIndex([pd.Timestamp(r["date"]) for r in rows])
        rets = pd.Series([float(r["period_return"]) for r in rows], index=dates)
        qqq = pd.Series([float(r["benchmark_return"]) for r in rows], index=dates)
        tos = pd.Series([float(r.get("turnover", 0.0)) for r in rows], index=dates)
        n = len(rets)
        ann_net = float((1.0 + rets).prod() ** (PERIODS_PER_YEAR / n) - 1.0)
        ann_qqq = float((1.0 + qqq).prod() ** (PERIODS_PER_YEAR / n) - 1.0)
        ann_vol = float(rets.std(ddof=1) * math.sqrt(PERIODS_PER_YEAR))
        sharpe = float((rets.mean() / rets.std(ddof=1)) * math.sqrt(PERIODS_PER_YEAR)) if rets.std(ddof=1) > 1e-12 else 0.0
        nav = (1.0 + rets).cumprod()
        max_dd = float((nav / nav.cummax() - 1.0).min())
        by_year = {}
        for yr in sorted(dates.year.unique()):
            ns = rets[dates.year == yr]
            qs = qqq[dates.year == yr]
            by_year[str(yr)] = {
                "n_periods": int(len(ns)),
                "net_ret": round(float((1.0 + ns).prod() - 1.0), 4),
                "qqq_ret": round(float((1.0 + qs).prod() - 1.0), 4),
            }
        return {
            "n_periods": int(n),
            "start_date": str(dates[0].date()),
            "end_date": str(dates[-1].date()),
            "holding_end_last": str(rows[-1]["holding_end_date"]),
            "ann_net_ret": round(ann_net, 4),
            "qqq_ann_ret": round(ann_qqq, 4),
            "ann_vol": round(ann_vol, 4),
            "net_sharpe": round(sharpe, 3),
            "max_dd": round(max_dd, 4),
            "avg_10d_turnover": round(float(tos.mean()), 3),
            "by_year": by_year,
        }

    champ_settled = _stats_from_formal_rows(settled)
    champ_with_mtm = _stats_from_formal_rows(all_rows)

    # Exact overlapping window: signal dates from 2024-01-02 through last settled signal date (2026-10-23)
    # Note: challenger rebalance dates are on the US87 10-day grid; slice to [2024-01-02, 2026-11-06]
    win_start = pd.Timestamp(settled[0]["date"])
    win_end = pd.Timestamp(settled[-1]["holding_end_date"])

    challengers_overlap: dict[str, Any] = {}
    for name, tr in challenger_traces.items():
        sub = tr.loc[(tr.index >= win_start) & (tr.index <= win_end)]
        challengers_overlap[name] = _summarize_return_series(
            sub["net_ret"], sub["ew_ret"], sub["one_way_to"], sub["exposure"]
        )

    return {
        "overlap_window": {
            "start_date": str(win_start.date()),
            "end_date": str(win_end.date()),
            "methodology_note": (
                "US x1.3 formal trace uses adjusted_close[t]->adjusted_close[t+10] at 20bps*turnover "
                "on its 23-name/formal universe; US87 L2 Challengers use stricter open[t+1]->open[t+11] "
                "at 15bps one-way (30bps round-trip) on the 87-name selected universe."
            ),
        },
        "champion_us_x1_3_settled_69p": champ_settled,
        "champion_us_x1_3_with_provisional_mtm_70p": champ_with_mtm,
        "champion_formal_summary_metrics": {
            m["metric_id"]: m["value"]
            for m in formal_summary.get("metrics", [])
            if m.get("value") is not None
        },
        "challengers_on_overlap": challengers_overlap,
    }


def main() -> None:
    if OUT_PATH.exists():
        raise FileExistsError("Preserve existing L2 receipt. Use an isolated study checkout.")
    t0 = time.monotonic()
    syms = _load_pool_symbols(POOL_YAML)
    req = DataSliceRequest(
        market="us",
        pool_id="us_selected_equities_v2",
        symbols=syms,
        start_date="2021-01-04",
        end_date="2026-11-19",
        as_of_cutoff="2026-11-19",
    )
    res = get_research_data_slice(req, root=ROOT)
    if not res.is_ready or res.data is None:
        raise RuntimeError(f"US87 data slice blocked: {res.receipt.get('blocked_reasons')}")

    factors, open_wide, close_wide = _compute_ohlcv_factors(res.data)
    pit_factors = _compute_us_pit_fundamentals(
        PIT_EVENTS_PATH, close_wide.index, list(close_wide.columns), close_wide
    )
    factors.update(pit_factors)

    a1_score, a2_score = _build_composites(factors)
    regime_df = _compute_causal_regime_signals(close_wide)

    # Strict executable return: signal at close[t], buy open[t+1], sell open[t+11]
    fwd_open_ret = (open_wide.shift(-(HORIZON + 1)) / open_wide.shift(-1)) - 1.0
    all_dates = close_wide.index
    rebal_dates = all_dates[WARMUP_DAYS : len(all_dates) - (HORIZON + 2) : HORIZON]

    candidates = {"A2_ohlcv_plus_pit": a2_score, "A1_ohlcv_only": a1_score}

    # 1. Hysteresis Buffer Band sweep (15 bps one-way, no overlay)
    hysteresis_results: dict[str, dict[str, Any]] = {}
    traces: dict[str, pd.DataFrame] = {}
    for cname, smat in candidates.items():
        hysteresis_results[cname] = {}
        for h in (10, 15, 20, 25):
            key = f"{cname}__H{h}__None__15bps"
            summ, tr = _run_variant(
                smat, fwd_open_ret, rebal_dates, regime_df,
                overlay="None", hysteresis_rank=h, cost_bps_one_way=15.0
            )
            hysteresis_results[cname][f"H{h}"] = summ
            traces[key] = tr

    # Pick best H by NetSharpe on A2 (and evaluate overlays on H10, best H, and H20/H25)
    best_h_a2 = max((10, 15, 20, 25), key=lambda h: hysteresis_results["A2_ohlcv_plus_pit"][f"H{h}"]["net_sharpe"])
    best_h_a1 = max((10, 15, 20, 25), key=lambda h: hysteresis_results["A1_ohlcv_only"][f"H{h}"]["net_sharpe"])

    # 2. Causal Regime / Vol Risk-Budget Overlay matrix
    overlays = ("None", "Regime_Breadth", "Regime_TrendMA100", "VolTarget_18", "Combined_RiskBudget")
    overlay_results: dict[str, dict[str, Any]] = {}
    for cname, smat in candidates.items():
        h_grid = sorted({10, 20, best_h_a2 if cname == "A2_ohlcv_plus_pit" else best_h_a1})
        overlay_results[cname] = {}
        for h in h_grid:
            for ov in overlays:
                vkey = f"H{h}__{ov}"
                full_key = f"{cname}__{vkey}__15bps"
                summ, tr = _run_variant(
                    smat, fwd_open_ret, rebal_dates, regime_df,
                    overlay=ov, hysteresis_rank=h, cost_bps_one_way=15.0
                )
                overlay_results[cname][vkey] = summ
                traces[full_key] = tr

    # Identify top A2 and A1 variants by NetSharpe (and lowest MaxDD among Sharpe > 1.1)
    a2_all = overlay_results["A2_ohlcv_plus_pit"]
    best_a2_key = max(a2_all.keys(), key=lambda k: a2_all[k]["net_sharpe"])
    best_a2_h = int(best_a2_key.split("__")[0][1:])
    best_a2_ov = best_a2_key.split("__")[1]

    a1_all = overlay_results["A1_ohlcv_only"]
    best_a1_key = max(a1_all.keys(), key=lambda k: a1_all[k]["net_sharpe"])
    best_a1_h = int(best_a1_key.split("__")[0][1:])
    best_a1_ov = best_a1_key.split("__")[1]

    # 3. Transaction Cost Stress (15, 25, 35 bps one-way) on key variants
    cost_stress_specs = [
        ("A2_baseline_H10_None", a2_score, 10, "None"),
        (f"A2_hyst_H{best_h_a2}_None", a2_score, best_h_a2, "None"),
        (f"A2_best_{best_a2_key}", a2_score, best_a2_h, best_a2_ov),
        (f"A2_H{best_h_a2}_Combined_RiskBudget", a2_score, best_h_a2, "Combined_RiskBudget"),
        (f"A1_best_{best_a1_key}", a1_score, best_a1_h, best_a1_ov),
    ]
    # Deduplicate by name
    seen_specs: set[str] = set()
    cost_stress_results: dict[str, dict[str, Any]] = {}
    for label, smat, h, ov in cost_stress_specs:
        if label in seen_specs:
            continue
        seen_specs.add(label)
        cost_stress_results[label] = {}
        for bps in (15.0, 25.0, 35.0):
            summ, _ = _run_variant(
                smat, fwd_open_ret, rebal_dates, regime_df,
                overlay=ov, hysteresis_rank=h, cost_bps_one_way=bps
            )
            cost_stress_results[label][f"{int(bps)}bps"] = summ

    # 4. Head-to-Head vs Formal Champion US x1.3
    h2h_traces = {
        "A2_H10_None": traces["A2_ohlcv_plus_pit__H10__None__15bps"],
        f"A2_H{best_h_a2}_None": traces[f"A2_ohlcv_plus_pit__H{best_h_a2}__None__15bps"],
        f"A2_best_{best_a2_key}": traces[f"A2_ohlcv_plus_pit__{best_a2_key}__15bps"],
        f"A2_H{best_h_a2}_Combined_RiskBudget": traces[f"A2_ohlcv_plus_pit__H{best_h_a2}__Combined_RiskBudget__15bps"],
        f"A1_best_{best_a1_key}": traces[f"A1_ohlcv_only__{best_a1_key}__15bps"],
    }
    head_to_head = _evaluate_us_x1_3_head_to_head(h2h_traces)

    # 5. Latest Rebalance Date & Latest Cutoff Snapshot
    last_rebal_date = rebal_dates[-1]
    latest_cutoff_date = all_dates[-1]

    def _snapshot_at(dt: pd.Timestamp) -> dict[str, Any]:
        reg = regime_df.loc[dt]
        a2_ranked = a2_score.loc[dt].dropna().sort_values(ascending=False)
        a2_top = a2_ranked.head(TOP_K)
        a2_backup = a2_ranked.iloc[TOP_K : TOP_K + 5]
        a1_top = a1_score.loc[dt].dropna().sort_values(ascending=False).head(TOP_K)
        return {
            "date": str(dt.date()),
            "causal_regime": {
                "breadth_ma60": round(float(reg["breadth_ma60"]), 4),
                "ew_above_ma100": bool(reg["trend_above_ma100"] > 0.5),
                "realized_ew_vol_20d": round(float(reg["realized_ew_vol_20d"]), 4),
                "exp_Regime_Breadth": round(float(reg["exp_Regime_Breadth"]), 3),
                "exp_Regime_TrendMA100": round(float(reg["exp_Regime_TrendMA100"]), 3),
                "exp_VolTarget_18": round(float(reg["exp_VolTarget_18"]), 3),
                "exp_Combined_RiskBudget": round(float(reg["exp_Combined_RiskBudget"]), 3),
            },
            "a2_top10": [
                {"symbol": sym, "rank_z_score": round(float(val), 4)}
                for sym, val in a2_top.items()
            ],
            "a2_backup_queue": [
                {"symbol": sym, "rank_z_score": round(float(val), 4)}
                for sym, val in a2_backup.items()
            ],
            "a1_top10": [
                {"symbol": sym, "rank_z_score": round(float(val), 4)}
                for sym, val in a1_top.items()
            ],
        }

    latest_snapshots = {
        "last_full_horizon_rebalance": _snapshot_at(last_rebal_date),
        "latest_cutoff_signal": _snapshot_at(latest_cutoff_date),
    }

    elapsed = round(time.monotonic() - t0, 2)
    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "study": "track_a_us87_l2_arena",
        "market": "us",
        "pool_id": "us_selected_equities_v2",
        "symbol_count": len(syms),
        "date_range": {"start": "2021-01-04", "end": "2026-11-19"},
        "cutoff": "2026-11-19",
        "slice_id": res.receipt["slice_id"],
        "data_hash": res.receipt["data_hash"],
        "source_manifest_hashes": res.receipt["source_manifest_hashes"],
        "execution_model": {
            "signal_time": "close[t]",
            "return_window": "open[t+1] -> open[t+11]",
            "rebalance_grid": f"non_overlapping_{HORIZON}d_after_{WARMUP_DAYS}d_warmup",
            "rebalance_periods": int(len(rebal_dates)),
            "top_k": TOP_K,
            "default_one_way_cost_bps": 15.0,
            "cash_return": 0.0,
        },
        "candidates": {
            "A1_ohlcv_only": ["+pv_corr_20d", "+pv_ret_vol_corr_20d", "+intraday_mom_20d"],
            "A2_ohlcv_plus_pit": [
                "+pv_corr_20d",
                "+pv_ret_vol_corr_20d",
                "+intraday_mom_20d",
                "+pit_asset_turnover",
                "+pit_net_margin",
            ],
        },
        "hysteresis_sweep_15bps": hysteresis_results,
        "overlay_matrix_15bps": overlay_results,
        "best_variants_by_sharpe": {
            "A2_best_hysteresis_only": f"H{best_h_a2}",
            "A2_best_overall": best_a2_key,
            "A1_best_hysteresis_only": f"H{best_h_a1}",
            "A1_best_overall": best_a1_key,
        },
        "transaction_cost_stress": cost_stress_results,
        "head_to_head_vs_us_x1_3": head_to_head,
        "latest_snapshots": latest_snapshots,
        "elapsed_seconds": elapsed,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "research_only": True,
        "trade_ready": False,
    }

    payload["classification"] = "retrospective"
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, sort_keys=True, indent=2, allow_nan=False)
    with OUT_PATH.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(raw)
    sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]

    # Print crisp console summary
    print(f"=== Track A (US87) L2 Arena Complete (elapsed={elapsed}s, sha={sha}) ===")
    print(f"Artifact: {OUT_PATH}")
    print(f"Slice: {payload['slice_id']} | DataHash: {payload['data_hash'][:16]}... | Periods: {len(rebal_dates)}")
    print("\n--- 1. Hysteresis Sweep (15 bps, No Overlay) ---")
    for cname in ("A2_ohlcv_plus_pit", "A1_ohlcv_only"):
        print(f"[{cname}]")
        for h in (10, 15, 20, 25):
            m = hysteresis_results[cname][f"H{h}"]
            print(
                f"  H={h:2d} | AnnNet={m['ann_net_ret']:+.2%} (Ex={m['ann_excess_net']:+.2%}) "
                f"| Sharpe={m['net_sharpe']:.3f} | MaxDD={m['max_dd']:.2%} | TO={m['avg_10d_turnover']:.3f}"
            )

    print("\n--- 2. Causal Regime / Vol Overlays (15 bps) ---")
    for cname in ("A2_ohlcv_plus_pit", "A1_ohlcv_only"):
        print(f"[{cname}]")
        for k, m in overlay_results[cname].items():
            yr22 = m["by_year"].get("2022", {}).get("net_ret", float("nan"))
            yr26 = m["by_year"].get("2026", {}).get("net_ret", float("nan"))
            print(
                f"  {k:28s} | AnnNet={m['ann_net_ret']:+.2%} (Ex={m['ann_excess_net']:+.2%}) "
                f"| Sharpe={m['net_sharpe']:.3f} | MaxDD={m['max_dd']:.2%} | TO={m['avg_10d_turnover']:.3f} "
                f"| Exp={m['avg_exposure']:.2f} | 2022={yr22:+.2%} | 2026={yr26:+.2%}"
            )

    print("\n--- 3. Transaction Cost Stress ---")
    for label, row in cost_stress_results.items():
        parts = [
            f"{bps}: Net={m['ann_net_ret']:+.2%}, Sh={m['net_sharpe']:.3f}, DD={m['max_dd']:.2%}"
            for bps, m in row.items()
        ]
        print(f"  {label:32s} | " + " || ".join(parts))

    print("\n--- 4. Head-to-Head vs Formal Champion US x1.3 (2024-01-02 to 2026-11-06) ---")
    c69 = head_to_head["champion_us_x1_3_settled_69p"]
    c70 = head_to_head["champion_us_x1_3_with_provisional_mtm_70p"]
    print(
        f"  CHAMPION US x1.3 (69p settled)  | AnnNet={c69['ann_net_ret']:+.2%} | Sharpe={c69['net_sharpe']:.3f} "
        f"| MaxDD={c69['max_dd']:.2%} | TO={c69['avg_10d_turnover']:.3f} | QQQ={c69['qqq_ann_ret']:+.2%}"
    )
    print(
        f"  CHAMPION US x1.3 (70p w/ MTM)   | AnnNet={c70['ann_net_ret']:+.2%} | Sharpe={c70['net_sharpe']:.3f} "
        f"| MaxDD={c70['max_dd']:.2%} | TO={c70['avg_10d_turnover']:.3f}"
    )
    for k, m in head_to_head["challengers_on_overlap"].items():
        print(
            f"  CHALLENGER {k:20s} | AnnNet={m['ann_net_ret']:+.2%} (EW={m['ew_ann_ret']:+.2%}) "
            f"| Sharpe={m['net_sharpe']:.3f} | MaxDD={m['max_dd']:.2%} | TO={m['avg_10d_turnover']:.3f}"
        )

    print("\n--- 5. Latest Cutoff Snapshot (2026-11-19) ---")
    snap = latest_snapshots["latest_cutoff_signal"]
    print("  Causal Regime:", snap["causal_regime"])
    print("  A2 Top-10:", [x["symbol"] for x in snap["a2_top10"]])


if __name__ == "__main__":
    main()
