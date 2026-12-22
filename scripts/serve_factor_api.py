"""Serve the private read-only Factor Results API v1 on a loopback port.

Uses a minimal Python-standard-library HTTP/1.1 server that translates each
request directly into the ASGI application.  No web framework/server package is
imported, keeping the legacy Web retirement boundary intact.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.factor_api.app import create_app  # noqa: E402
from src.factor_api.policy import file_policy_provider, load_auth_policy  # noqa: E402
from src.factor_api.store import FactorSnapshotStore, FileSystemBackend, S3ObjectBackend  # noqa: E402

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
REASONS = {
    200: "OK",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    422: "Unprocessable Entity",
    429: "Too Many Requests",
    500: "Internal Server Error",
    503: "Service Unavailable",
}


async def _handle_connection(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    app: Any,
) -> None:
    try:
        raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15.0)
    except Exception:
        writer.close()
        await writer.wait_closed()
        return
    try:
        lines = raw_head.decode("latin-1").split("\r\n")
        method, target, _version = lines[0].split(" ", 2)
        headers: list[tuple[bytes, bytes]] = []
        for line in lines[1:]:
            if ":" not in line:
                continue
            name, value = line.split(":", 1)
            headers.append((name.strip().lower().encode("latin-1"), value.strip().encode("latin-1")))
        if "?" in target:
            path, query = target.split("?", 1)
        else:
            path, query = target, ""
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("latin-1"),
            "query_string": query.encode("latin-1"),
            "headers": headers,
            "client": writer.get_extra_info("peername") or ("127.0.0.1", 0),
            "server": writer.get_extra_info("sockname") or ("127.0.0.1", 0),
        }
        messages: list[dict[str, Any]] = []

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            messages.append(message)

        await app(scope, receive, send)
        start = next((m for m in messages if m.get("type") == "http.response.start"), None)
        if start is None:
            status = 500
            response_headers = [(b"content-type", b"application/json; charset=utf-8")]
            body = b'{"error":{"code":"internal_error","message":"empty response"}}'
        else:
            status = int(start.get("status", 500))
            response_headers = [
                (bytes(name), bytes(value)) for name, value in start.get("headers", [])
            ]
            body = b"".join(
                bytes(m.get("body", b""))
                for m in messages
                if m.get("type") == "http.response.body"
            )
        reason = REASONS.get(status, "Response")
        head = [f"HTTP/1.1 {status} {reason}", "Connection: close"]
        for name, value in response_headers:
            head.append(f"{name.decode('latin-1')}: {value.decode('latin-1')}")
        writer.write(("\r\n".join(head) + "\r\n\r\n").encode("latin-1") + body)
        await writer.drain()
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


async def _serve(app: Any, host: str, port: int) -> None:
    server = await asyncio.start_server(
        lambda reader, writer: _handle_connection(reader, writer, app),
        host=host,
        port=port,
    )
    addresses = ", ".join(str(sock.getsockname()) for sock in server.sockets or [])
    print(f"Factor Results API v1 listening on {addresses}", flush=True)
    async with server:
        await server.serve_forever()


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
        asyncio.run(_serve(app, args.host, args.port))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
