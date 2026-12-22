"""Immutable snapshot store with atomic publication pointers (stdlib only)."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence

from src.factor_api.contracts import (
    FactorContractError,
    canonical_json_bytes,
    loads_strict,
    sha256_bytes,
    validate_manifest_identity,
    validate_receipt,
    validate_snapshot_payload,
)

COMPONENT_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")


class StoreError(Exception):
    """Base error for snapshot store failures."""


class StoreNotFoundError(StoreError):
    """The requested object/key does not exist."""


class StoreIntegrityError(StoreError):
    """Stored bytes no longer match the verified digest or contract."""


class StoreConflictError(StoreError):
    """Immutable identity already exists with different content."""


class StoreLockTimeoutError(StoreError):
    """A concurrent publisher held the publication lock too long."""


class ObjectBackend(Protocol):
    def read_bytes(self, key: str) -> bytes: ...
    def write_if_absent(self, key: str, data: bytes) -> bool: ...
    def replace(self, key: str, data: bytes) -> None: ...
    def delete(self, key: str) -> None: ...
    def exists(self, key: str) -> bool: ...
    def list_keys(self, prefix: str) -> list[str]: ...


class FileSystemBackend:
    """Local private filesystem backend with path containment and atomic replace."""

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        if not key or key.startswith("/") or "\\" in key or any(part in {"", ".", ".."} for part in key.split("/")):
            raise StoreIntegrityError("invalid storage key")
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root):
            raise StoreIntegrityError("storage key escapes store root")
        return path

    def read_bytes(self, key: str) -> bytes:
        path = self._path(key)
        try:
            return path.read_bytes()
        except FileNotFoundError as exc:
            raise StoreNotFoundError(key) from exc

    def write_if_absent(self, key: str, data: bytes) -> bool:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.parent / f".tmp-{uuid.uuid4().hex}"
        try:
            with temporary.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(temporary, path)
                return True
            except FileExistsError:
                return False
            except OSError:
                # Filesystems without hard-link support: exclusive create.
                try:
                    with path.open("xb") as handle:
                        handle.write(data)
                        handle.flush()
                        os.fsync(handle.fileno())
                    return True
                except FileExistsError:
                    return False
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    def replace(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.parent / f".replace-{uuid.uuid4().hex}"
        try:
            with temporary.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    def delete(self, key: str) -> None:
        try:
            self._path(key).unlink()
        except FileNotFoundError:
            pass

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def list_keys(self, prefix: str) -> list[str]:
        normalized = prefix.strip("/")
        if not normalized:
            base = self.root
        else:
            base = self._path(normalized)
        if not base.exists():
            return []
        keys: list[str] = []
        if base.is_file():
            return [base.relative_to(self.root).as_posix()]
        for path in sorted(base.rglob("*")):
            if path.is_file():
                keys.append(path.relative_to(self.root).as_posix())
        return keys


class S3ObjectBackend:
    """Optional private S3-compatible object-store backend (lazy boto3)."""

    def __init__(self, bucket: str, prefix: str = "", client: Any | None = None):
        if not str(bucket).strip():
            raise StoreError("S3 bucket is required")
        if client is None:
            try:
                import boto3  # type: ignore[import-not-found]
            except ImportError as exc:
                raise StoreError("S3 backend requires the optional boto3 dependency") from exc
            client = boto3.client("s3")
        self._client = client
        self._bucket = str(bucket)
        self._prefix = str(prefix).strip("/")

    def _key(self, key: str) -> str:
        return f"{self._prefix}/{key}" if self._prefix else key

    @classmethod
    def from_env(cls) -> "S3ObjectBackend":
        bucket = os.getenv("FACTOR_API_S3_BUCKET", "").strip()
        prefix = os.getenv("FACTOR_API_S3_PREFIX", "").strip()
        return cls(bucket=bucket, prefix=prefix)

    def read_bytes(self, key: str) -> bytes:
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=self._key(key))
            return response["Body"].read()
        except Exception as exc:  # pragma: no cover - provider-specific error classes
            code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
            if code in {"NoSuchKey", "404", "NotFound"}:
                raise StoreNotFoundError(key) from exc
            raise StoreError("object store read failed") from None

    def write_if_absent(self, key: str, data: bytes) -> bool:
        try:
            self._client.put_object(
                Bucket=self._bucket, Key=self._key(key), Body=data, IfNoneMatch="*"
            )
            return True
        except Exception as exc:  # pragma: no cover - provider-specific errors
            code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
            if code in {"PreconditionFailed", "412", "ConditionalRequestConflict"}:
                return False
            raise StoreError("object store conditional write failed") from None

    def replace(self, key: str, data: bytes) -> None:
        self._client.put_object(Bucket=self._bucket, Key=self._key(key), Body=data)

    def delete(self, key: str) -> None:
        self._client.delete_object(Bucket=self._bucket, Key=self._key(key))

    def exists(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self._bucket, Key=self._key(key))
            return True
        except Exception as exc:  # pragma: no cover
            code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
            if code in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise StoreError("object store head failed") from None

    def list_keys(self, prefix: str) -> list[str]:
        full_prefix = self._key(prefix.strip("/"))
        if prefix.strip("/") and not full_prefix.endswith("/"):
            full_prefix += "/"
        keys: list[str] = []
        continuation: str | None = None
        while True:  # pragma: no cover - paginated provider calls
            kwargs: dict[str, Any] = {"Bucket": self._bucket, "Prefix": full_prefix}
            if continuation:
                kwargs["ContinuationToken"] = continuation
            response = self._client.list_objects_v2(**kwargs)
            for row in response.get("Contents", []) or []:
                key = str(row["Key"])
                stripped = key[len(self._prefix) + 1 :] if self._prefix else key
                keys.append(stripped)
            if not response.get("IsTruncated"):
                break
            continuation = response.get("NextContinuationToken")
        return sorted(keys)


class FactorSnapshotStore:
    """Content-addressed payloads, receipts, latest pointers and audit trail."""

    def __init__(self, backend: ObjectBackend, *, prefix: str = "factor_results/v1"):
        self.backend = backend
        self.prefix = prefix.strip("/")

    @staticmethod
    def _component(value: str, name: str) -> str:
        text = str(value)
        if not COMPONENT_PATTERN.fullmatch(text) or ".." in text:
            raise StoreError(f"invalid {name} path component")
        return text

    def _key(self, *parts: str) -> str:
        if not parts:
            raise StoreError("empty storage key")
        return "/".join([self.prefix, *[self._component(part, "key") for part in parts]])

    def _read_bytes_verified(self, key: str, expected_sha: str) -> bytes:
        try:
            data = self.backend.read_bytes(key)
        except StoreNotFoundError:
            raise
        if sha256_bytes(data) != expected_sha:
            raise StoreIntegrityError("stored object digest mismatch")
        return data

    def _write_immutable(self, key: str, data: bytes) -> None:
        if self.backend.exists(key):
            existing = self.backend.read_bytes(key)
            if existing != data:
                raise StoreConflictError("immutable object already exists with different bytes")
            return
        wrote = self.backend.write_if_absent(key, data)
        readback = self.backend.read_bytes(key)
        if readback != data:
            raise StoreIntegrityError("immutable object readback mismatch")
        if not wrote and readback != data:
            raise StoreConflictError("immutable object conflict")

    def _read_json(self, key: str) -> Any:
        try:
            data = self.backend.read_bytes(key)
        except StoreNotFoundError:
            raise
        return loads_strict(data.decode("utf-8"))

    def put_payload(self, payload: Mapping[str, Any]) -> tuple[str, str]:
        validated = validate_snapshot_payload(dict(payload))
        data = canonical_json_bytes(validated)
        digest = sha256_bytes(data)
        key = self._key("objects", "sha256", f"{digest}.json")
        self._write_immutable(key, data)
        return digest, key

    def put_manifest(self, manifest: Mapping[str, Any]) -> tuple[str, str]:
        data = canonical_json_bytes(dict(manifest))
        digest = sha256_bytes(data)
        key = self._key("manifests", "sha256", f"{digest}.json")
        self._write_immutable(key, data)
        return digest, key

    def _snapshot_prefix(self, factor_id: str, factor_version: str, pool_id: str) -> str:
        return "/".join(
            [
                self.prefix,
                "snapshots",
                self._component(factor_id, "factor_id"),
                self._component(factor_version, "factor_version"),
                self._component(pool_id, "pool_id"),
            ]
        ) + "/"

    def list_receipts(self, factor_id: str, factor_version: str, pool_id: str) -> list[dict[str, Any]]:
        prefix = self._snapshot_prefix(factor_id, factor_version, pool_id)
        keys = [key for key in self.backend.list_keys(prefix) if key.endswith(".json")]
        receipts: list[dict[str, Any]] = []
        for key in keys:
            raw = self.backend.read_bytes(key)
            try:
                receipt = validate_receipt(loads_strict(raw.decode("utf-8")))
            except (FactorContractError, ValueError) as exc:
                raise StoreIntegrityError(f"invalid stored receipt: {exc}") from None
            if (
                receipt["factor_id"] != factor_id
                or receipt["factor_version"] != factor_version
                or receipt["pool"] != pool_id
            ):
                raise StoreIntegrityError("receipt identity does not match storage path")
            receipts.append(receipt)
        receipts.sort(key=lambda row: (row["as_of"], row["revision"], row["published_at"]))
        return receipts

    def find_receipt_by_payload(
        self, factor_id: str, factor_version: str, pool_id: str, payload_sha256: str
    ) -> dict[str, Any] | None:
        for receipt in self.list_receipts(factor_id, factor_version, pool_id):
            if receipt["payload_sha256"] == payload_sha256:
                return receipt
        return None

    def record_snapshot(self, receipt: Mapping[str, Any]) -> dict[str, Any]:
        validated = validate_receipt(dict(receipt))
        data = canonical_json_bytes(validated)
        key = self._key(
            "snapshots",
            validated["factor_id"],
            validated["factor_version"],
            validated["pool"],
            f"{validated['snapshot_id']}.json",
        )
        if self.backend.exists(key):
            existing = self.backend.read_bytes(key)
            if existing != data:
                raise StoreConflictError("snapshot_id already exists with different receipt")
        else:
            self._write_immutable(key, data)
        index_key = self._key("snapshot_index", f"{validated['snapshot_id']}.json")
        if self.backend.exists(index_key):
            existing_index = self.backend.read_bytes(index_key)
            if existing_index != data:
                raise StoreConflictError("snapshot_index conflict")
        else:
            self._write_immutable(index_key, data)
        return validated

    def get_receipt(
        self, factor_id: str, factor_version: str, pool_id: str, snapshot_id: str
    ) -> dict[str, Any]:
        key = self._key(
            "snapshots",
            factor_id,
            factor_version,
            pool_id,
            f"{self._component(snapshot_id, 'snapshot_id')}.json",
        )
        receipt = validate_receipt(self._read_json(key))
        if (
            receipt["factor_id"] != factor_id
            or receipt["factor_version"] != factor_version
            or receipt["pool"] != pool_id
            or receipt["snapshot_id"] != snapshot_id
        ):
            raise StoreIntegrityError("receipt path identity mismatch")
        return receipt

    def get_receipt_by_id(self, factor_id: str, snapshot_id: str) -> dict[str, Any]:
        key = self._key("snapshot_index", f"{self._component(snapshot_id, 'snapshot_id')}.json")
        try:
            receipt = validate_receipt(self._read_json(key))
        except StoreNotFoundError:
            raise StoreNotFoundError(snapshot_id) from None
        if receipt["snapshot_id"] != snapshot_id:
            raise StoreIntegrityError("snapshot index identity mismatch")
        if receipt["factor_id"] != factor_id:
            raise StoreNotFoundError(snapshot_id)
        return receipt

    def read_verified_snapshot(self, receipt: Mapping[str, Any], *, entry: Mapping[str, Any] | None = None) -> dict[str, Any]:
        validated = validate_receipt(dict(receipt))
        payload_key = self._key("objects", "sha256", f"{validated['payload_sha256']}.json")
        payload_bytes = self._read_bytes_verified(payload_key, validated["payload_sha256"])
        manifest_key = self._key("manifests", "sha256", f"{validated['manifest_sha256']}.json")
        manifest_bytes = self._read_bytes_verified(manifest_key, validated["manifest_sha256"])
        try:
            payload = validate_snapshot_payload(loads_strict(payload_bytes.decode("utf-8")))
            manifest = loads_strict(manifest_bytes.decode("utf-8"))
        except (FactorContractError, ValueError) as exc:
            raise StoreIntegrityError(f"stored snapshot contract invalid: {exc}") from None
        if (
            payload["factor_id"] != validated["factor_id"]
            or payload["factor_version"] != validated["factor_version"]
            or payload["pool"] != validated["pool"]
            or payload["market"] != validated["market"]
            or payload["as_of"] != validated["as_of"]
        ):
            raise StoreIntegrityError("payload identity differs from receipt")
        if not isinstance(manifest, dict) or manifest.get("snapshot_id") != validated["snapshot_id"]:
            raise StoreIntegrityError("manifest snapshot identity mismatch")
        if manifest.get("payload_sha256") != validated["payload_sha256"]:
            raise StoreIntegrityError("manifest payload digest mismatch")
        if entry is not None:
            try:
                validate_manifest_identity(
                    manifest, entry=entry, payload_sha256=validated["payload_sha256"]
                )
            except FactorContractError as exc:
                raise StoreIntegrityError(str(exc)) from None
            if (
                payload["evidence_status"] != entry["evidence_status"]
                or payload["evidence_id"] != entry["evidence_id"]
                or payload["unit"] != entry["unit"]
            ):
                raise StoreIntegrityError("payload evidence identity differs from allowlist")
        return {
            "receipt": validated,
            "payload": payload,
            "manifest": manifest,
            "payload_bytes": payload_bytes,
            "manifest_bytes": manifest_bytes,
        }

    def pointer_key(self, factor_id: str, factor_version: str, pool_id: str) -> str:
        return self._key("latest", factor_id, factor_version, pool_id)

    def read_pointer(
        self, factor_id: str, factor_version: str, pool_id: str
    ) -> dict[str, Any] | None:
        key = self.pointer_key(factor_id, factor_version, pool_id)
        try:
            pointer = self._read_json(key)
        except StoreNotFoundError:
            return None
        if not isinstance(pointer, dict):
            raise StoreIntegrityError("latest pointer is malformed")
        required = {
            "factor_id", "factor_version", "pool", "snapshot_id", "revision", "as_of", "generation"
        }
        if not required.issubset(pointer):
            raise StoreIntegrityError("latest pointer is incomplete")
        if (
            pointer["factor_id"] != factor_id
            or pointer["factor_version"] != factor_version
            or pointer["pool"] != pool_id
        ):
            raise StoreIntegrityError("latest pointer identity mismatch")
        return pointer

    def _lock_key(self, factor_id: str, factor_version: str, pool_id: str) -> str:
        return self._key("locks", "latest", factor_id, factor_version, pool_id)

    def _acquire_lock(self, lock_key: str, *, timeout: float = 5.0) -> str:
        token = uuid.uuid4().hex
        started = time.monotonic()
        payload = canonical_json_bytes({"token": token, "created_epoch": time.time()})
        while True:
            if self.backend.write_if_absent(lock_key, payload):
                return token
            if time.monotonic() - started > timeout:
                raise StoreLockTimeoutError("publication lock timeout")
            time.sleep(0.005)

    def _release_lock(self, lock_key: str, token: str) -> None:
        try:
            raw = loads_strict(self.backend.read_bytes(lock_key).decode("utf-8"))
        except (StoreNotFoundError, ValueError):
            raw = None
        if isinstance(raw, dict) and raw.get("token") == token:
            self.backend.delete(lock_key)

    def _write_pointer(self, key: str, pointer: Mapping[str, Any]) -> None:
        data = canonical_json_bytes(dict(pointer))
        self.backend.replace(key, data)
        readback = self._read_json(key)
        if readback != dict(pointer):
            raise StoreIntegrityError("latest pointer readback mismatch")

    def advance_latest(self, receipt: Mapping[str, Any], *, now_utc: str | None = None) -> dict[str, Any]:
        validated = validate_receipt(dict(receipt))
        factor_id, version, pool = (
            validated["factor_id"],
            validated["factor_version"],
            validated["pool"],
        )
        key = self.pointer_key(factor_id, version, pool)
        lock_key = self._lock_key(factor_id, version, pool)
        token = self._acquire_lock(lock_key)
        try:
            current = self.read_pointer(factor_id, version, pool)
            candidate_key = (validated["as_of"], int(validated["revision"]))
            if current is None:
                pointer = {
                    "schema_version": "factor_latest_pointer_v1",
                    "factor_id": factor_id,
                    "factor_version": version,
                    "pool": pool,
                    "snapshot_id": validated["snapshot_id"],
                    "revision": validated["revision"],
                    "as_of": validated["as_of"],
                    "payload_sha256": validated["payload_sha256"],
                    "manifest_sha256": validated["manifest_sha256"],
                    "generation": 1,
                    "updated_at": now_utc or validated["published_at"],
                }
                self._write_pointer(key, pointer)
                return {"status": "advanced", "pointer": pointer}
            current_key = (current["as_of"], int(current["revision"]))
            if candidate_key < current_key:
                return {"status": "kept_newer", "pointer": current}
            if candidate_key == current_key:
                if current["snapshot_id"] == validated["snapshot_id"]:
                    return {"status": "already_current", "pointer": current}
                raise StoreConflictError("same as_of/revision pointer conflict")
            pointer = {
                "schema_version": "factor_latest_pointer_v1",
                "factor_id": factor_id,
                "factor_version": version,
                "pool": pool,
                "snapshot_id": validated["snapshot_id"],
                "revision": validated["revision"],
                "as_of": validated["as_of"],
                "payload_sha256": validated["payload_sha256"],
                "manifest_sha256": validated["manifest_sha256"],
                "generation": int(current.get("generation", 1)) + 1,
                "updated_at": now_utc or validated["published_at"],
            }
            self._write_pointer(key, pointer)
            return {"status": "advanced", "pointer": pointer}
        finally:
            self._release_lock(lock_key, token)

    def record_failure(self, failure: Mapping[str, Any]) -> str:
        payload = dict(failure)
        if payload.get("research_only") is not True or payload.get("trade_ready") is not False:
            raise StoreIntegrityError("failure receipt violates research boundary")
        failure_id = str(payload.get("failure_id") or uuid.uuid4().hex)
        key = self._key("failures", self._component(str(payload["factor_id"]), "factor_id"), f"{self._component(failure_id, 'failure_id')}.json")
        self._write_immutable(key, canonical_json_bytes(payload))
        return key

    def rollback_latest(
        self,
        *,
        factor_id: str,
        factor_version: str,
        pool_id: str,
        snapshot_id: str,
        operator: str,
        reason: str,
        recorded_at_utc: str,
        entry: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not str(operator).strip() or not str(reason).strip():
            raise StoreError("rollback requires operator and reason")
        target_receipt = self.get_receipt(factor_id, factor_version, pool_id, snapshot_id)
        verified = self.read_verified_snapshot(target_receipt, entry=entry)
        key = self.pointer_key(factor_id, factor_version, pool_id)
        lock_key = self._lock_key(factor_id, factor_version, pool_id)
        token = self._acquire_lock(lock_key)
        try:
            current = self.read_pointer(factor_id, factor_version, pool_id)
            if current is not None and current["snapshot_id"] == snapshot_id:
                return {"status": "already_current", "pointer": current}
            pointer = {
                "schema_version": "factor_latest_pointer_v1",
                "factor_id": factor_id,
                "factor_version": factor_version,
                "pool": pool_id,
                "snapshot_id": snapshot_id,
                "revision": target_receipt["revision"],
                "as_of": target_receipt["as_of"],
                "payload_sha256": target_receipt["payload_sha256"],
                "manifest_sha256": target_receipt["manifest_sha256"],
                "generation": (int(current.get("generation", 1)) + 1) if current else 1,
                "updated_at": recorded_at_utc,
                "rollback": {
                    "operator": operator,
                    "reason": reason,
                    "recorded_at_utc": recorded_at_utc,
                    "from_snapshot_id": None if current is None else current["snapshot_id"],
                },
            }
            self._write_pointer(key, pointer)
            audit = {
                "schema_version": "factor_rollback_audit_v1",
                "factor_id": factor_id,
                "factor_version": factor_version,
                "pool": pool_id,
                "target_snapshot_id": snapshot_id,
                "target_payload_sha256": verified["receipt"]["payload_sha256"],
                "target_manifest_sha256": verified["receipt"]["manifest_sha256"],
                "from_snapshot_id": None if current is None else current["snapshot_id"],
                "operator": operator,
                "reason": reason,
                "recorded_at_utc": recorded_at_utc,
                "research_only": True,
                "trade_ready": False,
            }
            audit_key = self._key(
                "audit",
                "rollbacks",
                factor_id,
                f"{recorded_at_utc.replace(':', '').replace('-', '')}-{snapshot_id}.json",
            )
            self._write_immutable(audit_key, canonical_json_bytes(audit))
            return {"status": "rolled_back", "pointer": pointer, "audit_key": audit_key}
        finally:
            self._release_lock(lock_key, token)

    def history_receipts(
        self,
        *,
        factor_id: str,
        factor_version: str,
        pool_id: str,
        start: str,
        end: str,
        known_at: str,
    ) -> list[dict[str, Any]]:
        receipts = self.list_receipts(factor_id, factor_version, pool_id)
        selected: list[dict[str, Any]] = []
        for receipt in receipts:
            if not (start <= receipt["as_of"] <= end):
                continue
            if str(receipt["published_at"]) > str(known_at) or str(receipt["known_at"]) > str(known_at):
                continue
            selected.append(receipt)
        selected.sort(key=lambda row: (row["as_of"], row["revision"], row["published_at"]))
        return selected
