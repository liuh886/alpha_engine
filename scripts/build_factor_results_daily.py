"""Bounded daily batch entry for private Factor API v1 snapshots.

Designed to run after the existing selected-pool data refresh succeeds (or
manually for a bounded backfill via ``--as-of``).  It never trains models,
searches factors or runs backtests.  Each allowlisted factor/version/pool is
independent: one failure records a failure receipt and leaves its previous
pointer untouched while other factors continue.  The workflow integration
template is in deploy/factor_api/README.md; no new workflow file is added
because the repository workflow budget is 25/25.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.factor_api.contracts import load_allowlist  # noqa: E402
from src.factor_api.freshness import MarketSchedule, iso_z, parse_utc  # noqa: E402
from src.factor_api.publication import (  # noqa: E402
    PublicationBlocked,
    publish_snapshot,
    record_failure,
)
from src.factor_api.store import FactorSnapshotStore, FileSystemBackend, S3ObjectBackend, StoreError  # noqa: E402
from src.factors.ohlcv_results import FactorComputationBlocked, build_governed_factor_result  # noqa: E402

DEFAULT_ALLOWLIST = ROOT / "configs/factor_api/publication_allowlist.json"
DEFAULT_SCHEDULE = ROOT / "configs/factor_api/market_schedule.json"
DEFAULT_STORE = ROOT / "artifacts/factor_results"


def select_target_session(
    *, schedule: MarketSchedule, entry: dict[str, Any], now_utc: datetime
) -> str | None:
    """Return the latest session whose data-availability delay has elapsed."""

    now = parse_utc(now_utc)
    target: str | None = None
    for row in schedule.sessions(entry["market"]):
        if schedule.available_at(entry, row.session) <= now:
            target = row.session
        else:
            break
    return target


def run_daily(
    *,
    root: Path,
    allowlist: dict[str, Any],
    schedule: MarketSchedule,
    store: FactorSnapshotStore,
    now_utc: datetime,
    as_of_override: str | None = None,
    factor_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    now_text = iso_z(now_utc)
    selected_entries = [
        entry
        for entry in allowlist["entries"]
        if not factor_ids or entry["factor_id"] in factor_ids
    ]
    for entry in selected_entries:
        target = as_of_override or select_target_session(
            schedule=schedule, entry=entry, now_utc=now_utc
        )
        if target is None:
            reason = "no_data_available_session_yet"
            failure_key = record_failure(
                store,
                entry=entry,
                reason=reason,
                details={"now_utc": now_text},
                failed_at_utc=now_text,
            )
            results.append(
                {"factor_id": entry["factor_id"], "pool": entry["pool_id"], "status": "blocked",
                 "reasons": [reason], "failure_receipt_key": failure_key}
            )
            continue
        try:
            result = build_governed_factor_result(
                root=root,
                factor_id=entry["factor_id"],
                factor_version=entry["factor_version"],
                pool_id=entry["pool_id"],
                market=entry["market"],
                as_of=target,
            )
            published = publish_snapshot(
                store,
                root=root,
                entry=entry,
                result=result,
                schedule=schedule,
                computed_at_utc=now_text,
                published_at_utc=now_text,
                correction_reason=None,
            )
            results.append(
                {
                    "factor_id": entry["factor_id"],
                    "factor_version": entry["factor_version"],
                    "pool": entry["pool_id"],
                    "as_of": published["as_of"],
                    "status": published["status"],
                    "pointer_status": published.get("pointer_status"),
                    "snapshot_id": published["snapshot_id"],
                    "revision": published["revision"],
                    "coverage": published["coverage"],
                }
            )
        except (FactorComputationBlocked, PublicationBlocked, StoreError) as exc:
            reasons = getattr(exc, "reasons", None) or [str(exc)]
            failure_key = record_failure(
                store,
                entry=entry,
                reason=";".join(str(reason) for reason in reasons),
                details={"target_session": target, "now_utc": now_text},
                failed_at_utc=now_text,
            )
            results.append(
                {
                    "factor_id": entry["factor_id"],
                    "factor_version": entry["factor_version"],
                    "pool": entry["pool_id"],
                    "target_session": target,
                    "status": "blocked",
                    "reasons": [str(reason) for reason in reasons],
                    "failure_receipt_key": failure_key,
                }
            )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--store-root", type=Path, default=DEFAULT_STORE)
    parser.add_argument("--storage", choices=("filesystem", "s3-env"), default="filesystem")
    parser.add_argument("--allowlist", type=Path, default=DEFAULT_ALLOWLIST)
    parser.add_argument("--schedule", type=Path, default=DEFAULT_SCHEDULE)
    parser.add_argument("--factor-id", action="append", default=None)
    parser.add_argument("--as-of", default=None)
    parser.add_argument("--now", default=None)
    args = parser.parse_args()
    now = (
        parse_utc(args.now)
        if args.now
        else datetime.now(timezone.utc)
    )
    allowlist = load_allowlist(args.allowlist)
    schedule = MarketSchedule.from_file(args.schedule)
    store = FactorSnapshotStore(
        FileSystemBackend(args.store_root)
        if args.storage == "filesystem"
        else S3ObjectBackend.from_env()
    )
    results = run_daily(
        root=args.root.resolve(),
        allowlist=allowlist,
        schedule=schedule,
        store=store,
        now_utc=now,
        as_of_override=args.as_of,
        factor_ids=args.factor_id,
    )
    print(json.dumps({"now_utc": iso_z(now), "results": results}, indent=1, sort_keys=True))
    return 1 if any(row["status"] == "blocked" for row in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
