"""Track B (CN130) L2 Stress-Test & Shadow Candidate Arena.

Stress-tests the L1 surviving structural anomaly on CN130 (`cn_selected_equities_v3`):
- Core signal: Anti-Crowding (`-log(20d Dollar Volume)`)
- Stress 1: Liquidity Floor (exclude bottom 0%, 10%, 20% lowest dollar-volume tail)
- Stress 2: Hysteresis Buffer Band (Top-10 entry, hold until rank > H in [10, 15, 20, 25])
- Stress 3: Transaction Cost Stress (20, 30, 40 bps one-way)
- Stress 4: Causal Market Breadth Risk-Budget (`% CN130 close > MA60` < 30% -> 40% invested, else 100%)
- Stress 5: High Idiosyncratic Volatility Filter (exclude top 20% highest 20d idiovol)

Strict execution realism: signal at close[t], executable return open[t+1] -> open[t+11],
non-overlapping 10-day rebalance grid, 0% cash return, research_only=True, trade_ready=False.
"""

from __future__ import annotations

import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from scripts.run_dual_track_alpha_screen import _compute_ohlcv_factors, _load_pool_symbols
from src.data.research_slice import DataSliceRequest, get_research_data_slice
from src.research.factor_validation import complete_forward_returns
from src.research.cn130_l2_selection import (
    build_latest_snapshot,
    filtered_eligible_symbols,
    select_with_hysteresis,
)

ROOT = Path(__file__).resolve().parents[1]
OUT_PATH = ROOT / "artifacts/research_studies/champion_challenger_20261216/cn130_l2_challenger.json"


def _run_sim(
    *,
    score_mat: pd.DataFrame,
    dollar_vol_20d: pd.DataFrame,
    idiovol_20d: pd.DataFrame,
    breadth_ma60: pd.Series,
    fwd_open_ret: pd.DataFrame,
    rebal_dates: pd.DatetimeIndex,
    top_k: int = 10,
    hold_rank: int = 10,
    liq_floor_pct: float = 0.0,
    exclude_top_idiovol_pct: float = 0.0,
    use_breadth_overlay: bool = False,
    cost_bps_one_way: float = 20.0,
) -> tuple[dict[str, Any], dict[str, Any]]:
    cost_rate = cost_bps_one_way / 10000.0
    prev_holdings: list[str] = []
    last_rebalance_date: pd.Timestamp | None = None
    recs: list[tuple[pd.Timestamp, float, float, float, float]] = []

    missing: dict[str, list[str]] = {}
    for d in rebal_dates:
        if d not in score_mat.index:
            continue
        sc = score_mat.loc[d].dropna()
        dv = dollar_vol_20d.loc[d].dropna()
        iv = idiovol_20d.loc[d].dropna()
        common = sc.index.intersection(dv.index)
        if len(common) < max(25, top_k * 2):
            continue

        eligible = filtered_eligible_symbols(
            score=sc.loc[common],
            dollar_vol_20d=dv,
            idiovol_20d=iv,
            liq_floor_pct=liq_floor_pct,
            exclude_top_idiovol_pct=exclude_top_idiovol_pct,
            top_k=top_k,
        ).intersection(common)
        if len(eligible) < top_k:
            continue

        ranked = sc.loc[eligible]
        selection = select_with_hysteresis(
            ranked,
            prior_holdings=prev_holdings,
            top_k=top_k,
            hysteresis_rank=hold_rank,
        )
        selected = list(selection.selected)
        if len(selected) < top_k:
            continue

        exp = 1.0
        if use_breadth_overlay:
            b = float(breadth_ma60.loc[d]) if d in breadth_ma60.index and math.isfinite(breadth_ma60.loc[d]) else 0.5
            exp = 0.40 if b < 0.30 else 1.0

        r = complete_forward_returns(fwd_open_ret, d, common, missing)
        if r is None:
            continue
        ew_ret = float(r.mean())
        gross_stock = float(r.loc[selected].mean())
        to = 1.0 if not prev_holdings else len(set(selected) - set(prev_holdings)) / float(top_k)
        net = exp * gross_stock - (2.0 * cost_rate * to * exp)
        prev_holdings = selected
        last_rebalance_date = d
        recs.append((d, net, ew_ret, to, exp))

    if not recs:
        raise ValueError(f"No complete CN130 windows. Missing labels: {missing}")
    periods_per_yr = 252.0 / 10.0
    idx = pd.DatetimeIndex([x[0] for x in recs])
    net_s = pd.Series([x[1] for x in recs], index=idx)
    ew_s = pd.Series([x[2] for x in recs], index=idx)
    to_s = pd.Series([x[3] for x in recs], index=idx)
    exp_s = pd.Series([x[4] for x in recs], index=idx)
    ex_s = net_s - ew_s

    ann_net = float((1.0 + net_s).prod() ** (periods_per_yr / len(net_s)) - 1.0)
    ann_ew = float((1.0 + ew_s).prod() ** (periods_per_yr / len(ew_s)) - 1.0)
    sharpe = float((net_s.mean() / net_s.std(ddof=1)) * math.sqrt(periods_per_yr)) if net_s.std(ddof=1) > 1e-8 else 0.0
    ir_ex = float((ex_s.mean() / ex_s.std(ddof=1)) * math.sqrt(periods_per_yr)) if ex_s.std(ddof=1) > 1e-8 else 0.0
    nav = (1.0 + net_s).cumprod()
    max_dd = float((nav / nav.cummax() - 1.0).min())

    by_year = {}
    for yr in sorted(idx.year.unique()):
        if yr < 2022:
            continue
        ns = net_s[idx.year == yr]
        es = ew_s[idx.year == yr]
        by_year[str(yr)] = {
            "net_ret": round(float((1.0 + ns).prod() - 1.0), 4),
            "ew_ret": round(float((1.0 + es).prod() - 1.0), 4),
            "excess_ret": round(float((1.0 + ns).prod() - (1.0 + es).prod()), 4),
        }

    # Latest snapshot uses exactly the same filters and hysteresis rule as the
    # simulated rebalance, continuing from the final backtest holdings.
    last_d = score_mat.index[-1]
    last_breadth = (
        float(breadth_ma60.loc[last_d])
        if use_breadth_overlay and last_d in breadth_ma60.index and math.isfinite(breadth_ma60.loc[last_d])
        else 0.5
    )
    latest_exposure = 0.40 if use_breadth_overlay and last_breadth < 0.30 else 1.0
    latest_snapshot = build_latest_snapshot(
        scores=score_mat.loc[last_d],
        dollar_vol_20d=dollar_vol_20d.loc[last_d],
        idiovol_20d=idiovol_20d.loc[last_d],
        prior_holdings=prev_holdings,
        prior_rebalance_date=None if last_rebalance_date is None else str(last_rebalance_date.date()),
        as_of_date=str(last_d.date()),
        top_k=top_k,
        hysteresis_rank=hold_rank,
        liq_floor_pct=liq_floor_pct,
        exclude_top_idiovol_pct=exclude_top_idiovol_pct,
        use_breadth_overlay=use_breadth_overlay,
        exposure_dial=latest_exposure,
    )
    latest_snapshot["breadth_ma60"] = round(
        float(breadth_ma60.loc[last_d]) if last_d in breadth_ma60.index and math.isfinite(breadth_ma60.loc[last_d]) else 0.5,
        4,
    )

    metrics = {
        "n_periods": len(recs),
        "incomplete_labels": missing,
        "start_date": str(idx[0].date()),
        "end_date": str(idx[-1].date()),
        "ann_net_ret": round(ann_net, 4),
        "ew_pool_ann_ret": round(ann_ew, 4),
        "ann_excess_net": round(ann_net - ann_ew, 4),
        "sharpe_net": round(sharpe, 3),
        "ir_excess": round(ir_ex, 3),
        "max_dd": round(max_dd, 4),
        "avg_10d_turnover": round(float(to_s.mean()), 3),
        "avg_exposure": round(float(exp_s.mean()), 3),
        "by_year": by_year,
    }
    return metrics, latest_snapshot


def main() -> None:
    if OUT_PATH.exists():
        raise FileExistsError("Preserve existing L2 receipt. Use an isolated study checkout.")
    t0 = time.monotonic()
    syms = _load_pool_symbols(ROOT / "configs/research_universes/cn_selected_equities_v3.yaml")
    cutoff = "2026-11-27"
    res = get_research_data_slice(
        DataSliceRequest(
            market="cn",
            pool_id="cn_selected_equities_v3",
            symbols=syms,
            start_date="2021-01-04",
            end_date=cutoff,
            as_of_cutoff=cutoff,
        ),
        root=ROOT,
    )
    if not res.is_ready or res.data is None:
        raise RuntimeError(f"CN130 slice blocked: {res.receipt.get('blocked_reasons')}")

    factors, open_wide, close_wide = _compute_ohlcv_factors(res.data)
    # Core anti-crowding score: -log(20d dollar volume)
    score_mat = -factors["liq_dollar_vol_20d_log"]
    dollar_vol_20d = np.exp(factors["liq_dollar_vol_20d_log"])
    idiovol_20d = -factors["vol_idiovol_20d_inv"]
    ma60 = close_wide.rolling(60, min_periods=45).mean()
    breadth_ma60 = (close_wide > ma60).mean(axis=1)

    fwd_open_ret = (open_wide.shift(-11) / open_wide.shift(-1)) - 1.0
    rebal_dates = close_wide.index[120 : len(close_wide.index) - 12 : 10]

    specs = [
        # Baseline + Liquidity Floor Stress
        ("CN_Base_Floor0_H10_20bps", 10, 0.00, 0.00, False, 20.0),
        ("CN_Floor10_H10_20bps", 10, 0.10, 0.00, False, 20.0),
        ("CN_Floor20_H10_20bps", 10, 0.20, 0.00, False, 20.0),
        # Hysteresis Buffer Sweep (with 10% Liquidity Floor for real-world tradability)
        ("CN_Floor10_H15_20bps", 15, 0.10, 0.00, False, 20.0),
        ("CN_Floor10_H20_20bps", 20, 0.10, 0.00, False, 20.0),
        ("CN_Floor10_H25_20bps", 25, 0.10, 0.00, False, 20.0),
        # Causal Breadth Overlay + Idiovol Filter
        ("CN_Floor10_H20_Breadth_20bps", 20, 0.10, 0.00, True, 20.0),
        ("CN_Floor10_H20_NoHighIdio_20bps", 20, 0.10, 0.20, False, 20.0),
        ("CN_Floor10_H20_Breadth_NoHighIdio_20bps", 20, 0.10, 0.20, True, 20.0),
        # High Transaction Cost Stress on Primary Candidate
        ("CN_Floor10_H20_Breadth_30bps", 20, 0.10, 0.00, True, 30.0),
        ("CN_Floor10_H20_Breadth_40bps", 20, 0.10, 0.00, True, 40.0),
        ("CN_Floor10_H20_30bps", 20, 0.10, 0.00, False, 30.0),
        ("CN_Floor10_H20_40bps", 20, 0.10, 0.00, False, 40.0),
    ]

    variants: dict[str, Any] = {}
    top10_map: dict[str, list[str]] = {}
    backup_map: dict[str, list[str]] = {}
    latest_snapshots: dict[str, dict[str, Any]] = {}
    for name, h, floor, idio, breadth, cost in specs:
        m, latest_snapshot = _run_sim(
            score_mat=score_mat,
            dollar_vol_20d=dollar_vol_20d,
            idiovol_20d=idiovol_20d,
            breadth_ma60=breadth_ma60,
            fwd_open_ret=fwd_open_ret,
            rebal_dates=rebal_dates,
            top_k=10,
            hold_rank=h,
            liq_floor_pct=floor,
            exclude_top_idiovol_pct=idio,
            use_breadth_overlay=breadth,
            cost_bps_one_way=cost,
        )
        variants[name] = m
        latest_snapshot.update(
            {
                "candidate_name": name,
                "cutoff": cutoff,
                "market": "cn",
                "pool_id": "cn_selected_equities_v3",
                "data_hash": res.receipt["data_hash"],
                "slice_id": res.receipt["slice_id"],
                "source_manifest_hashes": res.receipt.get("source_manifest_hashes", {}),
                "cost_bps_one_way": cost,
                "research_only": True,
                "trade_ready": False,
            }
        )
        latest_snapshots[name] = latest_snapshot
        top10_map[name] = list(latest_snapshot["holdings"])
        backup_map[name] = list(latest_snapshot["backup_queue"])
        print(
            f"{name:40s} | AnnNet={m['ann_net_ret']:+.2%} (Ex={m['ann_excess_net']:+.2%}) "
            f"| Sh={m['sharpe_net']:.3f} | MaxDD={m['max_dd']:.2%} | TO={m['avg_10d_turnover']:.3f} | Exp={m['avg_exposure']:.2f}"
        )

    # Pick recommended L3 shadow candidate (prefer Floor10 + H20 + Breadth if it improves Sharpe/MaxDD, else Floor10 + H20)
    cand_b = variants["CN_Floor10_H20_Breadth_20bps"]
    cand_a = variants["CN_Floor10_H20_20bps"]
    rec_name = "CN_Floor10_H20_Breadth_20bps" if cand_b["sharpe_net"] >= cand_a["sharpe_net"] else "CN_Floor10_H20_20bps"
    rec_metrics = {"name": rec_name, **variants[rec_name]}

    last_breadth = round(float(breadth_ma60.iloc[-1]), 4)
    payload = {
        "schema_version": "1.0",
        "track": "track_b_cn130_l2_challenger",
        "market": "cn",
        "pool_id": "cn_selected_equities_v3",
        "cutoff": cutoff,
        "slice_id": res.receipt["slice_id"],
        "data_hash": res.receipt["data_hash"],
        "source_manifest_hashes": res.receipt["source_manifest_hashes"],
        "execution_model": "signal_close_t -> open_t+1_to_open_t+11, non_overlapping_10d, top_10, 0%_cash",
        "verdict": "READY_FOR_L3_SHADOW_RUN" if rec_metrics["sharpe_net"] >= 0.70 and rec_metrics["ann_excess_net"] > 0.05 else "NEEDS_FURTHER_RESEARCH",
        "recommended_candidate": rec_metrics,
        "latest_regime": {
            "as_of": str(close_wide.index[-1].date()),
            "breadth_ma60": last_breadth,
            "exposure_dial": latest_snapshots[rec_name]["exposure_dial"],
            "breadth_overlay_exposure_dial": 0.40 if last_breadth < 0.30 else 1.0,
        },
        "latest_top_10": top10_map[rec_name],
        "latest_backup_queue": backup_map[rec_name],
        "latest_snapshot_candidate": rec_name,
        "latest_snapshots": latest_snapshots,
        "variants": variants,
        "elapsed_seconds": round(time.monotonic() - t0, 2),
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "research_only": True,
        "trade_ready": False,
    }
    payload["classification"] = "retrospective"
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with OUT_PATH.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(payload, stream, sort_keys=True, indent=2, allow_nan=False)
    print(f"\nSaved -> {OUT_PATH} (verdict={payload['verdict']}, latest_top_10={payload['latest_top_10']})")


if __name__ == "__main__":
    main()
