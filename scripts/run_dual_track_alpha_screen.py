"""Dual-Track L1 Cross-Sectional Alpha Factor Screening & Walk-Forward OOS Audit.

Track A: US87 (us_selected_equities_v2) — OHLCV (36 factors) + PIT SEC Fundamentals (10 factors).
Track B: CN130 (cn_selected_equities_v3) — OHLCV (36 factors).

Governed by AGENTS.md (2026-12-16 Owner Personal Go-Live & Dual-Track Alpha Mining):
- Authoritative data source: src.data.research_slice.get_research_data_slice
- Strict execution realism: signal at close[t], executable return open[t+1] -> open[t+1+H]
- Non-overlapping 10-trading-day rebalance grid
- Realistic one-way transaction costs (US: 15 bps, CN: 20 bps)
- Strict Walk-Forward OOS factor selection & orthogonalization (train < year Y, test == year Y)
- research_only=True, trade_ready=False
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import scipy.stats as stats
import yaml
from sklearn.linear_model import Ridge

from src.data.research_slice import DataSliceRequest, get_research_data_slice
from src.research.factor_validation import complete_forward_returns, matured_training_dates

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "artifacts" / "research_studies" / "dual_track_alpha_l1_20261216"


def _load_pool_symbols(pool_yaml: Path) -> tuple[str, ...]:
    payload = yaml.safe_load(pool_yaml.read_text(encoding="utf-8"))
    syms = payload.get("symbols") or payload.get("candidate_symbols") or []
    return tuple(str(s).strip() for s in syms if str(s).strip())


def _compute_ohlcv_factors(df: pd.DataFrame) -> tuple[dict[str, pd.DataFrame], pd.DataFrame, pd.DataFrame]:
    """Compute 36 economically grounded OHLCV factors in wide (date x symbol) format."""
    df = df.copy()
    df["time"] = pd.to_datetime(df["time"])
    df = df.sort_values(["time", "symbol"])

    o = df.pivot(index="time", columns="symbol", values="open").astype(float)
    h = df.pivot(index="time", columns="symbol", values="high").astype(float)
    low = df.pivot(index="time", columns="symbol", values="low").astype(float)
    c = df.pivot(index="time", columns="symbol", values="close").astype(float)
    v = df.pivot(index="time", columns="symbol", values="volume").astype(float)

    ret1 = c.pct_change(fill_method=None)
    mkt_ret = ret1.mean(axis=1)
    excess_ret1 = ret1.sub(mkt_ret, axis=0)
    dollar_vol = (c * v).replace(0.0, np.nan)
    typical_px = (h + low + c) / 3.0

    # RSI-14
    delta = c.diff()
    gain = delta.clip(lower=0.0).rolling(14, min_periods=10).mean()
    loss = (-delta.clip(upper=0.0)).rolling(14, min_periods=10).mean()
    rs = gain / loss.replace(0.0, np.nan)
    rsi14 = 100.0 - (100.0 / (1.0 + rs))

    # ATR-14
    prev_c = c.shift(1)
    tr = np.maximum(h - low, np.maximum((h - prev_c).abs(), (low - prev_c).abs()))
    atr14 = tr.rolling(14, min_periods=10).mean()

    # Downside volatility (20d)
    neg_ret = ret1.clip(upper=0.0)
    down_vol20 = np.sqrt((neg_ret ** 2).rolling(20, min_periods=15).mean())

    # Rolling OBV slope proxy
    obv_step = np.sign(ret1.fillna(0.0)) * v.fillna(0.0)
    obv_20 = obv_step.rolling(20, min_periods=15).sum() / (v.rolling(20, min_periods=15).sum().replace(0.0, np.nan))

    # VWAP proxy 20d
    vwap20 = (typical_px * v).rolling(20, min_periods=15).sum() / v.rolling(20, min_periods=15).sum().replace(0.0, np.nan)

    # Overnight vs intraday
    overnight = (o / prev_c) - 1.0
    intraday = (c / o.replace(0.0, np.nan)) - 1.0

    # Rolling price-volume correlations
    pv_corr_20 = c.rolling(20, min_periods=15).corr(v)
    vol_chg = v.pct_change(fill_method=None).replace([np.inf, -np.inf], np.nan)
    rv_corr_20 = ret1.rolling(20, min_periods=15).corr(vol_chg)

    ret5 = c / c.shift(5) - 1.0
    ret10 = c / c.shift(10) - 1.0
    ret20 = c / c.shift(20) - 1.0
    ret60 = c / c.shift(60) - 1.0
    ret120 = c / c.shift(120) - 1.0
    vol10 = ret1.rolling(10, min_periods=8).std()
    vol20 = ret1.rolling(20, min_periods=15).std()
    vol60 = ret1.rolling(60, min_periods=45).std()
    idiovol20 = excess_ret1.rolling(20, min_periods=15).std()

    factors: dict[str, pd.DataFrame] = {
        # 1. Momentum & Trend (9)
        "mom_ret_5d": ret5,
        "mom_ret_10d": ret10,
        "mom_ret_20d": ret20,
        "mom_ret_60d": ret60,
        "mom_ret_120d": ret120,
        "mom_120_20_skip": (c.shift(20) / c.shift(120)) - 1.0,
        "mom_60_5_skip": (c.shift(5) / c.shift(60)) - 1.0,
        "mom_ma_ratio_20_60": (c.rolling(20, min_periods=15).mean() / c.rolling(60, min_periods=45).mean()) - 1.0,
        "mom_high_252d_ratio": c / h.rolling(252, min_periods=120).max(),
        # 2. Mean Reversion & Microstructure (7)
        "rev_5d": -ret5,
        "rev_10d": -ret10,
        "rev_close_to_high_20d": -(c / h.rolling(20, min_periods=15).max() - 1.0),
        "micro_close_pos_bar_5d": ((c - low) / (h - low).replace(0.0, np.nan)).rolling(5, min_periods=4).mean(),
        "micro_overnight_20d": overnight.rolling(20, min_periods=15).mean(),
        "micro_intraday_rev_20d": -intraday.rolling(20, min_periods=15).mean(),
        "rev_rsi14_inv": -(rsi14 - 50.0),
        # 3. Volatility & Tail Risk (7)
        "vol_low_20d": -vol20,
        "vol_low_60d": -vol60,
        "vol_ratio_10_60_inv": -(vol10 / vol60.replace(0.0, np.nan)),
        "vol_downside_20d_inv": -down_vol20,
        "vol_idiovol_20d_inv": -idiovol20,
        "vol_max_ret_20d_inv": -ret1.rolling(20, min_periods=15).max(),
        "vol_atr_pct_14_inv": -(atr14 / c.replace(0.0, np.nan)),
        # 4. Volume, Liquidity & PV Interaction (8)
        "liq_vol_ratio_5_20": (v.rolling(5, min_periods=4).mean() / v.rolling(20, min_periods=15).mean().replace(0.0, np.nan)) - 1.0,
        "liq_vol_ratio_20_60": (v.rolling(20, min_periods=15).mean() / v.rolling(60, min_periods=45).mean().replace(0.0, np.nan)) - 1.0,
        "liq_amihud_20d_inv": -(ret1.abs() / dollar_vol).rolling(20, min_periods=15).mean(),
        "pv_corr_20d_inv": -pv_corr_20,
        "pv_ret_vol_corr_20d_inv": -rv_corr_20,
        "pv_vwap_dev_20d_inv": -(c / vwap20 - 1.0),
        "liq_dollar_vol_20d_log": np.log(dollar_vol.rolling(20, min_periods=15).mean().clip(lower=1.0)),
        "pv_obv_flow_20d": obv_20,
        # 5. Risk-Adjusted Momentum & Path Quality (5)
        "qual_sharpe_20d": ret20 / vol20.replace(0.0, np.nan),
        "qual_sharpe_60d": ret60 / vol60.replace(0.0, np.nan),
        "qual_info_ratio_60d": excess_ret1.rolling(60, min_periods=45).mean() / excess_ret1.rolling(60, min_periods=45).std().replace(0.0, np.nan),
        "qual_path_eff_20d": ret20 / (ret1.abs().rolling(20, min_periods=15).sum().replace(0.0, np.nan)),
        "qual_skew_20d_inv": -ret1.rolling(20, min_periods=15).skew(),
    }

    # Replace infs with NaN
    for k, mat in factors.items():
        factors[k] = mat.replace([np.inf, -np.inf], np.nan)

    return factors, o, c


def _compute_us_pit_fundamentals(
    events_path: Path,
    dates: pd.DatetimeIndex,
    symbols: list[str],
    close_wide: pd.DataFrame,
) -> dict[str, pd.DataFrame]:
    """Build strict Point-in-Time (available_at <= trade_date) US fundamental factors."""
    if not events_path.is_file():
        raise FileNotFoundError("Required US fundamental events unavailable")

    sym_set = set(symbols)
    rows = []
    with events_path.open("r", encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if r.get("symbol") not in sym_set:
                continue
            val = r.get("value")
            if val is None or not math.isfinite(float(val)):
                continue
            avail = str(r.get("available_at", ""))[:10]
            fend = str(r.get("fiscal_period_end", ""))[:10]
            if not avail or not fend:
                continue
            rows.append((r["symbol"], r["field"], pd.Timestamp(avail), pd.Timestamp(fend), float(val), bool(r.get("is_quarterly"))))

    if not rows:
        return {}

    ev = pd.DataFrame(rows, columns=["symbol", "field", "available_at", "fiscal_period_end", "value", "is_quarterly"])
    ev = ev.sort_values(["symbol", "field", "available_at", "fiscal_period_end"])

    # For each (symbol, field), build a daily PIT series:
    # At each available_at date, take the latest fiscal_period_end reported up to that available_at
    # (preferring quarterly for flow YoY, and latest value for level/stock ratios).
    field_mats: dict[str, pd.DataFrame] = {}
    yoy_mats: dict[str, pd.DataFrame] = {}

    for field in ["revenue", "operating_income", "net_income", "diluted_eps", "stockholders_equity", "total_assets", "total_liabilities"]:
        sub = ev[ev["field"] == field]
        if sub.empty:
            continue
        mat = pd.DataFrame(np.nan, index=dates, columns=symbols, dtype=float)
        yoy = pd.DataFrame(np.nan, index=dates, columns=symbols, dtype=float)
        for sym, grp in sub.groupby("symbol"):
            # Latest known value at each available_at (dedup by available_at keeping newest fiscal_period_end)
            g_sorted = grp.sort_values(["available_at", "fiscal_period_end"])
            latest = g_sorted.groupby("available_at", as_index=True).last()["value"]
            # Reindex to daily dates with forward-fill ONLY AFTER available_at (strict PIT!)
            combined_idx = dates.union(latest.index).sort_values()
            s_daily = latest.reindex(combined_idx).ffill().reindex(dates)
            mat[sym] = s_daily

            # YoY growth using quarterly filings (comparing same fiscal period ~1 year prior, strictly known by available_at)
            if field in ("revenue", "operating_income", "diluted_eps"):
                q = g_sorted[g_sorted["is_quarterly"]]
                if len(q) >= 5:
                    # Keep latest revision per fiscal_period_end as of each available_at
                    q_dedup = q.drop_duplicates(subset=["fiscal_period_end"], keep="last").sort_values("fiscal_period_end")
                    fends = q_dedup["fiscal_period_end"].values
                    avails = q_dedup["available_at"].values
                    vals = q_dedup["value"].values
                    yoy_events = {}
                    for i in range(len(vals)):
                        # Find prior observation 320..410 days earlier in fiscal_period_end
                        cur_fend = pd.Timestamp(fends[i])
                        prev_idx = None
                        for j in range(i - 1, -1, -1):
                            diff_days = (cur_fend - pd.Timestamp(fends[j])).days
                            if 320 <= diff_days <= 410:
                                prev_idx = j
                                break
                            if diff_days > 410:
                                break
                        if prev_idx is not None:
                            denom = abs(vals[prev_idx]) + (0.5 if field == "diluted_eps" else 1e6)
                            growth = (vals[i] - vals[prev_idx]) / denom
                            yoy_events[pd.Timestamp(avails[i])] = float(np.clip(growth, -3.0, 5.0))
                    if yoy_events:
                        s_yoy = pd.Series(yoy_events).sort_index()
                        c_idx = dates.union(s_yoy.index).sort_values()
                        yoy[sym] = s_yoy.reindex(c_idx).ffill().reindex(dates)

        field_mats[field] = mat
        if field in ("revenue", "operating_income", "diluted_eps"):
            yoy_mats[field] = yoy

    pit_factors: dict[str, pd.DataFrame] = {}
    rev = field_mats.get("revenue")
    opinc = field_mats.get("operating_income")
    ni = field_mats.get("net_income")
    eps = field_mats.get("diluted_eps")
    eq = field_mats.get("stockholders_equity")
    assets = field_mats.get("total_assets")
    liab = field_mats.get("total_liabilities")

    if ni is not None and eq is not None:
        pit_factors["pit_roe"] = (ni / eq.where(eq > 0)).clip(-2.0, 2.0)
    if ni is not None and assets is not None:
        pit_factors["pit_roa"] = (ni / assets.where(assets > 0)).clip(-1.0, 1.0)
    if opinc is not None and rev is not None:
        pit_factors["pit_op_margin"] = (opinc / rev.where(rev > 0)).clip(-1.0, 1.0)
    if ni is not None and rev is not None:
        pit_factors["pit_net_margin"] = (ni / rev.where(rev > 0)).clip(-1.0, 1.0)
    if rev is not None and assets is not None:
        pit_factors["pit_asset_turnover"] = (rev / assets.where(assets > 0)).clip(0.0, 5.0)
    if liab is not None and assets is not None:
        pit_factors["pit_low_leverage"] = -(liab / assets.where(assets > 0)).clip(0.0, 2.0)
    if eps is not None:
        pit_factors["pit_earnings_yield"] = (eps / close_wide.replace(0.0, np.nan)).clip(-0.5, 0.5)
    if "revenue" in yoy_mats:
        pit_factors["pit_rev_growth_yoy"] = yoy_mats["revenue"]
    if "operating_income" in yoy_mats:
        pit_factors["pit_opinc_growth_yoy"] = yoy_mats["operating_income"]
    if "diluted_eps" in yoy_mats:
        pit_factors["pit_eps_growth_yoy"] = yoy_mats["diluted_eps"]

    for k, mat in pit_factors.items():
        pit_factors[k] = mat.replace([np.inf, -np.inf], np.nan)
    return pit_factors


def _cross_sectional_rank_z(mat: pd.DataFrame) -> pd.DataFrame:
    """Rank-normalize each row cross-sectionally to [-1, +1] (outlier-proof)."""
    ranks = mat.rank(axis=1, pct=True)
    return (ranks - 0.5) * 2.0


def _evaluate_single_factor(
    factor_mat: pd.DataFrame,
    fwd_open_ret: pd.DataFrame,
    rebal_dates: pd.DatetimeIndex,
    top_k: int,
    cost_bps_one_way: float,
) -> dict[str, Any]:
    """Evaluate one factor on non-overlapping rebalance dates with realistic execution & costs."""
    ics: list[tuple[pd.Timestamp, float]] = []
    q_spreads: list[float] = []
    q_means_all: list[list[float]] = []
    top_gross: list[float] = []
    top_net: list[float] = []
    ew_rets: list[float] = []
    turnovers: list[float] = []
    prev_holdings: set[str] = set()
    cost_rate = cost_bps_one_way / 10000.0

    missing: dict[str, list[str]] = {}
    for d in rebal_dates:
        if d not in factor_mat.index:
            continue
        fv = factor_mat.loc[d].dropna()
        if len(fv) < max(20, top_k * 2):
            continue
        rv = complete_forward_returns(fwd_open_ret, d, fv.index, missing)
        if rv is None:
            continue
        if fv.nunique() < 5:
            continue
        ic, _ = stats.spearmanr(fv, rv)
        if math.isfinite(ic):
            ics.append((d, float(ic)))

        # Quintiles
        try:
            q_bins = pd.qcut(fv.rank(method="first"), 5, labels=False)
            q_ret = [float(rv[q_bins == q].mean()) for q in range(5)]
            q_means_all.append(q_ret)
            q_spreads.append(q_ret[4] - q_ret[0])
        except ValueError:
            pass

        # Top-K long-only with realistic turnover cost
        selected = set(fv.nlargest(top_k).index)
        gross = float(rv.loc[list(selected)].mean())
        ew = float(rv.mean())
        if not prev_holdings:
            to = 1.0
        else:
            # One-way turnover = fraction of portfolio replaced
            to = len(selected - prev_holdings) / float(top_k)
        # Round-trip on changed portion = 2 * one_way * to (sell old + buy new)
        net = gross - (2.0 * cost_rate * to)
        prev_holdings = selected
        top_gross.append(gross)
        top_net.append(net)
        ew_rets.append(ew)
        turnovers.append(to)

    if len(ics) < 20:
        return {"valid": False, "n_periods": len(ics), "incomplete_labels": missing}

    ic_series = pd.Series([x[1] for x in ics], index=[x[0] for x in ics])
    mean_ic = float(ic_series.mean())
    std_ic = float(ic_series.std(ddof=1))
    icir = float(mean_ic / std_ic) if std_ic > 1e-8 else 0.0
    pos_rate = float((ic_series > 0).mean())

    # Annual fold IC breakdown (2022..2026)
    annual_ic: dict[str, float] = {}
    for yr in sorted(ic_series.index.year.unique()):
        if yr < 2022:
            continue
        yr_vals = ic_series[ic_series.index.year == yr]
        if len(yr_vals) >= 5:
            annual_ic[str(yr)] = round(float(yr_vals.mean()), 4)

    sign = 1.0 if mean_ic >= 0 else -1.0
    consistent_folds = sum(1 for v in annual_ic.values() if v * sign > 0)
    total_folds = len(annual_ic)

    # Portfolio metrics (25.2 10-day periods per year)
    periods_per_yr = 252.0 / 10.0
    net_s = pd.Series(top_net)
    ew_s = pd.Series(ew_rets)
    excess_s = net_s - ew_s
    ann_net_ret = float((1.0 + net_s).prod() ** (periods_per_yr / len(net_s)) - 1.0)
    ann_ew_ret = float((1.0 + ew_s).prod() ** (periods_per_yr / len(ew_s)) - 1.0)
    ann_excess = ann_net_ret - ann_ew_ret
    sharpe_net = float((net_s.mean() / net_s.std(ddof=1)) * math.sqrt(periods_per_yr)) if net_s.std(ddof=1) > 1e-8 else 0.0
    ir_excess = float((excess_s.mean() / excess_s.std(ddof=1)) * math.sqrt(periods_per_yr)) if excess_s.std(ddof=1) > 1e-8 else 0.0
    nav = (1.0 + net_s).cumprod()
    max_dd = float((nav / nav.cummax() - 1.0).min())
    avg_to = float(np.mean(turnovers)) if turnovers else 0.0

    # Quintile monotonicity
    if q_means_all:
        q_avg = np.mean(q_means_all, axis=0)
        mono_corr, _ = stats.spearmanr(np.arange(5), q_avg)
        q5_q1_ann = float(np.mean(q_spreads) * periods_per_yr)
    else:
        mono_corr, q5_q1_ann = 0.0, 0.0

    return {
        "valid": True,
        "incomplete_labels": missing,
        "n_periods": len(ics),
        "mean_rank_ic": round(mean_ic, 4),
        "ic_ir": round(icir, 4),
        "positive_ic_rate": round(pos_rate, 4),
        "annual_ic": annual_ic,
        "consistent_folds": consistent_folds,
        "total_folds": total_folds,
        "quintile_mono": round(float(mono_corr), 3),
        "q5_minus_q1_ann": round(q5_q1_ann, 4),
        "top_k_ann_net_ret": round(ann_net_ret, 4),
        "ew_pool_ann_ret": round(ann_ew_ret, 4),
        "top_k_ann_excess_net": round(ann_excess, 4),
        "top_k_sharpe_net": round(sharpe_net, 3),
        "top_k_ir_excess": round(ir_excess, 3),
        "top_k_max_dd": round(max_dd, 4),
        "avg_10d_turnover": round(avg_to, 3),
    }


def _directional_l1(results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Keep unsigned associations visible, but screen the portfolio actually measured."""
    ranked = []
    survivors = []
    rejected = {}
    for name, row in results.items():
        if row.get("valid") is not True:
            rejected[name] = ["insufficient_observations"]
            continue

        def finite(key):
            x = row.get(key)
            return type(x) in (float, int) and math.isfinite(x)

        if finite("ic_ir"):
            ranked.append({"factor": name, **row})
        checks = {
            "positive_ic": finite("mean_rank_ic") and row["mean_rank_ic"] > 0,
            "directional_icir": finite("ic_ir") and row["ic_ir"] >= 0.18,
            "consistent_years": finite("total_folds") and finite("consistent_folds")
            and max(3, row["total_folds"] - 1) <= row["consistent_folds"] <= row["total_folds"],
            "positive_spread": finite("q5_minus_q1_ann") and row["q5_minus_q1_ann"] > 0,
            "monotonicity": finite("quintile_mono") and row["quintile_mono"] > 0,
            "net_excess": finite("top_k_ann_excess_net") and row["top_k_ann_excess_net"] > 0,
        }
        failures = [label for label, ok in checks.items() if not ok]
        if failures:
            rejected[name] = failures
        else:
            survivors.append({"factor": name, **row})
    ranked.sort(key=lambda row: abs(row["ic_ir"]), reverse=True)
    survivors.sort(key=lambda row: row["ic_ir"], reverse=True)
    return {
        "l1_direction": "high_score_long",
        "l1_survivor_count": len(survivors),
        "l1_survivors": survivors,
        "l1_rejections": rejected,
        "top_15_by_abs_icir": ranked[:15],
    }


def _select_orthogonal_factors(
    train_scores: list[tuple[str, float, float]],
    ranked_factors: dict[str, pd.DataFrame],
    train_dates: pd.DatetimeIndex,
    max_corr: float = 0.60,
    max_k: int = 6,
) -> list[tuple[str, float, float]]:
    """Greedily pick highest-|ICIR| factors with pairwise rank correlation <= max_corr on train_dates."""
    selected: list[tuple[str, float, float]] = []
    selected_vecs: list[pd.Series] = []
    for name, icir, sign in train_scores:
        if len(selected) >= max_k:
            break
        mat = ranked_factors[name].reindex(train_dates)
        vec = mat.stack().dropna()
        if len(vec) < 200:
            continue
        is_dup = False
        for svec in selected_vecs:
            common = vec.index.intersection(svec.index)
            if len(common) >= 100:
                corr = float(vec.loc[common].corr(svec.loc[common]))
                if math.isfinite(corr) and abs(corr) > max_corr:
                    is_dup = True
                    break
        if not is_dup:
            selected.append((name, icir, sign))
            selected_vecs.append(vec)
    return selected


def _run_walk_forward_oos_models(
    factors: dict[str, pd.DataFrame],
    fwd_open_ret: pd.DataFrame,
    rebal_dates: pd.DatetimeIndex,
    top_k: int,
    cost_bps_one_way: float,
    oos_years: tuple[int, ...] = (2023, 2024, 2025, 2026),
    *,
    horizon: int = 10,
) -> dict[str, Any]:
    """Strictly Out-of-Sample Walk-Forward factor selection + Equal-Weight / IC-Weight / Ridge composites."""
    ranked = {name: _cross_sectional_rank_z(mat) for name, mat in factors.items()}
    cost_rate = cost_bps_one_way / 10000.0

    # Precompute per-date RankIC for every factor so train selection is fast and leak-free
    ic_table = pd.DataFrame(index=rebal_dates, columns=list(factors.keys()), dtype=float)
    for name, mat in factors.items():
        for d in rebal_dates:
            if d not in mat.index or d not in fwd_open_ret.index:
                continue
            f = mat.loc[d].dropna()
            r = complete_forward_returns(fwd_open_ret, d, f.index)
            if r is not None and len(f) >= 20 and f.nunique() >= 5:
                ic, _ = stats.spearmanr(f, r)
                if math.isfinite(ic):
                    ic_table.loc[d, name] = float(ic)

    model_names = ("ew_ortho_top6", "ic_weighted_ortho_top6", "ridge_ortho_top6")
    oos_returns: dict[str, list[tuple[pd.Timestamp, float, float, float]]] = {m: [] for m in model_names}
    prev_holdings: dict[str, set[str]] = {m: set() for m in model_names}
    fold_selections: dict[str, list[dict[str, Any]]] = {}

    missing: dict[str, list[str]] = {}
    purged: dict[str, list[str]] = {}
    for yr in oos_years:
        test_dates = rebal_dates[rebal_dates.year == yr]
        if len(test_dates) < 5:
            continue
        past = rebal_dates[rebal_dates.year < yr]
        train_dates = matured_training_dates(fwd_open_ret.index, past, test_dates[0], horizon)
        purged[str(yr)] = past.difference(train_dates).strftime("%Y-%m-%d").tolist()
        if len(train_dates) < 20:
            continue

        # 1. Rank factors strictly on train_dates (< yr)
        candidates: list[tuple[str, float, float]] = []
        for name in factors:
            s = ic_table.loc[train_dates, name].dropna()
            if len(s) < 20:
                continue
            m = float(s.mean())
            sd = float(s.std(ddof=1))
            if sd <= 1e-8:
                continue
            icir = m / sd
            # Require at least modest training signal (|ICIR| >= 0.15)
            if abs(icir) >= 0.15:
                candidates.append((name, abs(icir), 1.0 if m >= 0 else -1.0))

        candidates.sort(key=lambda x: x[1], reverse=True)
        selected = _select_orthogonal_factors(candidates, ranked, train_dates, max_corr=0.60, max_k=6)
        fold_selections[str(yr)] = [
            {"factor": n, "train_abs_icir": round(icir, 3), "orientation": int(sign)}
            for n, icir, sign in selected
        ]
        if not selected:
            continue

        # 2. Fit Ridge strictly on train_dates (< yr)
        X_train_rows, y_train_rows = [], []
        for d in train_dates:
            df_d = pd.DataFrame({n: ranked[n].loc[d] * sign for n, _, sign in selected}).dropna()
            r = complete_forward_returns(fwd_open_ret, d, df_d.index)
            if r is None:
                continue
            df_d["y"] = (r.rank(pct=True) - 0.5) * 2.0
            if len(df_d) >= 20:
                X_train_rows.append(df_d[[n for n, _, _ in selected]].values)
                y_train_rows.append(df_d["y"].values)

        ridge = None
        if X_train_rows:
            X_tr = np.vstack(X_train_rows)
            y_tr = np.concatenate(y_train_rows)
            ridge = Ridge(alpha=50.0, fit_intercept=False)
            ridge.fit(X_tr, y_tr)

        ic_weights = np.array([icir for _, icir, _ in selected], dtype=float)
        ic_weights = ic_weights / ic_weights.sum()

        # 3. Evaluate strictly OOS on test_dates (== yr)
        for d in test_dates:
            df_d = pd.DataFrame({n: ranked[n].loc[d] * sign for n, _, sign in selected})
            # Fill missing factor with neutral 0.0 only when at least half of selected factors exist
            valid_mask = df_d.notna().sum(axis=1) >= max(2, len(selected) // 2)
            df_d = df_d.loc[valid_mask].fillna(0.0)
            if len(df_d) < max(20, top_k * 2):
                continue
            rv = complete_forward_returns(fwd_open_ret, d, df_d.index, missing)
            if rv is None:
                continue
            ew_ret = float(rv.mean())

            scores_by_model = {
                "ew_ortho_top6": df_d.mean(axis=1),
                "ic_weighted_ortho_top6": pd.Series(df_d.values @ ic_weights, index=df_d.index),
            }
            if ridge is not None:
                scores_by_model["ridge_ortho_top6"] = pd.Series(ridge.predict(df_d.values), index=df_d.index)

            for m_name, sc in scores_by_model.items():
                sel = set(sc.nlargest(top_k).index)
                gross = float(rv.loc[list(sel)].mean())
                to = 1.0 if not prev_holdings[m_name] else len(sel - prev_holdings[m_name]) / float(top_k)
                net = gross - (2.0 * cost_rate * to)
                prev_holdings[m_name] = sel
                oos_returns[m_name].append((d, net, ew_ret, to))

    periods_per_yr = 252.0 / 10.0
    summaries: dict[str, Any] = {}
    for m_name, recs in oos_returns.items():
        if not recs:
            continue
        idx = pd.DatetimeIndex([x[0] for x in recs])
        net_s = pd.Series([x[1] for x in recs], index=idx)
        ew_s = pd.Series([x[2] for x in recs], index=idx)
        to_s = pd.Series([x[3] for x in recs], index=idx)
        ex_s = net_s - ew_s
        ann_net = float((1.0 + net_s).prod() ** (periods_per_yr / len(net_s)) - 1.0)
        ann_ew = float((1.0 + ew_s).prod() ** (periods_per_yr / len(ew_s)) - 1.0)
        sharpe = float((net_s.mean() / net_s.std(ddof=1)) * math.sqrt(periods_per_yr)) if net_s.std(ddof=1) > 1e-8 else 0.0
        ir_ex = float((ex_s.mean() / ex_s.std(ddof=1)) * math.sqrt(periods_per_yr)) if ex_s.std(ddof=1) > 1e-8 else 0.0
        nav = (1.0 + net_s).cumprod()
        max_dd = float((nav / nav.cummax() - 1.0).min())
        by_year = {}
        for yr in sorted(idx.year.unique()):
            ns = net_s[idx.year == yr]
            es = ew_s[idx.year == yr]
            by_year[str(yr)] = {
                "net_ret": round(float((1.0 + ns).prod() - 1.0), 4),
                "ew_ret": round(float((1.0 + es).prod() - 1.0), 4),
                "excess_ret": round(float((1.0 + ns).prod() - (1.0 + es).prod()), 4),
            }
        summaries[m_name] = {
            "oos_periods": len(recs),
            "oos_start": str(idx[0].date()),
            "oos_end": str(idx[-1].date()),
            "ann_net_ret": round(ann_net, 4),
            "ann_ew_pool_ret": round(ann_ew, 4),
            "ann_excess_net": round(ann_net - ann_ew, 4),
            "sharpe_net": round(sharpe, 3),
            "ir_excess": round(ir_ex, 3),
            "max_dd": round(max_dd, 4),
            "avg_10d_turnover": round(float(to_s.mean()), 3),
            "by_year": by_year,
        }

    return {"fold_selections": fold_selections, "oos_models": summaries,
            "purged_signals": purged, "incomplete_labels": missing}


def run_track(
    *,
    track_name: str,
    market: str,
    pool_id: str,
    pool_yaml: Path,
    cutoff: str,
    top_k: int,
    cost_bps_one_way: float,
    pit_events_path: Path | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    syms = _load_pool_symbols(pool_yaml)
    req = DataSliceRequest(
        market=market,
        pool_id=pool_id,
        symbols=syms,
        start_date="2021-01-04",
        end_date=cutoff,
        as_of_cutoff=cutoff,
    )
    res = get_research_data_slice(req, root=ROOT)
    if not res.is_ready or res.data is None:
        raise RuntimeError(f"{track_name} data slice blocked: {res.receipt.get('blocked_reasons')}")

    factors, open_wide, close_wide = _compute_ohlcv_factors(res.data)
    if pit_events_path is not None:
        pit_factors = _compute_us_pit_fundamentals(
            pit_events_path, close_wide.index, list(close_wide.columns), close_wide
        )
        if not pit_factors:
            raise ValueError("No usable fundamental factors in the selected window")
        factors.update(pit_factors)

    # Executable 10-day forward return: signal at close[t], buy open[t+1], sell open[t+11]
    horizon = 10
    fwd_open_ret = (open_wide.shift(-(horizon + 1)) / open_wide.shift(-1)) - 1.0

    # Non-overlapping 10-trading-day rebalance grid starting after 120-day warmup
    all_dates = close_wide.index
    rebal_dates = all_dates[120 : len(all_dates) - (horizon + 2) : horizon]

    factor_results: dict[str, Any] = {}
    for fname, fmat in factors.items():
        factor_results[fname] = _evaluate_single_factor(
            fmat, fwd_open_ret, rebal_dates, top_k=top_k, cost_bps_one_way=cost_bps_one_way
        )

    # Walk-Forward strictly OOS composite models (2023-2026)
    wf_oos = _run_walk_forward_oos_models(
        factors, fwd_open_ret, rebal_dates, top_k=top_k, cost_bps_one_way=cost_bps_one_way, horizon=horizon
    )

    elapsed = round(time.monotonic() - t0, 2)
    payload = {
        "schema_version": "1.0",
        "track": track_name,
        "market": market,
        "pool_id": pool_id,
        "symbol_count": len(syms),
        "cutoff": cutoff,
        "data_hash": res.receipt["data_hash"],
        "slice_id": res.receipt["slice_id"],
        "source_manifest_hashes": res.receipt["source_manifest_hashes"],
        "classification": "retrospective",
        "execution_model": f"signal_close_t -> open_t+1_to_open_t+{horizon+1}, non_overlapping_{horizon}d, top_{top_k}, one_way_cost_{cost_bps_one_way}bps",
        "rebalance_periods": len(rebal_dates),
        "total_factors_tested": len(factors),
        **_directional_l1(factor_results),
        "walk_forward_oos_2023_2026": wf_oos,
        "elapsed_seconds": elapsed,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "research_only": True,
        "trade_ready": False,
    }
    return payload


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if any((OUT_DIR / f).exists() for f in ("track_a_us87_l1.json", "track_b_cn130_l1.json")):
        raise FileExistsError("Preserve existing L1 receipts. Use an isolated study checkout.")
    us_res = run_track(
        track_name="track_a_us87_l1",
        market="us",
        pool_id="us_selected_equities_v2",
        pool_yaml=ROOT / "configs/research_universes/us_selected_equities_v2.yaml",
        cutoff="2026-11-19",
        top_k=10,
        cost_bps_one_way=15.0,
        pit_events_path=ROOT / "artifacts/autonomy-next/us-events-inspect/fundamentals/events.jsonl",
    )
    cn_res = run_track(
        track_name="track_b_cn130_l1",
        market="cn",
        pool_id="cn_selected_equities_v3",
        pool_yaml=ROOT / "configs/research_universes/cn_selected_equities_v3.yaml",
        cutoff="2026-11-27",
        top_k=10,
        cost_bps_one_way=20.0,
        pit_events_path=None,
    )

    for name, data in [("track_a_us87_l1.json", us_res), ("track_b_cn130_l1.json", cn_res)]:
        raw = json.dumps(data, sort_keys=True, indent=2)
        with (OUT_DIR / name).open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(raw)
        sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
        print(f"=== {data['track']} (elapsed={data['elapsed_seconds']}s, sha={sha}) ===")
        print(f"Tested {data['total_factors_tested']} factors across {data['rebalance_periods']} non-overlapping 10d periods -> {data['l1_survivor_count']} directional L1 screens passed (research only)")
        print("Top 8 associations by |ICIR| (diagnostic only):")
        for row in data["top_15_by_abs_icir"][:8]:
            print(
                f"  {row['factor']:26s} | IC={row['mean_rank_ic']:+.4f} | ICIR={row['ic_ir']:+.3f} "
                f"| Folds={row['consistent_folds']}/{row['total_folds']} | Mono={row['quintile_mono']:+.2f} "
                f"| Top10NetEx={row['top_k_ann_excess_net']:+.2%} | TO={row['avg_10d_turnover']:.2f}"
            )
        print("Strict Walk-Forward OOS Models (2023-2026, net of costs):")
        for mname, m in data["walk_forward_oos_2023_2026"]["oos_models"].items():
            print(
                f"  {mname:24s} | AnnNet={m['ann_net_ret']:+.2%} (EW={m['ann_ew_pool_ret']:+.2%}, Ex={m['ann_excess_net']:+.2%}) "
                f"| Sharpe={m['sharpe_net']:.2f} | IR={m['ir_excess']:+.2f} | MaxDD={m['max_dd']:.2%} | TO={m['avg_10d_turnover']:.2f}"
            )
        print()


if __name__ == "__main__":
    main()
