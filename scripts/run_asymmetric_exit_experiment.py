"""Asymmetric Convexity Exit & Portfolio Experiment (US87 S1 VCP & CN130 S3 Ignition).

Tests whether combining event-triggered asymmetric entries with asymmetric exits
(causal ATR hard stop-loss + ATR trailing stop + extended max holding window)
amplifies Payoff Ratio, Profit Factor, P90/|P10|, and real portfolio Sharpe/MaxDD.

Strict scientific & execution discipline:
- Authoritative governed slices via `get_research_data_slice` (US87 & CN130, 2021-2026).
- Realistic stop fills: if `open[d] <= stop`, fill at `open[d]` (gap-down penalty!);
  else if `low[d] <= stop`, fill at `stop`. One-way cost: US 15 bps, CN 20 bps.
- Strict temporal split:
  - In-Sample (IS) selection: 2021-01-04 .. 2024-06-30
  - Out-of-Sample (OOS) holdout: 2024-07-01 .. latest cutoff (never touched during selection!)
- Portfolio-level simulation: max 10 equal-weight 10% slots, unallocated cash = 0% return.
- Strictly research_only=True, trade_ready=False.
"""

from __future__ import annotations

import itertools
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from scripts.run_asymmetric_convexity_scan import _compute_signals
from scripts.run_dual_track_alpha_screen import _load_pool_symbols
from src.data.research_slice import DataSliceRequest, get_research_data_slice

ROOT = Path(__file__).resolve().parents[1]
OUT_PATH = ROOT / "artifacts/research_studies/asymmetric_convexity_20261216/asymmetric_exit_grid.json"
OOS_SPLIT = pd.Timestamp("2024-07-01")


def _simulate_trades_and_portfolio(
    *,
    sig_mat: pd.DataFrame,
    o: pd.DataFrame,
    h: pd.DataFrame,
    low: pd.DataFrame,
    c: pd.DataFrame,
    atr14: pd.DataFrame,
    regime_ok: pd.Series,
    stop_atr: float | None,
    trail_atr: float | None,
    max_hold: int,
    use_regime: bool,
    cost_bps_one_way: float,
    max_slots: int = 10,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    dates = c.index
    n_days = len(dates)
    cost_rt = 2.0 * (cost_bps_one_way / 10000.0)

    o_arr = o.values
    h_arr = h.values
    l_arr = low.values
    c_arr = c.values
    atr_arr = atr14.values
    sig_arr = sig_mat.fillna(False).values
    reg_arr = regime_ok.reindex(dates).fillna(True).values
    syms = list(c.columns)

    trades: list[dict[str, Any]] = []

    # 1. Per-symbol non-overlapping trade simulation (no overlapping position in same symbol)
    for col_idx, sym in enumerate(syms):
        i = 120
        while i < n_days - 2:
            if sig_arr[i, col_idx] and (not use_regime or reg_arr[i]):
                entry_idx = i + 1
                entry_px = o_arr[entry_idx, col_idx]
                atr_val = atr_arr[i, col_idx]
                if not (math.isfinite(entry_px) and entry_px > 0 and math.isfinite(atr_val) and atr_val > 0):
                    i += 1
                    continue

                hard_stop = entry_px - stop_atr * atr_val if stop_atr is not None else -1e18
                highest_high = entry_px
                exit_idx = min(entry_idx + max_hold, n_days - 1)
                exit_px = o_arr[exit_idx, col_idx]
                exit_reason = "time"

                # Walk day-by-day from entry_idx + 1 through min(entry_idx + max_hold, n_days - 1)
                # (conservative: entry day itself uses entry_open -> check hard stop from day after entry,
                #  or same-day low? Checking from entry_idx+1 avoids intraday OHLC ordering ambiguity.)
                for d_idx in range(entry_idx + 1, min(entry_idx + max_hold, n_days - 1) + 1):
                    day_o = o_arr[d_idx, col_idx]
                    day_h = h_arr[d_idx, col_idx]
                    day_l = l_arr[d_idx, col_idx]
                    if not (math.isfinite(day_o) and math.isfinite(day_l)):
                        continue

                    # Compute active stop using prior day's highest_high (strictly causal!)
                    active_stop = hard_stop
                    if trail_atr is not None and highest_high > entry_px:
                        trail_stop = highest_high - trail_atr * atr_val
                        if trail_stop > active_stop:
                            active_stop = trail_stop

                    # Gap-down open below stop -> fill at open (realistic penalty)
                    if day_o <= active_stop:
                        exit_idx = d_idx
                        exit_px = day_o
                        exit_reason = "trail_gap" if active_stop > hard_stop else "stop_gap"
                        break
                    # Intraday breach of stop -> fill at stop
                    if day_l <= active_stop:
                        exit_idx = d_idx
                        exit_px = active_stop
                        exit_reason = "trail" if active_stop > hard_stop else "stop"
                        break

                    if math.isfinite(day_h) and day_h > highest_high:
                        highest_high = day_h

                if math.isfinite(exit_px) and exit_px > 0:
                    net_r = (exit_px / entry_px) - 1.0 - cost_rt
                    trades.append(
                        {
                            "symbol": sym,
                            "signal_date": dates[i],
                            "entry_idx": entry_idx,
                            "exit_idx": exit_idx,
                            "entry_date": dates[entry_idx],
                            "exit_date": dates[exit_idx],
                            "hold_days": exit_idx - entry_idx,
                            "net_ret": float(net_r),
                            "exit_reason": exit_reason,
                        }
                    )
                i = exit_idx + 1  # cannot re-enter same symbol until after exit
            else:
                i += 1

    # 2. Portfolio-level daily mark-to-market simulation (max 10 slots, 10% each, idle = 0% cash)
    trades_sorted = sorted(trades, key=lambda t: (t["entry_idx"], t["symbol"]))
    active: list[dict[str, Any]] = []
    # Map entry_idx -> candidate trades
    by_entry: dict[int, list[dict[str, Any]]] = {}
    for t in trades_sorted:
        by_entry.setdefault(t["entry_idx"], []).append(t)

    port_daily_rets = np.zeros(n_days, dtype=float)
    exposure_daily = np.zeros(n_days, dtype=float)
    sym_to_col = {s: idx for idx, s in enumerate(syms)}
    slot_w = 1.0 / float(max_slots)

    for d_idx in range(121, n_days):
        # Remove positions that exited strictly before d_idx
        active = [p for p in active if p["exit_idx"] >= d_idx]
        # Admit new trades entering at d_idx open if slots available
        for cand in by_entry.get(d_idx, []):
            if len(active) < max_slots and not any(p["symbol"] == cand["symbol"] for p in active):
                active.append(cand)

        exposure_daily[d_idx] = len(active) * slot_w
        day_pnl = 0.0
        for p in active:
            col = sym_to_col[p["symbol"]]
            prev_px = o_arr[d_idx, col] if d_idx == p["entry_idx"] else c_arr[d_idx - 1, col]
            if d_idx == p["exit_idx"]:
                # Approximate final day return to actual exit_px (with round-trip cost booked at exit)
                cur_px = (1.0 + p["net_ret"]) * o_arr[p["entry_idx"], col] / max(c_arr[d_idx - 1, col], 1e-8) - 1.0 if d_idx > p["entry_idx"] else p["net_ret"]
                if math.isfinite(cur_px):
                    day_pnl += slot_w * cur_px
            else:
                cur_c = c_arr[d_idx, col]
                if math.isfinite(prev_px) and prev_px > 0 and math.isfinite(cur_c):
                    day_pnl += slot_w * ((cur_c / prev_px) - 1.0)
        port_daily_rets[d_idx] = day_pnl

    port_s = pd.Series(port_daily_rets[121:], index=dates[121:])
    exp_s = pd.Series(exposure_daily[121:], index=dates[121:])

    def _port_stats(s: pd.Series, ex: pd.Series) -> dict[str, Any]:
        if len(s) < 30:
            return {"valid": False}
        nav = (1.0 + s).cumprod()
        cagr = float(nav.iloc[-1] ** (252.0 / len(s)) - 1.0)
        sd = float(s.std(ddof=1))
        sharpe = float((s.mean() / sd) * math.sqrt(252.0)) if sd > 1e-8 else 0.0
        max_dd = float((nav / nav.cummax() - 1.0).min())
        return {
            "valid": True,
            "cagr": round(cagr, 4),
            "sharpe": round(sharpe, 3),
            "max_dd": round(max_dd, 4),
            "calmar": round(cagr / abs(max_dd), 3) if max_dd < -1e-6 else 0.0,
            "avg_exposure": round(float(ex.mean()), 3),
        }

    port_summary = {
        "full": _port_stats(port_s, exp_s),
        "is": _port_stats(port_s[port_s.index < OOS_SPLIT], exp_s[exp_s.index < OOS_SPLIT]),
        "oos": _port_stats(port_s[port_s.index >= OOS_SPLIT], exp_s[exp_s.index >= OOS_SPLIT]),
    }
    return trades, port_summary


def _trade_metrics(trades: list[dict[str, Any]]) -> dict[str, Any]:
    if len(trades) < 10:
        return {"valid": False, "n": len(trades)}
    rets = pd.Series([t["net_ret"] for t in trades])
    wins = rets[rets > 0]
    losses = rets[rets <= 0]
    win_rate = float(len(wins) / len(rets))
    avg_win = float(wins.mean()) if len(wins) else 0.0
    avg_loss = float(losses.mean()) if len(losses) else 0.0
    payoff = float(avg_win / abs(avg_loss)) if abs(avg_loss) > 1e-8 else 0.0
    pf = float(wins.sum() / abs(losses.sum())) if abs(losses.sum()) > 1e-8 else 0.0
    p90 = float(rets.quantile(0.90))
    p10 = float(rets.quantile(0.10))
    tail_ratio = float(p90 / abs(p10)) if p10 < -1e-8 else 0.0
    return {
        "valid": True,
        "n": int(len(rets)),
        "mean_net": round(float(rets.mean()), 4),
        "win_rate": round(win_rate, 3),
        "avg_win": round(avg_win, 4),
        "avg_loss": round(avg_loss, 4),
        "payoff_ratio": round(payoff, 3),
        "profit_factor": round(pf, 3),
        "p90_p10_ratio": round(tail_ratio, 3),
        "skew": round(float(rets.skew()), 3),
        "worst_trade": round(float(rets.min()), 4),
        "avg_hold_days": round(float(np.mean([t["hold_days"] for t in trades])), 1),
    }


def run_market_grid(
    *,
    label: str,
    market: str,
    pool_id: str,
    pool_yaml: Path,
    cutoff: str,
    signal_name: str,
    cost_bps: float,
) -> dict[str, Any]:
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
        raise RuntimeError(f"{label} slice blocked")

    df = res.data.copy()
    df["time"] = pd.to_datetime(df["time"])
    df = df.sort_values(["time", "symbol"])
    o = df.pivot(index="time", columns="symbol", values="open").astype(float)
    h = df.pivot(index="time", columns="symbol", values="high").astype(float)
    low = df.pivot(index="time", columns="symbol", values="low").astype(float)
    c = df.pivot(index="time", columns="symbol", values="close").astype(float)

    prev_c = c.shift(1)
    tr = np.maximum(h - low, np.maximum((h - prev_c).abs(), (low - prev_c).abs()))
    atr14 = tr.rolling(14, min_periods=10).mean()

    signals, _, _ = _compute_signals(df)
    sig_mat = signals[signal_name]

    # Causal market regime filter
    ew_ret = c.pct_change(fill_method=None).mean(axis=1).fillna(0.0)
    ew_idx = (1.0 + ew_ret).cumprod()
    ma100 = ew_idx.rolling(100, min_periods=60).mean()
    ma60 = c.rolling(60, min_periods=45).mean()
    breadth_ma60 = (c > ma60).mean(axis=1)
    regime_ok = (ew_idx > ma100) if market == "us" else (breadth_ma60 >= 0.25)

    rows = []
    for stop_atr, trail_atr, max_hold, use_regime in itertools.product(
        [None, 1.5, 2.0, 2.5],
        [None, 2.5, 3.0, 4.0],
        [20, 40, 60],
        [False, True],
    ):
        trades, port = _simulate_trades_and_portfolio(
            sig_mat=sig_mat,
            o=o,
            h=h,
            low=low,
            c=c,
            atr14=atr14,
            regime_ok=regime_ok,
            stop_atr=stop_atr,
            trail_atr=trail_atr,
            max_hold=max_hold,
            use_regime=use_regime,
            cost_bps_one_way=cost_bps,
        )
        is_trades = [t for t in trades if t["entry_date"] < OOS_SPLIT]
        oos_trades = [t for t in trades if t["entry_date"] >= OOS_SPLIT]
        m_full = _trade_metrics(trades)
        m_is = _trade_metrics(is_trades)
        m_oos = _trade_metrics(oos_trades)
        if not (m_full.get("valid") and m_is.get("valid") and m_oos.get("valid")):
            continue
        cfg_id = f"stop={stop_atr}_trail={trail_atr}_hold={max_hold}_reg={int(use_regime)}"
        rows.append(
            {
                "config_id": cfg_id,
                "params": {
                    "stop_atr": stop_atr,
                    "trail_atr": trail_atr,
                    "max_hold": max_hold,
                    "use_regime": use_regime,
                },
                "full": m_full,
                "is": m_is,
                "oos": m_oos,
                "portfolio": port,
            }
        )

    # Strict IS selection: rank strictly by IS Profit Factor * IS Portfolio Sharpe (zero OOS peeking!)
    baseline = next((r for r in rows if r["config_id"] == "stop=None_trail=None_hold=20_reg=0"), None)
    ranked_by_is = sorted(
        rows,
        key=lambda r: (r["is"]["profit_factor"] * max(r["portfolio"]["is"].get("sharpe", 0.0), 0.01)),
        reverse=True,
    )

    print(f"\n=== {label} | Signal={signal_name} | Tested {len(rows)} valid configs (IS < 2024-07-01, OOS >= 2024-07-01) ===")
    if baseline:
        b = baseline
        print(
            f"  BASELINE (Fixed 20d, No Stop): "
            f"IS[PF={b['is']['profit_factor']:.2f}, Pay={b['is']['payoff_ratio']:.2f}, Sh={b['portfolio']['is']['sharpe']:.2f}, DD={b['portfolio']['is']['max_dd']:.1%}] | "
            f"OOS[N={b['oos']['n']}, Mean={b['oos']['mean_net']:+.2%}, Win={b['oos']['win_rate']:.1%}, Pay={b['oos']['payoff_ratio']:.2f}, PF={b['oos']['profit_factor']:.2f}, Sh={b['portfolio']['oos']['sharpe']:.2f}, DD={b['portfolio']['oos']['max_dd']:.1%}]"
        )
    print("  Top 5 selected STRICTLY on IS -> Evaluated Strictly OOS (2024-07 ~ 2026-11):")
    for r in ranked_by_is[:5]:
        print(
            f"  {r['config_id']:38s} | "
            f"IS[PF={r['is']['profit_factor']:.2f}, Sh={r['portfolio']['is']['sharpe']:.2f}] -> "
            f"OOS[N={r['oos']['n']:3d}, Mean={r['oos']['mean_net']:+.2%}, Win={r['oos']['win_rate']:.1%}, "
            f"Pay={r['oos']['payoff_ratio']:.2f}, PF={r['oos']['profit_factor']:.2f}, P90/P10={r['oos']['p90_p10_ratio']:.2f}, "
            f"PortCAGR={r['portfolio']['oos']['cagr']:+.1%}, Sh={r['portfolio']['oos']['sharpe']:.2f}, DD={r['portfolio']['oos']['max_dd']:.1%}, Exp={r['portfolio']['oos']['avg_exposure']:.0%}]"
        )

    return {
        "market": market,
        "pool_id": pool_id,
        "signal_name": signal_name,
        "cutoff": cutoff,
        "slice_id": res.receipt["slice_id"],
        "data_hash": res.receipt["data_hash"],
        "oos_split_date": str(OOS_SPLIT.date()),
        "configs_evaluated": len(rows),
        "baseline_fixed_20d": baseline,
        "top_10_selected_strictly_on_is": ranked_by_is[:10],
    }


def main() -> None:
    t0 = time.monotonic()
    us = run_market_grid(
        label="US87",
        market="us",
        pool_id="us_selected_equities_v2",
        pool_yaml=ROOT / "configs/research_universes/us_selected_equities_v2.yaml",
        cutoff="2026-11-19",
        signal_name="S1_VCP_Squeeze_Breakout",
        cost_bps=15.0,
    )
    cn = run_market_grid(
        label="CN130",
        market="cn",
        pool_id="cn_selected_equities_v3",
        pool_yaml=ROOT / "configs/research_universes/cn_selected_equities_v3.yaml",
        cutoff="2026-11-27",
        signal_name="S3_AntiCrowd_Ignition",
        cost_bps=20.0,
    )
    payload = {
        "schema_version": "1.0",
        "study": "asymmetric_exit_grid_20261216",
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
