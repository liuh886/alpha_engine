"""Personal AI CIO — 30-Second Daily Decision Brief Generator.

Reads existing authoritative registries, formal catalog, system-health snapshot,
and Champion-vs-Challenger L2/L3 receipts to produce one concise Markdown brief.

Projection rules:
- The source receipt owns its verdict and recommended candidate.  This module
  never promotes, rewrites or substitutes either.
- Metrics are rendered only from the receipt's recommended candidate, and only
  when that candidate exists in the receipt's declared variants.
- Missing verdict/candidate/snapshot fields render as ``unassessed``.
- A veto memo is displayed only when explicitly supplied; no filename-based
  "latest memo" lookup is permitted.

No new database, scheduler, or web route. Strictly research_only=True, trade_ready=False.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_PATH = ROOT / "configs/strategies/registry.json"
CATALOG_PATH = ROOT / "data/research/formal_model_runs/catalog.json"
HEALTH_PATH = ROOT / "data/research/strategy_operations/system-health.json"
ARENA_DIR = ROOT / "artifacts/research_studies/champion_challenger_20261216"
LEDGER_DIR = ROOT / "artifacts/shadow_ledgers"
BRIEFS_DIR = ROOT / "artifacts/briefs"
OUT_PATH = BRIEFS_DIR / "daily_brief_latest.md"

UNASSESSED = "unassessed"
READY_VERDICT = "READY_FOR_L3_SHADOW_RUN"
VETO_REQUIRED_FIELDS = (
    "as_of_date",
    "decision_at",
    "published_at",
    "fetched_at",
    "model_id",
    "prompt_version",
    "approved_by",
    "approval_at",
)


def _load_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload if isinstance(payload, dict) else None


def _fmt_pct(val: float | None) -> str:
    if val is None:
        return "n/a"
    return f"{val * 100:+.2f}%"


def _fmt_num(val: float | None, digits: int = 2) -> str:
    if val is None:
        return "n/a"
    return f"{val:.{digits}f}"


def _project_arena_receipt(data: Mapping[str, Any], fallback_title: str) -> dict[str, Any]:
    """Project one receipt without inventing verdict, candidate or metrics."""

    title = str(data.get("track") or data.get("study") or fallback_title)
    cutoff = str(data.get("cutoff") or UNASSESSED)
    raw_verdict = data.get("verdict")
    verdict = raw_verdict.strip() if isinstance(raw_verdict, str) and raw_verdict.strip() else UNASSESSED
    variants = data.get("variants")
    variants_map: Mapping[str, Any] = variants if isinstance(variants, Mapping) else {}
    recommended = data.get("recommended_candidate")
    recommended_map: Mapping[str, Any] | None = (
        recommended if isinstance(recommended, Mapping) and recommended else None
    )

    candidate_name: str | None = None
    metrics: Mapping[str, Any] = {}
    issues: list[str] = []
    if recommended_map is None:
        issues.append("recommended_candidate_missing")
    else:
        raw_name = recommended_map.get("name")
        candidate_name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None
        if candidate_name is None:
            issues.append("recommended_candidate_name_missing")
        elif candidate_name not in variants_map:
            issues.append("recommended_candidate_not_in_variants")
        else:
            variant = variants_map.get(candidate_name)
            if isinstance(variant, Mapping):
                for key, value in variant.items():
                    if key in recommended_map and recommended_map[key] != value:
                        # Tolerate float formatting noise only when numerically equal.
                        rec_value = recommended_map[key]
                        if isinstance(value, (int, float)) and isinstance(rec_value, (int, float)):
                            if abs(float(value) - float(rec_value)) <= 1e-12:
                                continue
                        issues.append(f"recommended_metric_mismatch:{key}")
                        break
            metrics = recommended_map

    snapshots = data.get("latest_snapshots")
    snapshot: Mapping[str, Any] | None = None
    snapshot_issue: str | None = None
    if not isinstance(snapshots, Mapping):
        snapshot_issue = "latest_snapshots_missing"
    elif candidate_name is None or candidate_name not in snapshots:
        snapshot_issue = "recommended_snapshot_missing"
    else:
        candidate_snapshot = snapshots.get(candidate_name)
        if not isinstance(candidate_snapshot, Mapping):
            snapshot_issue = "recommended_snapshot_invalid"
        else:
            expected = {
                "candidate_name": candidate_name,
                "cutoff": cutoff,
                "data_hash": data.get("data_hash"),
                "slice_id": data.get("slice_id"),
            }
            for key, expected_value in expected.items():
                if expected_value is not None and candidate_snapshot.get(key) != expected_value:
                    snapshot_issue = f"snapshot_binding_mismatch:{key}"
                    break
            if snapshot_issue is None:
                snapshot = candidate_snapshot

    regime = data.get("latest_regime")
    regime_map = dict(regime) if isinstance(regime, Mapping) else {}
    if verdict == UNASSESSED:
        promotion_state = "unassessed"
    elif verdict == READY_VERDICT:
        promotion_state = (
            "authorized_by_source_receipt"
            if candidate_name and not issues and snapshot is not None
            else "closed"
        )
    else:
        promotion_state = "closed"
    return {
        "title": title,
        "cutoff": cutoff,
        "verdict": verdict,
        "candidate_name": candidate_name,
        "metrics": metrics,
        "issues": issues,
        "snapshot": snapshot,
        "snapshot_issue": snapshot_issue,
        "regime": regime_map,
        "promotion_state": promotion_state,
        "top10": list(snapshot.get("holdings") or []) if snapshot else [],
    }


def _veto_memo_status(memo: Mapping[str, Any] | None) -> tuple[str, list[str]]:
    if memo is None:
        return UNASSESSED, ["veto_memo_not_supplied"]
    missing = [field for field in VETO_REQUIRED_FIELDS if not str(memo.get(field) or "").strip()]
    if str(memo.get("schema_version", "")) != "2.0":
        missing.append("schema_version_2.0")
    return ("provenance_complete" if not missing else UNASSESSED), missing


def _ledger_rows(path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    entries: list[dict[str, Any]] = []
    errata: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)
        if not isinstance(row, dict):
            continue
        if row.get("record_type") == "errata":
            errata.append(row)
        else:
            entries.append(row)
    return entries, errata


def build_brief(
    *,
    registry_path: Path = REGISTRY_PATH,
    catalog_path: Path = CATALOG_PATH,
    health_path: Path = HEALTH_PATH,
    arena_dir: Path = ARENA_DIR,
    ledger_dir: Path = LEDGER_DIR,
    briefs_dir: Path = BRIEFS_DIR,
    veto_memo_path: Path | None = None,
    now_utc: datetime | None = None,
) -> str:
    registry = _load_json(registry_path) or {}
    catalog = _load_json(catalog_path) or {}
    health = _load_json(health_path) or {}

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    stamp = now.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    cat_by_ver = {
        str(r.get("model_version_id")): r
        for r in catalog.get("records", [])
        if isinstance(r, dict)
    }
    health_by_strat = {
        str(s.get("strategy_id")): s
        for s in health.get("strategies", [])
        if isinstance(s, dict)
    }

    lines: list[str] = [
        f"# Personal AI CIO — Daily Decision Brief ({stamp})",
        "",
        "> Boundary: `research_only=true`, `trade_ready=false` | Personal Go-Live Single-Operator Mode",
        "",
        "## 1. Data & Market Freshness",
        "",
        "| Market | Provider Cutoff | Expected Cutoff | State | Sessions Behind |",
        "| --- | --- | --- | --- | ---: |",
    ]
    for market in health.get("markets", []) or []:
        if not isinstance(market, dict):
            continue
        stale = market.get("staleness") if isinstance(market.get("staleness"), dict) else {}
        lines.append(
            f"| **{str(market.get('market', '')).upper()}** | `{market.get('provider_cutoff', 'n/a')}` "
            f"| `{market.get('market_expected_cutoff', 'n/a')}` | `{market.get('state', 'unknown')}` "
            f"| {stale.get('sessions_behind', 'n/a')} |"
        )
    if not health.get("markets"):
        lines.append("| — | n/a | n/a | `unassessed` | n/a |")

    lines += [
        "",
        "## 2. Active Champion Fleet (Formal Baselines)",
        "",
        "| Strategy | Market | Cadence | Formal Cutoff | Status |",
        "| --- | --- | --- | --- | --- |",
    ]
    for strat in registry.get("strategies", []) or []:
        if not isinstance(strat, dict):
            continue
        sid = str(strat.get("strategy_id", ""))
        ver = str(strat.get("model_version_id", ""))
        cat = cat_by_ver.get(ver, {})
        hs = health_by_strat.get(sid, {})
        frozen_tag = " *(Contract Frozen)*" if sid == "cn_27" else ""
        stages = hs.get("stages") if isinstance(hs.get("stages"), dict) else {}
        stage_formal = stages.get("formal", "unknown")
        lines.append(
            f"| **{strat.get('display_name', sid)}**{frozen_tag} | `{str(strat.get('market', '')).upper()}` "
            f"| {strat.get('decision_cadence', 'n/a')} | `{cat.get('evidence_cutoff', 'n/a')}` "
            f"| `formal:{stage_formal}` |"
        )
    if not registry.get("strategies"):
        lines.append("| — | — | — | `unassessed` | `unassessed` |")

    lines += [
        "",
        "## 3. Champion-vs-Challenger Arena (L2 receipts — source-projected only)",
        "",
    ]
    arena_files = sorted(arena_dir.glob("*_l2_challenger.json")) if arena_dir.is_dir() else []
    if not arena_files:
        lines.append("_No L2 challenger receipts found in the supplied arena directory._")
    else:
        for arena_file in arena_files:
            raw = _load_json(arena_file)
            if raw is None:
                lines.append(f"### `{arena_file.stem}` (Cutoff `unassessed` — Verdict: **{UNASSESSED}**)")
                lines.append("- **Source receipt**: `unreadable`")
                lines.append("")
                continue
            projection = _project_arena_receipt(raw, arena_file.stem)
            lines.append(
                f"### `{projection['title']}` (Cutoff `{projection['cutoff']}` — Verdict: **{projection['verdict']}**)"
            )
            lines.append(
                f"- **L3 Shadow Promotion**: `{projection['promotion_state']}`"
                + (
                    " — source verdict does not authorize promotion."
                    if projection["promotion_state"] == "closed"
                    else ""
                )
                + (
                    " — missing receipt fields; promotion forbidden."
                    if projection["promotion_state"] == "unassessed"
                    else ""
                )
            )
            candidate_name = projection["candidate_name"]
            metrics = projection["metrics"]
            if candidate_name and not projection["issues"]:
                ann_net = metrics.get("ann_net_ret", metrics.get("top_k_ann_net_ret"))
                ann_ex = metrics.get("ann_excess_net", metrics.get("top_k_ann_excess_net"))
                sharpe = metrics.get("sharpe_net", metrics.get("net_sharpe", metrics.get("top_k_sharpe_net")))
                max_dd = metrics.get("max_dd", metrics.get("top_k_max_dd"))
                turnover = metrics.get("avg_10d_turnover")
                lines.append(
                    f"- **Recommended Candidate**: `{candidate_name}` | **Ann Net**: `{_fmt_pct(ann_net)}` "
                    f"(Excess `{_fmt_pct(ann_ex)}`) | **Sharpe**: `{_fmt_num(sharpe)}` "
                    f"| **MaxDD**: `{_fmt_pct(max_dd)}` | **10d TO**: `{_fmt_num(turnover)}`"
                )
            else:
                lines.append(
                    f"- **Recommended Candidate**: `{candidate_name or UNASSESSED}` "
                    f"| **Metrics**: `{UNASSESSED}` | **Issues**: `{', '.join(projection['issues']) or 'none'}`"
                )
            snapshot = projection["snapshot"]
            if snapshot is not None:
                holdings = ", ".join(str(symbol) for symbol in snapshot.get("holdings") or [])
                lines.append(
                    f"- **Latest Snapshot**: version `{snapshot.get('selection_version', UNASSESSED)}` "
                    f"| hold_rank `{snapshot.get('hold_rank', 'n/a')}` "
                    f"| initialization `{snapshot.get('initialization')}` | holdings `{holdings}`"
                )
            else:
                lines.append(
                    f"- **Latest Snapshot**: `{UNASSESSED}` ({projection['snapshot_issue'] or 'missing'})"
                )
            if projection["regime"]:
                lines.append(
                    f"- **Latest Regime**: `{json.dumps(projection['regime'], sort_keys=True)}`"
                )
            lines.append("")

    # 4. L3 Shadow Ledgers (append-only prospective tracking)
    ledger_files = sorted(ledger_dir.glob("*.jsonl")) if ledger_dir.is_dir() else []
    if ledger_files:
        lines += [
            "## 4. L3 Shadow Ledgers (append-only; errata rows are preserved separately)",
            "",
            "| Shadow Model | Group | Market | Entries | Latest As-Of | Exposure | Notes | Kind | Entry SHA |",
            "| --- | --- | --- | ---: | --- | ---: | --- | --- | --- |",
        ]
        asym_ledgers: list[dict[str, Any]] = []
        for ledger_file in ledger_files:
            try:
                rows, errata = _ledger_rows(ledger_file)
            except (OSError, json.JSONDecodeError):
                continue
            if not rows:
                continue
            last = rows[-1]
            veto_audit = last.get("veto_audit") if isinstance(last.get("veto_audit"), dict) else {}
            event_positions = last.get("event_positions") if isinstance(last.get("event_positions"), dict) else {}
            if event_positions:
                group = "Asymmetric Event"
                active_n = len(event_positions.get("active_positions") or [])
                trigger_n = len(event_positions.get("fresh_triggers_today") or [])
                note = f"`{active_n}/10` slots, `{trigger_n}` fresh today"
                asym_ledgers.append(last)
            elif veto_audit.get("ab_group") == "B_ai_veto":
                group = "Cross-Sec B (AI Veto)"
                if veto_audit.get("veto_memo_sha256") and veto_audit.get("input_basket_sha256"):
                    removed = ",".join(veto_audit.get("removed_vetoes") or []) or "none"
                    promoted = ",".join(veto_audit.get("promoted_backups") or []) or "none"
                    note = f"`-{removed}` -> `+{promoted}`"
                else:
                    note = "veto provenance `unassessed`"
            else:
                group = "Cross-Sec A (Raw)"
                note = "—"
            if errata:
                note += f"; errata×{len(errata)}"
            exposure = last.get("exposure_dial")
            exposure_text = f"{float(exposure) * 100:.0f}%" if isinstance(exposure, (int, float)) else "n/a"
            lines.append(
                f"| `{last.get('shadow_id', 'unknown')}` | {group} | `{str(last.get('market', '')).upper()}` "
                f"| {len(rows)} | `{last.get('as_of_date', 'n/a')}` | `{exposure_text}` | {note} "
                f"| `{last.get('record_kind', 'unspecified')}` | `{str(last.get('entry_sha256', ''))[:12]}` |"
            )
        lines.append("")

        if asym_ledgers:
            lines += [
                "### Asymmetric Event Models — Active Positions & `2.5 ATR` Hard Stops",
                "",
            ]
            for last in asym_ledgers:
                event_positions = last.get("event_positions") or {}
                active_positions = event_positions.get("active_positions") or []
                fresh = event_positions.get("fresh_triggers_today") or []
                exposure = last.get("exposure_dial")
                exposure_text = f"{float(exposure) * 100:.0f}%" if isinstance(exposure, (int, float)) else "n/a"
                lines.append(
                    f"**`{last.get('shadow_id', 'unknown')}`** (`{last.get('as_of_date', 'n/a')}` "
                    f"| Exposure `{exposure_text}` | Fresh Triggers: `{len(fresh)}`)"
                )
                if active_positions:
                    lines += [
                        "",
                        "| Symbol | Entry Date | Entry Px | Hard Stop (2.5 ATR) | Latest Close | Unrealized | Held / Left |",
                        "| --- | --- | ---: | ---: | ---: | ---: | :---: |",
                    ]
                    for position in active_positions:
                        if not isinstance(position, dict):
                            continue
                        lines.append(
                            f"| `{position.get('symbol', 'n/a')}` | `{position.get('entry_date', 'n/a')}` "
                            f"| {position.get('entry_price', 0.0):.2f} "
                            f"| **{position.get('hard_stop_2_5atr', 0.0):.2f}** "
                            f"| {position.get('latest_close', 0.0):.2f} "
                            f"| {_fmt_pct(position.get('unrealized_pct'))} "
                            f"| {position.get('days_held', 0)}d / {position.get('days_remaining', 0)}d |"
                        )
                else:
                    lines.append("- _No active positions (100% CASH waiting for pitch)._")
                if fresh:
                    trigger_text = ", ".join(
                        f"`{x.get('symbol', 'n/a')}` (close {x.get('signal_close', 0.0):.2f}, "
                        f"est stop **{x.get('est_hard_stop_2_5atr', 0.0):.2f}**)"
                        for x in fresh
                        if isinstance(x, dict)
                    )
                    lines.append(f"- **Fresh Triggers Today (Enter Next Open)**: {trigger_text}")
                lines.append("")

    # 5. AI Risk-Veto Officer Alerts (explicit memo only; never filename-selected)
    lines += ["## 5. AI Risk-Veto Officer Triage", ""]
    veto_path, veto_memo, veto_error = (
        (None, None, "veto_memo_not_supplied")
        if veto_memo_path is None
        else (Path(veto_memo_path), _load_json(Path(veto_memo_path)), None)
    )
    if veto_memo is None:
        lines.append(
            f"_No veto memo projected (`{veto_error or 'unreadable'}`). Group B stays closed._"
        )
        lines.append("")
    else:
        memo_status, missing = _veto_memo_status(veto_memo)
        lines += [
            f"Memo as-of `{veto_memo.get('as_of_date', 'n/a')}` — status `{memo_status}`"
            + (f" (missing: {', '.join(missing)})" if missing else ""),
            "",
        ]
        tracks = veto_memo.get("tracks")
        for track_id, info in (tracks or {}).items() if isinstance(tracks, Mapping) else []:
            if not isinstance(info, Mapping):
                continue
            lines.append(f"### `{track_id}`")
            veto_items = info.get("veto") or []
            if veto_items:
                for item in veto_items:
                    if not isinstance(item, Mapping):
                        continue
                    label = f"{item.get('symbol', '')} {item.get('name', '')}".strip()
                    lines.append(f"- **VETO (`{label}`)**: {item.get('reason', 'n/a')}")
            else:
                lines.append("- **VETO**: None")
            watches = info.get("watch") or []
            if watches:
                watch_text = ", ".join(
                    f"{w.get('symbol')}({w.get('name')})" if isinstance(w, dict) and w.get("name") else str(w.get("symbol") if isinstance(w, dict) else w)
                    for w in watches
                )
                lines.append(f"- **WATCH**: {watch_text}")
            passes = info.get("pass") or []
            if passes:
                lines.append(f"- **PASS**: {', '.join(str(s) for s in passes)}")
            lines.append("")

    lines += [
        "---",
        "_Generated by `scripts/generate_daily_decision_brief.py` (source-projected; no promotion authority)._",
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arena-dir", type=Path, default=ARENA_DIR)
    parser.add_argument("--ledger-dir", type=Path, default=LEDGER_DIR)
    parser.add_argument("--veto-memo", type=Path, default=None)
    parser.add_argument("--output", type=Path, default=OUT_PATH)
    args = parser.parse_args()
    content = build_brief(
        arena_dir=args.arena_dir,
        ledger_dir=args.ledger_dir,
        veto_memo_path=args.veto_memo,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(content, encoding="utf-8")
    print(f"Wrote Personal AI CIO Daily Decision Brief -> {args.output}")


if __name__ == "__main__":
    main()
