"""Personal AI CIO — 30-Second Daily Decision Brief Generator.

Reads existing authoritative registries, formal catalog, system-health snapshot,
and Champion-vs-Challenger L2/L3 arena receipts to produce one concise,
action-oriented Markdown brief (`artifacts/briefs/daily_brief_latest.md`).

No new database, scheduler, or web route. Strictly research_only=True, trade_ready=False.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_PATH = ROOT / "configs/strategies/registry.json"
CATALOG_PATH = ROOT / "data/research/formal_model_runs/catalog.json"
HEALTH_PATH = ROOT / "data/research/strategy_operations/system-health.json"
ARENA_DIR = ROOT / "artifacts/research_studies/champion_challenger_20261216"
OUT_PATH = ROOT / "artifacts/briefs/daily_brief_latest.md"


def _load_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _fmt_pct(val: float | None) -> str:
    if val is None:
        return "n/a"
    return f"{val * 100:+.2f}%"


def _fmt_num(val: float | None, digits: int = 2) -> str:
    if val is None:
        return "n/a"
    return f"{val:.{digits}f}"


def build_brief() -> str:
    registry = _load_json(REGISTRY_PATH) or {}
    catalog = _load_json(CATALOG_PATH) or {}
    health = _load_json(HEALTH_PATH) or {}

    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    cat_by_ver = {r["model_version_id"]: r for r in catalog.get("records", [])}
    health_by_strat = {s["strategy_id"]: s for s in health.get("strategies", [])}

    lines: list[str] = [
        f"# Personal AI CIO — Daily Decision Brief ({now_utc})",
        "",
        "> Boundary: `research_only=true`, `trade_ready=false` | Personal Go-Live Single-Operator Mode",
        "",
        "## 1. Data & Market Freshness",
        "",
        "| Market | Provider Cutoff | Expected Cutoff | State | Sessions Behind |",
        "| --- | --- | --- | --- | ---: |",
    ]
    for m in health.get("markets", []):
        stale = m.get("staleness") or {}
        lines.append(
            f"| **{str(m.get('market', '')).upper()}** | `{m.get('provider_cutoff', 'n/a')}` "
            f"| `{m.get('market_expected_cutoff', 'n/a')}` | `{m.get('state', 'unknown')}` "
            f"| {stale.get('sessions_behind', 'n/a')} |"
        )

    lines += [
        "",
        "## 2. Active Champion Fleet (Formal Baselines)",
        "",
        "| Strategy | Market | Cadence | Formal Cutoff | Status |",
        "| --- | --- | --- | --- | --- |",
    ]
    for strat in registry.get("strategies", []):
        sid = strat["strategy_id"]
        ver = strat["model_version_id"]
        cat = cat_by_ver.get(ver, {})
        hs = health_by_strat.get(sid, {})
        frozen_tag = " *(Contract Frozen)*" if sid == "cn_27" else ""
        stage_formal = (hs.get("stages") or {}).get("formal", "unknown")
        lines.append(
            f"| **{strat['display_name']}**{frozen_tag} | `{strat['market'].upper()}` "
            f"| {strat['decision_cadence']} | `{cat.get('evidence_cutoff', 'n/a')}` "
            f"| `formal:{stage_formal}` |"
        )

    lines += [
        "",
        "## 3. Champion-vs-Challenger Arena (L2 / L3 Shadow Candidates)",
        "",
    ]
    arena_files = sorted(ARENA_DIR.glob("*_l2_challenger.json")) if ARENA_DIR.exists() else []
    if not arena_files:
        lines.append("_No L2/L3 challenger receipts found yet._")
    else:
        for af in arena_files:
            data = _load_json(af) or {}
            title = data.get("track") or data.get("study") or af.stem
            cutoff = data.get("cutoff") or "n/a"
            # Handle both CN130 and US87 L2 receipt structures cleanly
            variants = data.get("variants") or data.get("overlay_matrix_15bps") or {}
            if "CN_Floor10_H15_20bps" in variants:
                cname = "CN_Floor10_H15_20bps"
                rec = variants[cname]
                verdict = "READY_FOR_L3_SHADOW_RUN"
                regime = data.get("latest_regime") or {}
                top10 = data.get("latest_top_10") or []
            elif "A2_ohlcv_plus_pit" in variants and "H20__Regime_TrendMA100" in variants["A2_ohlcv_plus_pit"]:
                cname = "A2_H20_Regime_TrendMA100"
                rec = variants["A2_ohlcv_plus_pit"]["H20__Regime_TrendMA100"]
                verdict = "READY_FOR_L3_SHADOW_RUN"
                snap = (data.get("latest_snapshots") or {}).get("latest_cutoff_signal") or {}
                regime = snap.get("causal_regime") or {}
                top10 = snap.get("a2_top10") or []
            else:
                rec = data.get("recommended_candidate") or {}
                cname = rec.get("name", "recommended")
                verdict = data.get("verdict", "recorded")
                regime = data.get("latest_regime") or {}
                top10 = data.get("latest_top_10") or []

            lines.append(f"### `{title}` (Cutoff `{cutoff}` — Verdict: **{verdict}**)")
            if isinstance(rec, dict) and rec:
                ann_net = rec.get("ann_net_ret", rec.get("top_k_ann_net_ret"))
                ann_ex = rec.get("ann_excess_net", rec.get("top_k_ann_excess_net"))
                sharpe = rec.get("sharpe_net", rec.get("net_sharpe", rec.get("top_k_sharpe_net")))
                max_dd = rec.get("max_dd", rec.get("top_k_max_dd"))
                to = rec.get("avg_10d_turnover")
                lines.append(
                    f"- **L3 Shadow Candidate**: `{cname}` | **Ann Net**: `{_fmt_pct(ann_net)}` "
                    f"(Excess `{_fmt_pct(ann_ex)}`) | **Sharpe**: `{_fmt_num(sharpe)}` "
                    f"| **MaxDD**: `{_fmt_pct(max_dd)}` | **10d TO**: `{_fmt_num(to)}`"
                )
            if isinstance(regime, dict) and regime:
                lines.append(f"- **Current Causal Regime**: `{json.dumps(regime, sort_keys=True)}`")
            if top10:
                syms = [x["symbol"] if isinstance(x, dict) and "symbol" in x else str(x) for x in top10]
                lines.append(f"- **Latest Top-10 Shadow Basket**: `{', '.join(syms)}`")
            lines.append("")

    # 4. L3 Shadow Ledgers (append-only prospective tracking)
    ledger_dir = ROOT / "artifacts/shadow_ledgers"
    ledger_files = sorted(ledger_dir.glob("*.jsonl")) if ledger_dir.exists() else []
    if ledger_files:
        lines += [
            "## 4. L3 Prospective Shadow Ledgers (Cross-Sectional A/B vs. Asymmetric Event PK)",
            "",
            "| Shadow Model | Style / Group | Market | Entries | Latest As-Of | Exposure | Notes / VETO -> Backup | Entry SHA |",
            "| --- | --- | --- | ---: | --- | ---: | --- | --- |",
        ]
        asym_ledgers: list[dict[str, Any]] = []
        for lf in ledger_files:
            rows = [json.loads(x) for x in lf.read_text(encoding="utf-8").splitlines() if x.strip()]
            if not rows:
                continue
            last = rows[-1]
            va = last.get("veto_audit") or {}
            ep = last.get("event_positions") or {}
            if ep:
                grp = "Asymmetric Event"
                act_n = len(ep.get("active_positions") or [])
                trg_n = len(ep.get("fresh_triggers_today") or [])
                sub = f"`{act_n}/10` slots, `{trg_n}` fresh today"
                asym_ledgers.append(last)
            elif va.get("ab_group") == "B_ai_veto":
                grp = "Cross-Sec B (AI Veto)"
                rem = ",".join(va.get("removed_vetoes") or []) or "none"
                pro = ",".join(va.get("promoted_backups") or []) or "none"
                sub = f"`-{rem}` -> `+{pro}`"
            else:
                grp = "Cross-Sec A (Raw)"
                sub = "—"
            lines.append(
                f"| `{last['shadow_id']}` | {grp} | `{str(last['market']).upper()}` | {len(rows)} "
                f"| `{last['as_of_date']}` | `{last['exposure_dial']*100:.0f}%` | {sub} "
                f"| `{str(last['entry_sha256'])[:12]}` |"
            )
        lines.append("")

        if asym_ledgers:
            lines += [
                "### Asymmetric Event Models — Active Positions & `2.5 ATR` Hard Stops",
                "",
            ]
            for last in asym_ledgers:
                ep = last.get("event_positions") or {}
                active_pos = ep.get("active_positions") or []
                fresh = ep.get("fresh_triggers_today") or []
                lines.append(
                    f"**`{last['shadow_id']}`** (`{last['as_of_date']}` | Exposure `{last['exposure_dial']*100:.0f}%` | Fresh Triggers: `{len(fresh)}`)"
                )
                if active_pos:
                    lines += [
                        "",
                        "| Symbol | Entry Date | Entry Px | Hard Stop (2.5 ATR) | Latest Close | Unrealized | Held / Left |",
                        "| --- | --- | ---: | ---: | ---: | ---: | :---: |",
                    ]
                    for p in active_pos:
                        u_pct = _fmt_pct(p.get("unrealized_pct"))
                        lines.append(
                            f"| `{p['symbol']}` | `{p['entry_date']}` | {p['entry_price']:.2f} "
                            f"| **{p['hard_stop_2_5atr']:.2f}** | {p.get('latest_close', 0.0):.2f} "
                            f"| {u_pct} | {p['days_held']}d / {p['days_remaining']}d |"
                        )
                else:
                    lines.append("- _No active positions (100% CASH waiting for pitch)._")
                if fresh:
                    f_str = ", ".join(
                        f"`{x['symbol']}` (close {x['signal_close']:.2f}, est stop **{x['est_hard_stop_2_5atr']:.2f}**)"
                        for x in fresh
                    )
                    lines.append(f"- **Fresh Triggers Today (Enter Next Open)**: {f_str}")
                lines.append("")

    # 5. AI Risk-Veto Officer Alerts (latest dated memo)
    veto_files = sorted((ROOT / "artifacts/briefs").glob("ai_risk_veto_*.json"))
    if veto_files:
        veto = _load_json(veto_files[-1]) or {}
        lines += [
            f"## 5. AI Risk-Veto Officer Triage (`{veto.get('as_of_date', 'n/a')}`)",
            "",
        ]
        for sid, info in (veto.get("tracks") or {}).items():
            vetos = info.get("veto") or []
            watches = info.get("watch") or []
            passes = info.get("pass") or []
            lines.append(f"### `{sid}`")
            if vetos:
                for v in vetos:
                    label = f"{v['symbol']} {v['name']}" if v.get("name") else v["symbol"]
                    lines.append(f"- **VETO (`{label}`)**: {v['reason']}")
            else:
                lines.append("- **VETO**: None")
            if watches:
                w_syms = ", ".join(f"{w['symbol']}({w['name']})" if w.get("name") else w["symbol"] for w in watches)
                lines.append(f"- **WATCH**: {w_syms}")
            if passes:
                lines.append(f"- **PASS**: {', '.join(passes)}")
            lines.append("")

    lines += [
        "---",
        "_Generated by `scripts/generate_daily_decision_brief.py` (Personal AI CIO MVP)._",
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    content = build_brief()
    OUT_PATH.write_text(content, encoding="utf-8")
    print(f"Wrote Personal AI CIO Daily Decision Brief -> {OUT_PATH}")


if __name__ == "__main__":
    main()
