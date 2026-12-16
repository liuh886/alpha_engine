"""Append-only, hash-bound L3 Shadow Ledger for Champion-vs-Challenger candidates.

Records prospective shadow rebalance snapshots for L2-validated challengers:
- Track A (US87): `us87_a2_h20_ma100` (A2_H20_Regime_TrendMA100)
- Track B (CN130): `cn130_floor10_h15` (CN_Floor10_H15_20bps)

Governance rules:
- Strictly research_only=True, trade_ready=False.
- Append-only JSONL under `artifacts/shadow_ledgers/<strategy_id>.jsonl`.
- Idempotent for identical (as_of_date, payload_sha256); fails closed on conflicting
  entries for the same as_of_date (never rewrites historical shadow decisions).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ARENA_DIR = ROOT / "artifacts/research_studies/champion_challenger_20261216"
DEFAULT_LEDGER_DIR = ROOT / "artifacts/shadow_ledgers"
DEFAULT_BRIEFS_DIR = ROOT / "artifacts/briefs"


class ShadowLedgerError(ValueError):
    """Raised when a shadow ledger record violates append-only or boundary rules."""


def apply_ai_risk_veto(
    top_symbols: list[str],
    backup_symbols: list[str],
    veto_symbols: set[str],
) -> tuple[list[str], list[str], list[str]]:
    """Mechanically replace VETO symbols with rank-ordered non-VETO backups.

    Returns (final_basket, removed_vetoes, promoted_backups).
    """
    removed = [s for s in top_symbols if s in veto_symbols]
    kept = [s for s in top_symbols if s not in veto_symbols]
    promoted: list[str] = []
    target_len = len(top_symbols)
    for b in backup_symbols:
        if len(kept) >= target_len:
            break
        if b not in veto_symbols and b not in kept:
            kept.append(b)
            promoted.append(b)
    return kept, removed, promoted


def _latest_veto_memo(briefs_dir: Path) -> tuple[Path | None, dict[str, Any]]:
    if not briefs_dir.exists():
        return None, {}
    files = sorted(briefs_dir.glob("ai_risk_veto_*.json"))
    if not files:
        return None, {}
    path = files[-1]
    return path, json.loads(path.read_text(encoding="utf-8"))


def _canonical_hash(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def build_shadow_entry(
    *,
    shadow_id: str,
    market: str,
    pool_id: str,
    as_of_date: str,
    data_hash: str,
    slice_id: str,
    exposure_dial: float,
    top_symbols: list[str],
    causal_regime: dict[str, Any],
    source_artifact: str,
    veto_audit: dict[str, Any] | None = None,
    event_positions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not (0.0 <= exposure_dial <= 1.0):
        raise ShadowLedgerError(f"exposure_dial must be in [0, 1], got {exposure_dial}")
    if not top_symbols and exposure_dial > 0.0:
        raise ShadowLedgerError("top_symbols must be non-empty when exposure_dial > 0")
    if top_symbols:
        per_stock = round(exposure_dial / len(top_symbols), 6)
        weights = {sym: per_stock for sym in top_symbols}
    else:
        weights = {}
    cash_weight = round(max(0.0, 1.0 - sum(weights.values())), 6)
    if cash_weight > 0.0:
        weights["CASH"] = cash_weight

    core: dict[str, Any] = {
        "schema_version": "1.0",
        "shadow_id": shadow_id,
        "market": market,
        "pool_id": pool_id,
        "as_of_date": as_of_date,
        "data_hash": data_hash,
        "slice_id": slice_id,
        "exposure_dial": round(float(exposure_dial), 4),
        "top_symbols": list(top_symbols),
        "target_weights": weights,
        "causal_regime": causal_regime,
        "source_artifact": source_artifact,
        "research_only": True,
        "trade_ready": False,
    }
    if veto_audit is not None:
        core["veto_audit"] = veto_audit
    if event_positions is not None:
        core["event_positions"] = event_positions
    entry_sha = _canonical_hash(core)
    return {
        **core,
        "entry_sha256": entry_sha,
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
    }


def append_shadow_entry(ledger_path: Path, entry: dict[str, Any]) -> dict[str, Any]:
    if entry.get("research_only") is not True or entry.get("trade_ready") is not False:
        raise ShadowLedgerError("shadow ledger entry violates research_only/trade_ready boundary")
    ledger_path.parent.mkdir(parents=True, exist_ok=True)

    existing: list[dict[str, Any]] = []
    if ledger_path.is_file():
        for line in ledger_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                existing.append(json.loads(line))

    for row in existing:
        if row.get("as_of_date") == entry["as_of_date"]:
            if row.get("entry_sha256") == entry["entry_sha256"]:
                return {"status": "already_recorded", "ledger_path": str(ledger_path), "entry": row}
            raise ShadowLedgerError(
                f"conflicting shadow entry for {entry['shadow_id']} on {entry['as_of_date']}: "
                f"existing={row.get('entry_sha256')[:12]} vs new={entry['entry_sha256'][:12]}"
            )

    with ledger_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True, allow_nan=False) + "\n")
    return {"status": "appended", "ledger_path": str(ledger_path), "entry": entry}


def record_from_arena_receipts(
    arena_dir: Path = DEFAULT_ARENA_DIR,
    ledger_dir: Path = DEFAULT_LEDGER_DIR,
    briefs_dir: Path = DEFAULT_BRIEFS_DIR,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    veto_path, veto_memo = _latest_veto_memo(briefs_dir)
    veto_tracks = veto_memo.get("tracks") or {}

    def _record_ab_pair(
        *,
        shadow_id: str,
        market: str,
        pool_id: str,
        as_of_date: str,
        data_hash: str,
        slice_id: str,
        exposure_dial: float,
        raw_top: list[str],
        backup_queue: list[str],
        causal_regime: dict[str, Any],
        source_artifact: str,
    ) -> None:
        # Group A: Raw Quant Top-K
        entry_a = build_shadow_entry(
            shadow_id=shadow_id,
            market=market,
            pool_id=pool_id,
            as_of_date=as_of_date,
            data_hash=data_hash,
            slice_id=slice_id,
            exposure_dial=exposure_dial,
            top_symbols=raw_top,
            causal_regime=causal_regime,
            source_artifact=source_artifact,
        )
        results.append(append_shadow_entry(ledger_dir / f"{shadow_id}.jsonl", entry_a))

        # Group B: Quant + AI Risk-Veto Mechanical Substitution (when memo exists for track)
        track_veto = veto_tracks.get(shadow_id)
        if isinstance(track_veto, dict) and veto_path is not None:
            veto_syms = {str(v["symbol"]) for v in (track_veto.get("veto") or []) if "symbol" in v}
            final_b, removed, promoted = apply_ai_risk_veto(raw_top, backup_queue, veto_syms)
            memo_rel = (
                str(veto_path.relative_to(ROOT).as_posix()) if veto_path.is_relative_to(ROOT) else str(veto_path)
            )
            entry_b = build_shadow_entry(
                shadow_id=f"{shadow_id}_ab_veto",
                market=market,
                pool_id=pool_id,
                as_of_date=as_of_date,
                data_hash=data_hash,
                slice_id=slice_id,
                exposure_dial=exposure_dial,
                top_symbols=final_b,
                causal_regime=causal_regime,
                source_artifact=source_artifact,
                veto_audit={
                    "ab_group": "B_ai_veto",
                    "baseline_shadow_id": shadow_id,
                    "veto_memo_path": memo_rel,
                    "veto_memo_as_of": veto_memo.get("as_of_date"),
                    "removed_vetoes": removed,
                    "promoted_backups": promoted,
                },
            )
            results.append(append_shadow_entry(ledger_dir / f"{shadow_id}_ab_veto.jsonl", entry_b))

    us_path = arena_dir / "us87_l2_challenger.json"
    if us_path.is_file():
        d = json.loads(us_path.read_text(encoding="utf-8"))
        snap = d["latest_snapshots"]["latest_cutoff_signal"]
        regime = snap["causal_regime"]
        _record_ab_pair(
            shadow_id="us87_a2_h20_ma100",
            market="us",
            pool_id=d["pool_id"],
            as_of_date=snap["date"],
            data_hash=d["data_hash"],
            slice_id=d["slice_id"],
            exposure_dial=float(regime["exp_Regime_TrendMA100"]),
            raw_top=[x["symbol"] if isinstance(x, dict) else str(x) for x in snap["a2_top10"]],
            backup_queue=[x["symbol"] if isinstance(x, dict) else str(x) for x in snap.get("a2_backup_queue", [])],
            causal_regime=regime,
            source_artifact=str(us_path.relative_to(ROOT).as_posix()) if us_path.is_relative_to(ROOT) else str(us_path),
        )

    cn_path = arena_dir / "cn130_l2_challenger.json"
    if cn_path.is_file():
        d = json.loads(cn_path.read_text(encoding="utf-8"))
        regime = d["latest_regime"]
        _record_ab_pair(
            shadow_id="cn130_floor10_h15",
            market="cn",
            pool_id=d["pool_id"],
            as_of_date=d["cutoff"],
            data_hash=d["data_hash"],
            slice_id=d["slice_id"],
            exposure_dial=1.0,  # CN_Floor10_H15_20bps uses 100% invested (breadth overlay rejected in L2)
            raw_top=list(d["latest_top_10"]),
            backup_queue=list(d.get("latest_backup_queue", [])),
            causal_regime=regime,
            source_artifact=str(cn_path.relative_to(ROOT).as_posix()) if cn_path.is_relative_to(ROOT) else str(cn_path),
        )

    return results


def _compute_asymmetric_snapshot(
    *,
    shadow_id: str,
    market: str,
    pool_id: str,
    pool_yaml: Path,
    cutoff: str,
    signal_name: str,
    stop_atr: float = 2.5,
    max_hold: int = 40,
    max_slots: int = 10,
) -> dict[str, Any]:
    import math
    import numpy as np
    import pandas as pd
    from scripts.run_asymmetric_convexity_scan import _compute_signals
    from scripts.run_dual_track_alpha_screen import _load_pool_symbols
    from src.data.research_slice import DataSliceRequest, get_research_data_slice

    syms = _load_pool_symbols(pool_yaml)
    res = get_research_data_slice(
        DataSliceRequest(
            market=market,
            pool_id=pool_id,
            symbols=syms,
            start_date="2025-01-01",
            end_date=cutoff,
            as_of_cutoff=cutoff,
        ),
        root=ROOT,
    )
    if not res.is_ready or res.data is None:
        raise ShadowLedgerError(f"{shadow_id} slice blocked: {res.receipt.get('blocked_reasons')}")

    df = res.data.copy()
    df["time"] = pd.to_datetime(df["time"])
    df = df.sort_values(["time", "symbol"])
    o = df.pivot(index="time", columns="symbol", values="open").astype(float)
    h = df.pivot(index="time", columns="symbol", values="high").astype(float)
    l = df.pivot(index="time", columns="symbol", values="low").astype(float)
    c = df.pivot(index="time", columns="symbol", values="close").astype(float)
    prev_c = c.shift(1)
    tr = np.maximum(h - l, np.maximum((h - prev_c).abs(), (l - prev_c).abs()))
    atr14 = tr.rolling(14, min_periods=10).mean()
    signals, _, _ = _compute_signals(df)
    sig_mat = signals[signal_name].fillna(False)

    dates = c.index
    n_days = len(dates)
    last_idx = n_days - 1
    start_scan = max(120, n_days - max_hold - 5)

    active_positions: list[dict[str, Any]] = []
    fresh_triggers: list[dict[str, Any]] = []

    for sym in c.columns:
        s_col = sig_mat[sym].values
        o_col = o[sym].values
        l_col = l[sym].values
        c_col = c[sym].values
        atr_col = atr14[sym].values

        # Track non-overlapping positions from start_scan forward
        i = start_scan
        open_pos = None
        while i < last_idx:
            if s_col[i]:
                entry_idx = i + 1
                epx = o_col[entry_idx]
                aval = atr_col[i]
                if not (math.isfinite(epx) and epx > 0 and math.isfinite(aval) and aval > 0):
                    i += 1
                    continue
                hard_stop = epx - stop_atr * aval
                stopped = False
                exit_idx = min(entry_idx + max_hold, last_idx)
                for d_idx in range(entry_idx + 1, exit_idx + 1):
                    if math.isfinite(o_col[d_idx]) and o_col[d_idx] <= hard_stop:
                        stopped = True
                        exit_idx = d_idx
                        break
                    if math.isfinite(l_col[d_idx]) and l_col[d_idx] <= hard_stop:
                        stopped = True
                        exit_idx = d_idx
                        break
                if not stopped and (last_idx - entry_idx) < max_hold:
                    cur_close = c_col[last_idx]
                    open_pos = {
                        "symbol": str(sym),
                        "entry_date": str(dates[entry_idx].date()),
                        "entry_price": round(float(epx), 4),
                        "hard_stop_2_5atr": round(float(hard_stop), 4),
                        "latest_close": round(float(cur_close), 4) if math.isfinite(cur_close) else None,
                        "unrealized_pct": round(float(cur_close / epx - 1.0), 4) if math.isfinite(cur_close) else None,
                        "days_held": int(last_idx - entry_idx),
                        "days_remaining": int(max_hold - (last_idx - entry_idx)),
                    }
                    break
                i = exit_idx + 1
            else:
                i += 1

        if open_pos is not None:
            active_positions.append(open_pos)
        elif s_col[last_idx]:
            cur_c = c_col[last_idx]
            aval = atr_col[last_idx]
            if math.isfinite(cur_c) and math.isfinite(aval) and aval > 0:
                fresh_triggers.append(
                    {
                        "symbol": str(sym),
                        "signal_date": str(dates[last_idx].date()),
                        "signal_close": round(float(cur_c), 4),
                        "est_hard_stop_2_5atr": round(float(cur_c - stop_atr * aval), 4),
                    }
                )

    # Sort active positions by entry_date ascending (FIFO slot cap = max_slots)
    active_positions.sort(key=lambda x: (x["entry_date"], x["symbol"]))
    capped = active_positions[:max_slots]
    exposure = round(min(1.0, len(capped) * (1.0 / float(max_slots))), 4)

    return build_shadow_entry(
        shadow_id=shadow_id,
        market=market,
        pool_id=pool_id,
        as_of_date=str(dates[last_idx].date()),
        data_hash=res.receipt["data_hash"],
        slice_id=res.receipt["slice_id"],
        exposure_dial=exposure,
        top_symbols=[p["symbol"] for p in capped],
        causal_regime={
            "style": "asymmetric_event",
            "signal_name": signal_name,
            "stop_atr": stop_atr,
            "max_hold": max_hold,
            "active_slots": len(capped),
            "max_slots": max_slots,
            "fresh_triggers_count": len(fresh_triggers),
        },
        source_artifact="artifacts/research_studies/asymmetric_convexity_20261216/asymmetric_exit_grid.json",
        event_positions={
            "active_positions": capped,
            "fresh_triggers_today": fresh_triggers,
        },
    )


def record_asymmetric_event_ledgers(
    ledger_dir: Path = DEFAULT_LEDGER_DIR,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    specs = [
        (
            "us87_vcp_asymmetric_v1",
            "us",
            "us_selected_equities_v2",
            ROOT / "configs/research_universes/us_selected_equities_v2.yaml",
            "2026-11-19",
            "S1_VCP_Squeeze_Breakout",
        ),
        (
            "cn130_ignition_asymmetric_v1",
            "cn",
            "cn_selected_equities_v3",
            ROOT / "configs/research_universes/cn_selected_equities_v3.yaml",
            "2026-11-27",
            "S3_AntiCrowd_Ignition",
        ),
    ]
    for sid, mkt, pid, pyaml, cutoff, sig in specs:
        entry = _compute_asymmetric_snapshot(
            shadow_id=sid,
            market=mkt,
            pool_id=pid,
            pool_yaml=pyaml,
            cutoff=cutoff,
            signal_name=sig,
        )
        results.append(append_shadow_entry(ledger_dir / f"{sid}.jsonl", entry))
    return results


def main() -> None:
    res = record_from_arena_receipts() + record_asymmetric_event_ledgers()
    for r in res:
        e = r["entry"]
        print(
            f"[{r['status']}] {e['shadow_id']} @ {e['as_of_date']} | exp={e['exposure_dial']:.2f} "
            f"| sha={e['entry_sha256'][:12]} | top10={e['top_symbols']}"
        )


if __name__ == "__main__":
    main()
