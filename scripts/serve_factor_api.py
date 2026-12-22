"""Serve the private read-only Factor Results API v1 on a loopback port."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.factor_api.app import create_app  # noqa: E402
from src.factor_api.policy import file_policy_provider, load_auth_policy  # noqa: E402
from src.factor_api.store import FactorSnapshotStore, FileSystemBackend, S3ObjectBackend  # noqa: E402

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--store-root", type=Path, default=ROOT / "artifacts/factor_results")
    parser.add_argument("--storage", choices=("filesystem", "s3-env"), default="filesystem")
    parser.add_argument("--allowlist", type=Path, default=ROOT / "configs/factor_api/publication_allowlist.json")
    parser.add_argument("--schedule", type=Path, default=ROOT / "configs/factor_api/market_schedule.json")
    parser.add_argument("--auth-policy", type=Path, required=True)
    parser.add_argument("--openapi", type=Path, default=ROOT / "docs/api/factor_results_api_v1.openapi.json")
    parser.add_argument("--allow-non-loopback", action="store_true")
    args = parser.parse_args()
    if args.host not in LOOPBACK and not args.allow_non_loopback:
        raise SystemExit("refusing non-loopback bind without --allow-non-loopback")
    load_auth_policy(args.auth_policy)  # fail fast at startup; policy reloads per request
    store = FactorSnapshotStore(
        FileSystemBackend(args.store_root)
        if args.storage == "filesystem"
        else S3ObjectBackend.from_env()
    )
    app = create_app(
        allowlist=args.allowlist,
        schedule=args.schedule,
        store=store,
        policy_provider=file_policy_provider(args.auth_policy),
        openapi_path=args.openapi,
    )
    try:
        import uvicorn
    except ImportError:
        raise SystemExit("uvicorn is required to serve the ASGI app (pip install uvicorn)")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
