"""Generate and publish one private Factor API v1 snapshot (local/manual entry).

Example:
  python -m scripts.generate_factor_result \
    --factor-id ohlcv.momentum.ret_5d --version 1.0 \
    --pool us_selected_equities_v2 --as-of 2026-12-21 \
    --source synthetic --fixture tests/fixtures/factor_api/synthetic_ret5d_us_pool.json \
    --store-root artifacts/factor_results
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.factor_api.contracts import load_allowlist  # noqa: E402
from src.factor_api.freshness import MarketSchedule, iso_z  # noqa: E402
from src.factor_api.publication import (  # noqa: E402
    PublicationBlocked,
    publish_snapshot,
    record_failure,
)
from src.factor_api.store import (  # noqa: E402
    FactorSnapshotStore,
    FileSystemBackend,
    S3ObjectBackend,
    StoreError,
)
from src.factors.ohlcv_results import (  # noqa: E402
    FactorComputationBlocked,
    build_governed_factor_result,
    build_synthetic_factor_result,
)

DEFAULT_ALLOWLIST = ROOT / "configs/factor_api/publication_allowlist.json"
DEFAULT_SCHEDULE = ROOT / "configs/factor_api/market_schedule.json"
DEFAULT_STORE = ROOT / "artifacts/factor_results"


def _parse_utc_arg(value: str | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def build_store(storage: str, store_root: Path) -> FactorSnapshotStore:
    if storage == "filesystem":
        return FactorSnapshotStore(FileSystemBackend(store_root))
    if storage == "s3-env":
        return FactorSnapshotStore(S3ObjectBackend.from_env())
    raise ValueError(f"unsupported storage: {storage}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--store-root", type=Path, default=DEFAULT_STORE)
    parser.add_argument("--storage", choices=("filesystem", "s3-env"), default="filesystem")
    parser.add_argument("--allowlist", type=Path, default=DEFAULT_ALLOWLIST)
    parser.add_argument("--schedule", type=Path, default=DEFAULT_SCHEDULE)
    parser.add_argument("--factor-id", required=True)
    parser.add_argument("--version", default="1.0")
    parser.add_argument("--pool", default="us_selected_equities_v2")
    parser.add_argument("--as-of", required=True)
    parser.add_argument("--source", choices=("governed", "synthetic"), default="governed")
    parser.add_argument("--fixture", type=Path, default=None)
    parser.add_argument("--computed-at", default=None)
    parser.add_argument("--published-at", default=None)
    parser.add_argument("--correction-reason", default=None)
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
        print(json.dumps({"status": "blocked", "reasons": ["allowlist_entry_not_found"]}))
        return 2
    schedule = MarketSchedule.from_file(args.schedule)
    store = build_store(args.storage, args.store_root)
    computed_at = _parse_utc_arg(args.computed_at)
    published_at = _parse_utc_arg(args.published_at) if args.published_at else computed_at
    try:
        if args.source == "synthetic":
            if args.fixture is None:
                raise FactorComputationBlocked(["synthetic_fixture_required"])
            result = build_synthetic_factor_result(
                root=args.root.resolve(),
                factor_id=args.factor_id,
                factor_version=args.version,
                pool_id=args.pool,
                market=entry["market"],
                fixture_path=args.fixture,
            )
            if result["as_of"] != args.as_of:
                raise FactorComputationBlocked(
                    [
                        f"synthetic_fixture_as_of_mismatch:{result['as_of']}!={args.as_of}"
                    ]
                )
        else:
            result = build_governed_factor_result(
                root=args.root.resolve(),
                factor_id=args.factor_id,
                factor_version=args.version,
                pool_id=args.pool,
                market=entry["market"],
                as_of=args.as_of,
            )
        published = publish_snapshot(
            store,
            root=args.root.resolve(),
            entry=entry,
            result=result,
            schedule=schedule,
            computed_at_utc=iso_z(computed_at),
            published_at_utc=iso_z(published_at),
            correction_reason=args.correction_reason,
        )
    except (FactorComputationBlocked, PublicationBlocked, StoreError) as exc:
        reasons = getattr(exc, "reasons", None) or [str(exc)]
        failure_key = None
        try:
            failure_key = record_failure(
                store,
                entry=entry,
                reason=";".join(str(reason) for reason in reasons),
                details={
                    "source": args.source,
                    "as_of": args.as_of,
                    "allowlist_path": str(args.allowlist),
                    "evidence_status": entry["evidence_status"],
                },
                failed_at_utc=iso_z(computed_at),
            )
        except Exception as failure_exc:  # noqa: BLE001 - keep original block visible
            reasons = [*reasons, f"failure_receipt_error:{failure_exc}"]
        print(
            json.dumps(
                {
                    "status": "blocked",
                    "reasons": reasons,
                    "failure_receipt_key": failure_key,
                    "summary": {
                        "coverage": getattr(exc, "receipt", None) is not None,
                    },
                },
                sort_keys=True,
            )
        )
        return 2
    summary = {
        "status": published["status"],
        "pointer_status": published.get("pointer_status"),
        "snapshot_id": published["snapshot_id"],
        "revision": published["revision"],
        "as_of": published["as_of"],
        "coverage": published["coverage"],
        "pointer": published.get("pointer"),
        "evidence_status": entry["evidence_status"],
        "source": args.source,
        "research_only": True,
        "trade_ready": False,
    }
    print(json.dumps(summary, indent=1, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
