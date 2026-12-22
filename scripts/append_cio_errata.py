"""Append-only errata for the 2026-12-16 Personal AI CIO prototype artifacts.

Originals are never edited or deleted.  Markdown briefs receive an appended
errata section with a stable HTML marker; JSONL ledgers receive an errata row
with ``record_type="errata"``.  Re-running the same errata id is idempotent.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def append_brief_errata(
    brief_path: Path,
    *,
    errata_id: str,
    reason: str,
    recorded_at_utc: str | None = None,
) -> dict[str, Any]:
    path = Path(brief_path)
    if not path.is_file():
        return {"status": "missing", "path": str(path), "errata_id": errata_id}
    marker = f"<!-- errata:{errata_id} -->"
    text = path.read_text(encoding="utf-8")
    if marker in text:
        return {"status": "already_recorded", "path": str(path), "errata_id": errata_id}
    stamp = recorded_at_utc or _now_utc()
    section = (
        "\n\n---\n\n"
        f"## Errata ({errata_id})\n\n"
        f"{marker}\n"
        f"- Recorded at UTC: `{stamp}`\n"
        "- Scope: appended correction only; original text above is preserved unchanged.\n"
        f"- Reason: {reason}\n"
    )
    with path.open("a", encoding="utf-8") as handle:
        handle.write(section)
    return {"status": "appended", "path": str(path), "errata_id": errata_id}


def append_ledger_errata(
    ledger_path: Path,
    *,
    errata_id: str,
    reason: str,
    recorded_at_utc: str | None = None,
) -> dict[str, Any]:
    path = Path(ledger_path)
    if not path.is_file():
        return {"status": "missing", "path": str(path), "errata_id": errata_id}
    existing = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if any(row.get("record_type") == "errata" and row.get("errata_id") == errata_id for row in existing):
        return {"status": "already_recorded", "path": str(path), "errata_id": errata_id}
    entries = [row for row in existing if row.get("record_type") != "errata"]
    if not entries:
        return {"status": "no_entry", "path": str(path), "errata_id": errata_id}
    last = entries[-1]
    core = {
        "schema_version": "1.0",
        "record_type": "errata",
        "errata_id": errata_id,
        "shadow_id": last.get("shadow_id"),
        "as_of_date": last.get("as_of_date"),
        "applies_to_entry_sha256": last.get("entry_sha256"),
        "reason": reason,
        "recorded_at_utc": recorded_at_utc or _now_utc(),
        "research_only": True,
        "trade_ready": False,
    }
    core["errata_sha256"] = hashlib.sha256(
        json.dumps(core, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(core, sort_keys=True, allow_nan=False) + "\n")
    return {"status": "appended", "path": str(path), "errata_id": errata_id}


def apply_default_errata(
    artifacts_root: Path | None = None,
    *,
    recorded_at_utc: str | None = None,
) -> list[dict[str, Any]]:
    """Append the known 2026-12-16 corrections to local (untracked) artifacts."""

    root = Path(artifacts_root) if artifacts_root is not None else ROOT / "artifacts"
    results: list[dict[str, Any]] = []
    brief = root / "briefs" / "daily_brief_latest.md"
    results.append(
        append_brief_errata(
            brief,
            errata_id="cio-mvp-20261216-source-projection",
            reason=(
                "The 2026-12-16 brief hard-coded READY_FOR_L3_SHADOW_RUN and displayed "
                "CN_Floor10_H15_20bps while the source receipt verdict was "
                "NEEDS_FURTHER_RESEARCH and its recommended candidate was "
                "CN_Floor10_H20_20bps. This errata supersedes the promotion claim; "
                "the original brief is retained unchanged."
            ),
            recorded_at_utc=recorded_at_utc,
        )
    )
    ledger_dir = root / "shadow_ledgers"
    results.append(
        append_ledger_errata(
            ledger_dir / "cn130_floor10_h15.jsonl",
            errata_id="cn130-h15-not-recommended-20261216",
            reason=(
                "Recorded from CN_Floor10_H15_20bps, which was not the receipt's "
                "recommended candidate; source verdict was NEEDS_FURTHER_RESEARCH. "
                "Treat as historical demo / not qualified; do not backfill or promote."
            ),
            recorded_at_utc=recorded_at_utc,
        )
    )
    for name in ("us87_a2_h20_ma100_ab_veto.jsonl", "cn130_floor10_h15_ab_veto.jsonl"):
        results.append(
            append_ledger_errata(
                ledger_dir / name,
                errata_id="veto-provenance-unassessed-20261216",
                reason=(
                    "Group B was recorded with a qualitative memo dated 2026-12-16 applied "
                    "to a 2026-11 basket; the memo lacked published/fetched timestamps, "
                    "source snapshot hashes, model/prompt version and approval record. "
                    "Group B is closed and this record is a historical demo only."
                ),
                recorded_at_utc=recorded_at_utc,
            )
        )
    for name in (
        "us87_a2_h20_ma100.jsonl",
        "cn130_ignition_asymmetric_v1.jsonl",
        "us87_vcp_asymmetric_v1.jsonl",
    ):
        results.append(
            append_ledger_errata(
                ledger_dir / name,
                errata_id="historical-demo-timing-20261216",
                reason=(
                    "Recorded on 2026-12-16 using a basket whose data cutoff was 2026-11-19 "
                    "or 2026-11-27; not a decision knowable at the basket date. "
                    "Classify as historical demo, not qualified prospective evidence."
                ),
                recorded_at_utc=recorded_at_utc,
            )
        )
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts-root", type=Path, default=ROOT / "artifacts")
    parser.add_argument("--recorded-at-utc", default=None)
    args = parser.parse_args()
    for result in apply_default_errata(args.artifacts_root, recorded_at_utc=args.recorded_at_utc):
        print(f"[{result['status']}] {result['path']} :: {result['errata_id']}")


if __name__ == "__main__":
    main()
