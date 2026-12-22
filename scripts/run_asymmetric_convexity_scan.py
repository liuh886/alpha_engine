"""Asymmetric Payoff / Convexity Event Scanner (US87 & CN130, 2021-2026).

Explores 'Unfair Advantage - Asymmetric Payoff Structures' (非对称性收益结构):
Instead of always-in linear RankIC sorting, tests event-triggered structural setups
where Win Rate, Payoff Ratio (AvgWin/|AvgLoss|), Profit Factor, P90/|P10| Tail Ratio,
and Return Skewness exhibit genuine right-tail convexity with truncated left-tail loss.

Four economically grounded asymmetric hypotheses tested across US87 and CN130:
1. VCP_Squeeze_Breakout: 20d vol compressed to bottom 20% of 120d range + 20d high breakout + vol > 1.3x MA20
2. Quality_Trend_Capitulation: Uptrend (close > MA120) + sharp short-term selloff (5d ret < -7% or RSI14 < 32) + stabilization bar (close_pos > 0.55)
3. AntiCrowd_Ignition: 20d dollar-volume in bottom 25% of 120d range (exhausted selling) + ignition bar (vol > 1.8x MA20 & ret1 > +2%)
4. Asymmetric_Vol_Accumulation: Upside/Downside 20d vol ratio > 1.5 (rallies expand, pullbacks dry up) + close > MA60 + positive 20d return

Strict execution realism: signal at close[t], entry open[t+1], exit open[t+1+H] (H=10d and H=20d),
with non-overlapping per-symbol cooldown (H days) so overlapping triggers never inflate stats,
net of realistic one-way costs (US: 15 bps, CN: 20 bps). research_only=True, trade_ready=False.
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

from scripts.run_dual_track_alpha_screen import _load_pool_symbols
from src.data.research_slice import DataSliceRequest, get_research_data_slice

ROOT = Path(__file__).resolve().parents[1]
OUT_PATH = ROOT / "artifacts/research_studies/asymmetric_convexity_20261216/asymmetric_scan.json"


def _compute_signals(df: pd.DataFrame) -> tuple[dict[str, pd.DataFrame], pd.DataFrame, pd.DataFrame]:
    df = df.copy()
    df["time"] = pd.to_datetime(df["time"])
    df = df.sort_values(["time", "symbol"])

    o = df.pivot(index="time", columns="symbol", values="open").astype(float)
    h = df.pivot(index="time", columns="symbol", values="high").astype(float)
    low = df.pivot(index="time", columns="symbol", values="low").astype(float)
    c = df.pivot(index="time", columns="symbol", values="close").astype(float)
    v = df.pivot(index="time", columns="symbol", values="volume").astype(float)

    ret1 = c.pct_change(fill_method=None)
    ret5 = c / c.shift(5) - 1.0
    ret20 = c / c.shift(20) - 1.0
    dollar_vol = (c * v).replace(0.0, np.nan)

    # Volatility & VCP squeeze
    vol20 = ret1.rolling(20, min_periods=15).std()
    vol20_pct_rank_120 = vol20.rolling(120, min_periods=80).apply(
        lambda x: float(np.mean(x <= x[-1])), raw=True
    )
    high20_prev = h.shift(1).rolling(20, min_periods=15).max()
    vol_ma20 = v.rolling(20, min_periods=15).mean()

    # Trend & RSI14
    ma60 = c.rolling(60, min_periods=45).mean()
    ma120 = c.rolling(120, min_periods=90).mean()
    delta = c.diff()
    gain = delta.clip(lower=0.0).rolling(14, min_periods=10).mean()
    loss = (-delta.clip(upper=0.0)).rolling(14, min_periods=10).mean()
    rsi14 = 100.0 - (100.0 / (1.0 + gain / loss.replace(0.0, np.nan)))
    close_pos = (c - low) / (h - low).replace(0.0, np.nan)

    # Dollar volume 20d percentile rank in 120d window
    dv20 = dollar_vol.rolling(20, min_periods=15).mean()
    dv20_pct_rank_120 = dv20.rolling(120, min_periods=80).apply(
        lambda x: float(np.mean(x <= x[-1])), raw=True
    )

    # Upside vs Downside semi-volatility (20d)
    pos_sq = (ret1.clip(lower=0.0) ** 2).rolling(20, min_periods=15).mean()
    neg_sq = (ret1.clip(upper=0.0) ** 2).rolling(20, min_periods=15).mean()
    up_down_vol_ratio = np.sqrt(pos_sq) / np.sqrt(neg_sq).replace(0.0, np.nan)

    signals = {
        "S1_VCP_Squeeze_Breakout": (
            (vol20_pct_rank_120 <= 0.25) & (c > high20_prev) & (v > 1.3 * vol_ma20)
        ),
        "S2_Trend_Capitulation_Bounce": (
            (c > ma120) & ((ret5 <= -0.07) | (rsi14 <= 32.0)) & (close_pos >= 0.55)
        ),
        "S3_AntiCrowd_Ignition": (
            (dv20_pct_rank_120 <= 0.25) & (v > 1.8 * vol_ma20) & (ret1 >= 0.02) & (c < ma120 * 1.10)
        ),
        "S4_AsymVol_Accumulation": (
            (up_down_vol_ratio >= 1.55) & (c > ma60) & (ret20 > 0.02) & (ret20 < 0.20)
        ),
    }
    return signals, o, c


def _eval_event_signal(
    sig_mat: pd.DataFrame,
    open_wide: pd.DataFrame,
    horizon: int,
    cost_bps_one_way: float,
) -> dict[str, Any]:
    """Evaluate non-overlapping per-symbol trades (cooldown = horizon days)."""
    fwd_ret = (open_wide.shift(-(horizon + 1)) / open_wide.shift(-1)) - 1.0
    round_trip_cost = 2.0 * (cost_bps_one_way / 10000.0)

    # Unconditional baseline (all non-overlapping H-day trades across pool)
    dates = sig_mat.index
    base_rets = fwd_ret.iloc[120 : len(dates) - (horizon + 2) : horizon].stack().dropna() - round_trip_cost
    base_mean = float(base_rets.mean()) if len(base_rets) else 0.0
    base_win = float((base_rets > 0).mean()) if len(base_rets) else 0.0

    trades: list[tuple[pd.Timestamp, str, float]] = []
    for sym in sig_mat.columns:
        s_col = sig_mat[sym].fillna(False).values
        r_col = fwd_ret[sym].values
        i = 120
        n = len(dates) - (horizon + 2)
        while i < n:
            if s_col[i] and math.isfinite(r_col[i]):
                net_r = float(r_col[i]) - round_trip_cost
                trades.append((dates[i], sym, net_r))
                i += horizon  # strict per-symbol non-overlapping cooldown
            else:
                i += 1

    if len(trades) < 15:
        return {"valid": False, "n_trades": len(trades)}

    rets = pd.Series([x[2] for x in trades], index=pd.DatetimeIndex([x[0] for x in trades]))
    wins = rets[rets > 0]
    losses = rets[rets <= 0]

    win_rate = float(len(wins) / len(rets))
    avg_win = float(wins.mean()) if len(wins) else 0.0
    avg_loss = float(losses.mean()) if len(losses) else 0.0
    payoff_ratio = float(avg_win / abs(avg_loss)) if abs(avg_loss) > 1e-8 else 0.0
    profit_factor = float(wins.sum() / abs(losses.sum())) if abs(losses.sum()) > 1e-8 else 0.0
    p90 = float(rets.quantile(0.90))
    p10 = float(rets.quantile(0.10))
    tail_asym = float(p90 / abs(p10)) if p10 < -1e-8 else 0.0
    skew = float(rets.skew())

    by_year = {}
    for yr in sorted(rets.index.year.unique()):
        if yr < 2022:
            continue
        yr_r = rets[rets.index.year == yr]
        if len(yr_r) >= 3:
            yr_w = yr_r[yr_r > 0]
            yr_l = yr_r[yr_r <= 0]
            pf = float(yr_w.sum() / abs(yr_l.sum())) if abs(yr_l.sum()) > 1e-8 else 9.99
            by_year[str(yr)] = {
                "n": int(len(yr_r)),
                "mean_net": round(float(yr_r.mean()), 4),
                "win_rate": round(float((yr_r > 0).mean()), 3),
                "pf": round(min(pf, 9.99), 2),
            }

    return {
        "valid": True,
        "n_trades": int(len(rets)),
        "mean_net_ret": round(float(rets.mean()), 4),
        "baseline_mean_net": round(base_mean, 4),
        "edge_over_baseline": round(float(rets.mean() - base_mean), 4),
        "win_rate": round(win_rate, 3),
        "baseline_win_rate": round(base_win, 3),
        "avg_win": round(avg_win, 4),
        "avg_loss": round(avg_loss, 4),
        "payoff_ratio": round(payoff_ratio, 3),
        "profit_factor": round(profit_factor, 3),
        "p90": round(p90, 4),
        "p10": round(p10, 4),
        "tail_asym_p90_p10": round(tail_asym, 3),
        "skewness": round(skew, 3),
        "by_year": by_year,
    }


def run_market(label: str, market: str, pool_id: str, pool_yaml: Path, cutoff: str, cost_bps: float) -> dict[str, Any]:
    syms = _load_pool_symbols(pool_yaml)
    res = get_research_data_slice(
        DataSliceRequest(
            market=market,
            pool_id=pool_id,
            symbols=syms,
            start_date="2021-01-04",
            end_date=cutoff,
            as_of_cutoff=cutoff,
        ),
        root=ROOT,
    )
    if not res.is_ready or res.data is None:
        raise RuntimeError(f"{label} slice blocked: {res.receipt.get('blocked_reasons')}")

    signals, open_wide, _ = _compute_signals(res.data)
    out: dict[str, Any] = {
        "market": market,
        "pool_id": pool_id,
        "cutoff": cutoff,
        "slice_id": res.receipt["slice_id"],
        "data_hash": res.receipt["data_hash"],
        "horizons": {},
    }
    print(f"\n=== {label} (cutoff={cutoff}, one_way_cost={cost_bps}bps) ===")
    for h in (10, 20):
        out["horizons"][f"{h}d"] = {}
        print(f"  -- Horizon {h}d (open[t+1] -> open[t+{h+1}], non-overlapping cooldown={h}d) --")
        for sname, smat in signals.items():
            m = _eval_event_signal(smat, open_wide, horizon=h, cost_bps_one_way=cost_bps)
            out["horizons"][f"{h}d"][sname] = m
            if m.get("valid"):
                print(
                    f"  {sname:30s} | N={m['n_trades']:4d} | Mean={m['mean_net_ret']:+.2%} (Edge={m['edge_over_baseline']:+.2%}) "
                    f"| Win={m['win_rate']:.1%} | Payoff={m['payoff_ratio']:.2f} | PF={m['profit_factor']:.2f} "
                    f"| P90/|P10|={m['tail_asym_p90_p10']:.2f} | Skew={m['skewness']:+.2f}"
                )
            else:
                print(f"  {sname:30s} | N={m['n_trades']} (insufficient)")
    return out


def main() -> None:
    t0 = time.monotonic()
    us = run_market(
        "US87",
        "us",
        "us_selected_equities_v2",
        ROOT / "configs/research_universes/us_selected_equities_v2.yaml",
        "2026-11-19",
        15.0,
    )
    cn = run_market(
        "CN130",
        "cn",
        "cn_selected_equities_v3",
        ROOT / "configs/research_universes/cn_selected_equities_v3.yaml",
        "2026-11-27",
        20.0,
    )
    payload = {
        "schema_version": "1.0",
        "study": "asymmetric_convexity_scan_20261216",
        "research_only": True,
        "trade_ready": False,
        "elapsed_seconds": round(time.monotonic() - t0, 2),
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "markets": {"us87": us, "cn130": cn},
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, sort_keys=True, indent=2), encoding="utf-8")
    print(f"\nSaved -> {OUT_PATH} ({payload['elapsed_seconds']}s)")


if __name__ == "__main__":
    main()
