"""Operator rollback of one factor latest pointer to a verified older snapshot."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.factor_api.contracts import load_allowlist  # noqa: E402
from src.factor_api.store import FactorSnapshotStore, FileSystemBackend, S3ObjectBackend  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store-root", type=Path, default=ROOT / "artifacts/factor_results")
    parser.add_argument("--storage", choices=("filesystem", "s3-env"), default="filesystem")
    parser.add_argument("--allowlist", type=Path, default=ROOT / "configs/factor_api/publication_allowlist.json")
    parser.add_argument("--factor-id", required=True)
    parser.add_argument("--version", default="1.0")
    parser.add_argument("--pool", default="us_selected_equities_v2")
    parser.add_argument("--snapshot-id", required=True)
    parser.add_argument("--operator", required=True)
    parser.add_argument("--reason", required=True)
    parser.add_argument("--recorded-at", required=True)
    args = parser.parse_args()
    allowlist = load_allowlist(args.allowlist)
    entry = next(
        (
            row
            for row in allowlist["entries"]
            if row["factor_id"] == args.factor_id
            and row["factor_version"] == args.version
            and row["pool_id"] == args.pool
        ),
        None,
    )
    if entry is None:
        raise SystemExit("allowlist entry not found")
    store = FactorSnapshotStore(
        FileSystemBackend(args.store_root)
        if args.storage == "filesystem"
        else S3ObjectBackend.from_env()
    )
    result = store.rollback_latest(
        factor_id=args.factor_id,
        factor_version=args.version,
        pool_id=args.pool,
        snapshot_id=args.snapshot_id,
        operator=args.operator,
        reason=args.reason,
        recorded_at_utc=args.recorded_at,
        entry=entry,
    )
    print(json.dumps(result, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
