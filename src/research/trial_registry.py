"""Append-only research attempt registry (success, blocked, reused reruns)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

TRIAL_RECORD_SCHEMA = "research_trial_attempt_v1"
NAME_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,120}$")


class TrialRegistryError(ValueError):
    """A trial attempt record is incomplete or invalid."""


def trial_registry_path(root: Path, trial_family: str) -> Path:
    if not NAME_PATTERN.fullmatch(str(trial_family)) or ".." in str(trial_family):
        raise TrialRegistryError(f"invalid trial family: {trial_family}")
    return Path(root).resolve() / "artifacts" / "research_studies" / "trial_registry" / f"{trial_family}.jsonl"


def record_trial_attempt(root: Path, record: Mapping[str, Any]) -> dict[str, Any]:
    required = ("trial_family", "study_id", "status", "spec_sha256")
    missing = [field for field in required if not str(record.get(field) or "").strip()]
    if missing:
        raise TrialRegistryError(f"trial attempt missing fields: {missing}")
    status = str(record["status"])
    if status not in {"ready", "blocked", "screened_out", "reused"}:
        raise TrialRegistryError(f"unsupported trial status: {status}")
    timestamp = str(record.get("created_at_utc") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    payload = {
        "schema_version": TRIAL_RECORD_SCHEMA,
        "attempt_id": str(record.get("attempt_id") or f"{record['study_id']}-{uuid.uuid4().hex}"),
        "trial_family": str(record["trial_family"]),
        "study_id": str(record["study_id"]),
        "status": status,
        "spec_sha256": str(record["spec_sha256"]),
        "protocol_sha256": record.get("protocol_sha256"),
        "receipt_path": record.get("receipt_path"),
        "receipt_sha256": record.get("receipt_sha256"),
        "receipt_reused": bool(record.get("receipt_reused", False)),
        "retrospective": record.get("retrospective"),
        "blocked_reasons": list(record.get("blocked_reasons") or []),
        "created_at_utc": timestamp,
        "research_only": True,
        "trade_ready": False,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    payload["attempt_sha256"] = hashlib.sha256(canonical).hexdigest()
    path = trial_registry_path(Path(root), str(record["trial_family"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, line)
        os.fsync(fd)
    finally:
        os.close(fd)
    return payload


def list_trial_attempts(root: Path, trial_family: str) -> list[dict[str, Any]]:
    path = trial_registry_path(Path(root), trial_family)
    if not path.is_file():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        payload = json.loads(line)
        if isinstance(payload, dict):
            records.append(payload)
    return records


def summarize_trial_attempts(records: list[Mapping[str, Any]]) -> dict[str, Any]:
    statuses: dict[str, int] = {}
    unique_studies: set[str] = set()
    reused = 0
    for row in records:
        status = str(row.get("status") or "unknown")
        statuses[status] = statuses.get(status, 0) + 1
        unique_studies.add(f"{row.get('study_id')}:{row.get('spec_sha256')}")
        reused += int(bool(row.get("receipt_reused")))
    return {
        "attempt_count": len(records),
        "unique_spec_count": len(unique_studies),
        "status_counts": dict(sorted(statuses.items())),
        "reused_receipt_attempts": reused,
    }
