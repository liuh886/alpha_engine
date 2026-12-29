"""Run the frozen paired US x1.3 close-mark vs next-open reconciliation.

Reads retained formal evidence and governed market-evidence bars; never
overwrites formal history and never alters model/pool/cost contracts.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.research.market_session_clock import exchange_sessions  # noqa: E402
from src.research.us_x1_3_execution_reconciliation import paired_execution_reconciliation  # noqa: E402

DEFAULT_CONFIG = ROOT / "configs/research_experiments/us_x1_3_execution_timing_reconciliation_20261222.yaml"
DEFAULT_FORMAL_ROOT = ROOT / "data/research/formal_model_runs"
DEFAULT_EVIDENCE_ROOT = ROOT / "data/research/market_evidence/us/symbols"
DEFAULT_OUTPUT = ROOT / "artifacts/research_studies/us_x1_3_execution_reconciliation_20261222/reconciliation.json"


def _load_json(path: Path) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"expected JSON object: {path}")
    return payload


def _usx13_bundle(formal_root: Path, *, expected_bundle: str | None = None) -> tuple[dict, dict, dict]:
    catalog = _load_json(formal_root / "catalog.json")
    matches = [
        row for row in catalog.get("records", [])
        if isinstance(row, dict) and row.get("model_version_id") == "us_x1_3"
    ]
    if len(matches) != 1:
        raise ValueError("expected exactly one formal US x1.3 catalog record")
    manifest_path = formal_root / str(matches[0]["manifest_path"])
    if expected_bundle and manifest_path.parent.name != expected_bundle:
        raise ValueError(f"frozen experiment requires archive {expected_bundle}")
    manifest = _load_json(manifest_path)
    sections = {row["section_id"]: row["path"] for row in manifest.get("sections", [])}
    base = manifest_path.parent
    portfolio = _load_json(base / sections["portfolio"])
    performance = _load_json(base / sections["performance"])
    return manifest, portfolio, performance


def build_periods(
    *,
    formal_root: Path,
    evidence_root: Path,
    cutoff: str | None = None,
    expected_bundle: str | None = None,
) -> tuple[list[dict], dict]:
    manifest, portfolio, performance = _usx13_bundle(formal_root, expected_bundle=expected_bundle)
    archive_end = str(manifest.get("evidence_cutoff") or "")
    effective_cutoff = cutoff or archive_end
    if not archive_end or effective_cutoff > archive_end:
        raise ValueError("requested cutoff beyond formal evidence")
    calendar = exchange_sessions("us", "2024-01-01", effective_cutoff)
    index = {day: i for i, day in enumerate(calendar)}
    signals = {}
    for signal in portfolio.get("signals", []):
        if signal.get("window_role") == "prospective_unrealized":
            continue
        day = signal["signal_date"]
        if day <= effective_cutoff:
            if day in signals:
                raise ValueError(f"duplicate signal on {day}")
            signals[day] = signal
    report_rows = [
        row for row in performance.get("report", [])
        if isinstance(row, dict)
        and not row.get("provisional_mtm")
        and row.get("holding_end_date")
        and str(row.get("holding_end_date")) <= effective_cutoff
    ]
    price_cache: dict[str, dict[str, dict[str, float]]] = {}

    def _prices(symbol: str) -> dict[str, dict[str, float]]:
        if symbol not in price_cache:
            path = evidence_root / f"{symbol}.json"
            if not path.is_file():
                price_cache[symbol] = {}
            else:
                payload = _load_json(path)
                price_cache[symbol] = {
                    str(bar.get("time")): {
                        "open": float(bar["open"]),
                        "close": float(bar["close"]),
                    }
                    for bar in payload.get("bars", [])
                    if isinstance(bar, dict)
                    and bar.get("time") in index
                    and bar.get("open") is not None
                    and bar.get("close") is not None
                }
        return price_cache[symbol]

    periods: list[dict] = []
    alignment: list[dict] = []
    seen: set[str] = set()
    for row in sorted(report_rows, key=lambda item: str(item.get("date"))):
        signal_date = str(row.get("date"))
        if signal_date in seen:
            raise ValueError(f"duplicate report on {signal_date}")
        seen.add(signal_date)
        signal = signals.get(signal_date)
        weights = signal.get("target_weights") if signal else None
        holding_end = str(row["holding_end_date"])
        start = index.get(signal_date)
        reason = None
        if start is None or index.get(holding_end) != start + 10:
            reason = "invalid_holding_window"
        elif start + 11 >= len(calendar):
            reason = "next_open_after_cutoff"
        elif not signal:
            reason = "missing_signal"
        elif not isinstance(weights, dict) or len(weights) != 15 or not all(
            isinstance(v, (int, float)) and math.isclose(v, 1 / 15, abs_tol=1e-8)
            for v in weights.values()
        ):
            reason = "invalid_target_basket"
        else:
            targets = signal.get("ranked_targets") or []
            if len(targets) != 15 or {v["instrument"] for v in targets} != set(weights):
                reason = "incomplete_target_evidence"
            elif any(
                type(v.get("reference_price")) not in (int, float)
                or not math.isfinite(v["reference_price"]) or v["reference_price"] <= 0
                for v in targets
            ):
                reason = "missing_signal_reference_price"
        if reason:
            periods.append({"signal_date": signal_date, "unavailable_reason": reason})
            continue
        assert start is not None and isinstance(weights, dict)
        next_entry, next_exit = calendar[start + 1], calendar[start + 11]
        close_entry, close_exit, open_entry, open_exit = {}, {}, {}, {}
        for symbol in weights:
            bars = _prices(symbol)
            if signal_date in bars:
                close_entry[symbol] = bars[signal_date]["close"]
            if holding_end in bars:
                close_exit[symbol] = bars[holding_end]["close"]
            if next_entry in bars:
                open_entry[symbol] = bars[next_entry]["open"]
            if next_exit in bars:
                open_exit[symbol] = bars[next_exit]["open"]
        periods.append(
            {
                "signal_date": signal_date,
                "holding_end_date": holding_end,
                "next_open_entry_date": next_entry or "",
                "next_open_exit_date": next_exit or "",
                "target_weights": {str(k): float(v) for k, v in weights.items()},
                "turnover": row.get("turnover"),
                "close_entry_prices": close_entry,
                "close_exit_prices": close_exit,
                "open_entry_prices": open_entry,
                "open_exit_prices": open_exit,
            }
        )
        alignment.append(
            {
                "signal_date": signal_date,
                "formal_period_return": row.get("period_return"),
                "formal_turnover": row.get("turnover"),
            }
        )
    return periods, {"cutoff": effective_cutoff, "formal_rows": alignment}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--formal-root", type=Path, default=DEFAULT_FORMAL_ROOT)
    parser.add_argument("--evidence-root", type=Path, default=DEFAULT_EVIDENCE_ROOT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--cutoff", default=None)
    args = parser.parse_args()
    import yaml

    config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    if not isinstance(config, dict) or config.get("experiment_id") != "us_x1_3_execution_timing_reconciliation_20261222":
        raise SystemExit("frozen reconciliation config identity mismatch")
    if config.get("research_only") is not True or config.get("trade_ready") is not False:
        raise SystemExit("frozen reconciliation boundary invalid")
    periods, meta = build_periods(
        formal_root=args.formal_root, evidence_root=args.evidence_root, cutoff=args.cutoff,
        expected_bundle=Path(config["arms"]["close_research_mark"]["existing_formal_source"]).name,
    )
    report = paired_execution_reconciliation(
        periods=periods,
        cost_bps=float((config.get("paired_design") or {}).get("same_cost_bps", 20.0)),
        holding_sessions=int((config.get("paired_design") or {}).get("holding_sessions", 10)),
    )
    report["experiment_id"] = config["experiment_id"]
    report["evidence_cutoff"] = meta["cutoff"]
    report["config_path"] = str(args.config.relative_to(ROOT).as_posix()) if args.config.is_relative_to(ROOT) else str(args.config)
    # Compare the close arm against retained formal period returns when present.
    formal_by_date = {
        str(row["signal_date"]): row for row in meta["formal_rows"]
    }
    diffs = []
    for row in report.get("periods", []):
        formal = formal_by_date.get(row["signal_date"])
        if formal and formal.get("formal_period_return") is not None:
            diffs.append(abs(row["close_arm_net_return"] - float(formal["formal_period_return"])))
    if diffs:
        report["formal_close_arm_alignment"] = {
            "n_periods_compared": len(diffs),
            "max_abs_difference": round(max(diffs), 12),
            "note": "Close-arm net return is expected to reconcile with retained formal period_return; any difference is reported, not hidden.",
        }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output:
        output.write(json.dumps(report, indent=1, sort_keys=True) + "\n")
    print(json.dumps({
        "status": report["status"],
        "usable_periods": report["usable_periods"],
        "skipped_periods": report["skipped_periods"],
        "summary": report.get("summary"),
        "formal_close_arm_alignment": report.get("formal_close_arm_alignment"),
        "output": str(args.output),
    }, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
