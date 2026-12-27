"""CLI wrapper around the stdlib FactorApiClient; read a bearer token from the environment or a private file."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.factor_api.client import FactorApiClient, FactorApiError  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8765")
    credentials = parser.add_mutually_exclusive_group()
    credentials.add_argument("--token-env", default="FACTOR_API_TOKEN")
    credentials.add_argument(
        "--token-file", type=Path, help="Private UTF-8 file containing one bearer token"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    latest = sub.add_parser("latest")
    latest.add_argument("--factor-id", required=True)
    latest.add_argument("--version", default="1.0")
    latest.add_argument("--pool", default="us_selected_equities_v2")
    latest.add_argument("--symbol", default=None)
    latest.add_argument("--allow-stale", action="store_true")
    snapshot = sub.add_parser("snapshot")
    snapshot.add_argument("--factor-id", required=True)
    snapshot.add_argument("--snapshot-id", required=True)
    history = sub.add_parser("history")
    history.add_argument("--factor-id", required=True)
    history.add_argument("--version", default="1.0")
    history.add_argument("--pool", default="us_selected_equities_v2")
    history.add_argument("--start", required=True)
    history.add_argument("--end", required=True)
    history.add_argument("--symbol", default=None)
    history.add_argument("--known-at", default=None)
    history.add_argument("--limit", type=int, default=None)
    history.add_argument("--offset", type=int, default=None)
    args = parser.parse_args()
    try:
        token = (
            args.token_file.read_text(encoding="utf-8-sig")
            if args.token_file
            else os.getenv(args.token_env, "")
        ).strip()
    except (OSError, UnicodeError):
        parser.error("cannot read private token file")
    if not token or not token.isascii() or not token.isprintable() or " " in token:
        parser.error("supply one bearer token via --token-file or the token environment variable")
    try:
        client = FactorApiClient(args.base_url, token)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        if args.command == "list":
            body = client.list_factors()
        elif args.command == "latest":
            body = client.latest(
                args.factor_id,
                version=args.version,
                pool=args.pool,
                symbol=args.symbol,
                allow_stale=args.allow_stale,
            )
        elif args.command == "snapshot":
            body = client.snapshot(args.factor_id, args.snapshot_id)
        else:
            body = client.history(
                args.factor_id,
                version=args.version,
                pool=args.pool,
                start=args.start,
                end=args.end,
                symbol=args.symbol,
                known_at=args.known_at,
                limit=args.limit,
                offset=args.offset,
            )
    except FactorApiError as exc:
        print(json.dumps({"status": exc.status, "error": exc.body}, sort_keys=True))
        return 1
    print(json.dumps(body, indent=1, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
