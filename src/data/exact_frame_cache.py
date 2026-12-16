"""Integrity-checked DataFrame snapshots with exact and append-only delta cache reuse."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from io import StringIO
from pathlib import Path
from typing import Any

import pandas as pd

_FRAME_NAME = re.compile(r"^[a-z0-9_]+$")


@dataclass(frozen=True)
class ExactFrameSnapshot:
    """A source snapshot whose identity and payload hashes have been verified."""

    retrieved_at: str
    frames: Mapping[str, pd.DataFrame]


@dataclass(frozen=True)
class PriorFrameSnapshot:
    """A SHA256-verified snapshot from a strictly earlier cutoff date."""

    cutoff: str
    retrieved_at: str
    frames: Mapping[str, pd.DataFrame]
    identity: Mapping[str, Any]
    content_hashes: Mapping[str, str]


@dataclass(frozen=True)
class AppendOnlyFrameMergeResult:
    """Result of appending strictly post-prior rows onto a verified prior frame."""

    frame: pd.DataFrame
    prior_row_count: int
    appended_row_count: int
    rejected_backdated_count: int
    rejected_future_count: int
    deduplicated_count: int


@dataclass(frozen=True)
class AppendOnlyEventMergeResult:
    """Result of appending strictly post-prior events onto verified prior events."""

    events: tuple[Any, ...]
    prior_count: int
    appended_count: int
    rejected_backdated_count: int
    rejected_future_count: int
    deduplicated_count: int


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validated_names(names: Sequence[str]) -> list[str]:
    normalized = [str(name).strip() for name in names]
    if not normalized or len(normalized) != len(set(normalized)):
        raise ValueError("frame names must be non-empty and unique")
    if any(not _FRAME_NAME.fullmatch(name) for name in normalized):
        raise ValueError("frame names may contain only lowercase letters, digits and _")
    return normalized


def _parse_iso_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        parsed = pd.to_datetime(text, errors="coerce")
        if pd.isna(parsed):
            return None
        return parsed.date()


def _require_iso_date(value: str | date, *, label: str) -> date:
    parsed = _parse_iso_date(value)
    if parsed is None:
        raise ValueError(f"{label} must be an ISO date: {value!r}")
    return parsed


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.tmp-",
        dir=str(path.parent),
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


def _load_verified_snapshot_dir(
    cache_root: Path,
    *,
    names: Sequence[str],
) -> tuple[dict[str, Any], str, dict[str, pd.DataFrame], dict[str, str]] | None:
    metadata_path = cache_root / "metadata.json"
    if not metadata_path.is_file():
        return None
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return None
    if not isinstance(metadata, dict) or metadata.get("schema_version") != "1.0":
        return None
    cached_identity = metadata.get("identity")
    if not isinstance(cached_identity, dict):
        return None
    retrieved_at = str(metadata.get("retrieved_at", "")).strip()
    files = metadata.get("files")
    if not retrieved_at or not isinstance(files, dict) or set(files) != set(names):
        return None

    frames: dict[str, pd.DataFrame] = {}
    hashes: dict[str, str] = {}
    try:
        for name in names:
            entry = files[name]
            if not isinstance(entry, dict):
                return None
            relative_path = str(entry.get("path", ""))
            expected_hash = str(entry.get("sha256", ""))
            if relative_path != f"{name}.json" or len(expected_hash) != 64:
                return None
            path = cache_root / relative_path
            if not path.is_file() or _sha256(path) != expected_hash:
                return None
            frames[name] = pd.read_json(
                StringIO(path.read_text(encoding="utf-8")),
                orient="table",
            )
            hashes[name] = expected_hash
    except (OSError, TypeError, ValueError, UnicodeDecodeError):
        return None
    return dict(cached_identity), retrieved_at, frames, hashes


def load_exact_frame_snapshot(
    root: str | Path,
    *,
    identity: Mapping[str, Any],
    frame_names: Sequence[str],
) -> ExactFrameSnapshot | None:
    """Load a snapshot only when identity, file set and content hashes all match."""

    names = _validated_names(frame_names)
    loaded = _load_verified_snapshot_dir(Path(root), names=names)
    if loaded is None:
        return None
    cached_identity, retrieved_at, frames, _hashes = loaded
    if cached_identity != dict(identity):
        return None
    return ExactFrameSnapshot(retrieved_at=retrieved_at, frames=frames)


def load_prior_frame_snapshot(
    root: str | Path,
    *,
    identity: Mapping[str, Any],
    frame_names: Sequence[str],
    cutoff_key: str = "cutoff",
) -> PriorFrameSnapshot | None:
    """Find and SHA256-verify the latest snapshot with `cached_cutoff < requested_cutoff`.

    Every identity field other than ``cutoff_key`` must match strictly. Corrupt,
    tampered, or non-matching entries are ignored fail-closed so they can never
    poison downstream output.
    """

    names = _validated_names(frame_names)
    requested_cutoff = _parse_iso_date(identity.get(cutoff_key))
    if requested_cutoff is None:
        return None
    expected_base = {
        key: value for key, value in identity.items() if key != cutoff_key
    }

    cache_root = Path(root)
    candidate_dirs: list[Path] = [cache_root]
    cutoffs_dir = cache_root / "cutoffs"
    if cutoffs_dir.is_dir():
        candidate_dirs.extend(
            sorted(
                (path for path in cutoffs_dir.iterdir() if path.is_dir()),
                reverse=True,
            )
        )

    best_cutoff: date | None = None
    best_snapshot: PriorFrameSnapshot | None = None
    for candidate_dir in candidate_dirs:
        loaded = _load_verified_snapshot_dir(candidate_dir, names=names)
        if loaded is None:
            continue
        cached_identity, retrieved_at, frames, hashes = loaded
        cached_cutoff = _parse_iso_date(cached_identity.get(cutoff_key))
        if cached_cutoff is None or cached_cutoff >= requested_cutoff:
            continue
        cached_base = {
            key: value for key, value in cached_identity.items() if key != cutoff_key
        }
        if cached_base != expected_base:
            continue
        if best_cutoff is None or cached_cutoff > best_cutoff:
            best_cutoff = cached_cutoff
            best_snapshot = PriorFrameSnapshot(
                cutoff=cached_cutoff.isoformat(),
                retrieved_at=retrieved_at,
                frames=frames,
                identity=cached_identity,
                content_hashes=hashes,
            )
    return best_snapshot


def write_exact_frame_snapshot(
    root: str | Path,
    *,
    identity: Mapping[str, Any],
    retrieved_at: str,
    frames: Mapping[str, pd.DataFrame],
) -> dict[str, Any]:
    """Write payloads first and metadata last so partial writes cannot be reused."""

    names = _validated_names(list(frames))
    if not str(retrieved_at).strip():
        raise ValueError("retrieved_at is required")
    cache_root = Path(root)
    cache_root.mkdir(parents=True, exist_ok=True)
    files: dict[str, dict[str, str]] = {}
    for name in names:
        frame = frames[name]
        if not isinstance(frame, pd.DataFrame):
            raise TypeError(f"cached value is not a DataFrame: {name}")
        path = cache_root / f"{name}.json"
        _atomic_write_text(
            path,
            frame.to_json(orient="table", date_format="iso", force_ascii=False),
        )
        files[name] = {"path": path.name, "sha256": _sha256(path)}

    metadata = {
        "schema_version": "1.0",
        "identity": dict(identity),
        "retrieved_at": str(retrieved_at),
        "files": files,
        "research_only": True,
        "trade_ready": False,
    }
    _atomic_write_text(
        cache_root / "metadata.json",
        json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )
    return metadata


@dataclass(frozen=True)
class ExactFrameCache:
    """File-based SHA256-verified frame cache supporting exact and prior-cutoff lookup."""

    root: Path

    def load_exact(
        self,
        *,
        identity: Mapping[str, Any],
        frame_names: Sequence[str],
    ) -> ExactFrameSnapshot | None:
        return load_exact_frame_snapshot(
            self.root,
            identity=identity,
            frame_names=frame_names,
        )

    def find_latest_prior(
        self,
        *,
        identity: Mapping[str, Any],
        frame_names: Sequence[str],
        cutoff_key: str = "cutoff",
    ) -> PriorFrameSnapshot | None:
        return load_prior_frame_snapshot(
            self.root,
            identity=identity,
            frame_names=frame_names,
            cutoff_key=cutoff_key,
        )

    def load_prior_entry(
        self,
        *,
        identity: Mapping[str, Any],
        frame_names: Sequence[str],
        cutoff_key: str = "cutoff",
    ) -> PriorFrameSnapshot | None:
        """Alias for ``find_latest_prior``."""

        return self.find_latest_prior(
            identity=identity,
            frame_names=frame_names,
            cutoff_key=cutoff_key,
        )

    def write_exact(
        self,
        *,
        identity: Mapping[str, Any],
        retrieved_at: str,
        frames: Mapping[str, pd.DataFrame],
    ) -> dict[str, Any]:
        return write_exact_frame_snapshot(
            self.root,
            identity=identity,
            retrieved_at=retrieved_at,
            frames=frames,
        )


def _normalize_cell(value: Any) -> Any:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        return value.strip()
    return value


def _parse_row_date(
    row: Mapping[str, Any],
    date_columns: Sequence[str],
) -> date | None:
    for column in date_columns:
        raw = row.get(column)
        if raw is None:
            continue
        try:
            if pd.isna(raw):
                continue
        except (TypeError, ValueError):
            pass
        text = str(raw).strip()
        if not text or text == "--":
            continue
        parsed = pd.to_datetime(raw, errors="coerce")
        if not pd.isna(parsed):
            return parsed.date()
    return None


def _row_key(
    row: Mapping[str, Any],
    key_columns: Sequence[str] | None,
    *,
    normalize_date_columns: Sequence[str] = (),
) -> str:
    date_col_set = set(normalize_date_columns)
    if key_columns:
        payload: dict[str, Any] = {}
        for column in key_columns:
            val = _normalize_cell(row.get(column))
            if column in date_col_set and val is not None:
                parsed = pd.to_datetime(val, errors="coerce")
                if not pd.isna(parsed):
                    val = parsed.date().isoformat()
            payload[column] = val
    else:
        payload = {
            str(column): _normalize_cell(value)
            for column, value in sorted(row.items(), key=lambda item: str(item[0]))
        }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)


def filter_frame_by_cutoff(
    frame: pd.DataFrame,
    *,
    requested_cutoff: str | date,
    date_columns: Sequence[str],
) -> tuple[pd.DataFrame, int]:
    """Exclude rows whose knowable date exceeds ``requested_cutoff``."""

    cutoff = _require_iso_date(requested_cutoff, label="requested_cutoff")
    if frame is None or frame.empty or not date_columns:
        return (frame.copy() if frame is not None else pd.DataFrame()), 0
    keep_mask: list[bool] = []
    rejected = 0
    for row in frame.to_dict(orient="records"):
        row_date = _parse_row_date(row, date_columns)
        if row_date is not None and row_date > cutoff:
            keep_mask.append(False)
            rejected += 1
        else:
            keep_mask.append(True)
    if rejected == 0:
        return frame.copy(), 0
    return frame.loc[keep_mask].reset_index(drop=True), rejected


def merge_append_only_frames(
    prior_frame: pd.DataFrame,
    delta_frame: pd.DataFrame,
    *,
    prior_cutoff: str | date,
    requested_cutoff: str | date,
    date_columns: Sequence[str],
    key_columns: Sequence[str] | None = None,
    require_delta_after_prior: bool = True,
) -> AppendOnlyFrameMergeResult:
    """Append only genuinely new post-prior rows while keeping prior rows immutable.

    - Every row in ``prior_frame`` is preserved verbatim.
    - Any row in ``delta_frame`` with date ``> requested_cutoff`` is rejected
      (strict PIT guard).
    - When ``require_delta_after_prior`` is True, any row in ``delta_frame``
      with date ``<= prior_cutoff`` is rejected as backdated / already-sealed.
    - Any row matching a prior key/fingerprint is ignored so prior rows can
      never be overwritten or mutated.
    """

    prior_date = _require_iso_date(prior_cutoff, label="prior_cutoff")
    target_date = _require_iso_date(requested_cutoff, label="requested_cutoff")
    if target_date <= prior_date:
        raise ValueError(
            f"requested_cutoff ({target_date}) must be strictly after prior_cutoff ({prior_date})"
        )

    base = prior_frame.copy() if prior_frame is not None else pd.DataFrame()
    prior_records = base.to_dict(orient="records") if not base.empty else []
    seen_keys: set[str] = {
        _row_key(row, key_columns, normalize_date_columns=date_columns)
        for row in prior_records
    }

    delta_records = (
        delta_frame.to_dict(orient="records")
        if delta_frame is not None and not delta_frame.empty
        else []
    )
    accepted_indices: list[int] = []
    rejected_backdated = 0
    rejected_future = 0
    deduplicated = 0

    for idx, row in enumerate(delta_records):
        row_date = _parse_row_date(row, date_columns) if date_columns else None
        if row_date is not None and row_date > target_date:
            rejected_future += 1
            continue
        key = _row_key(row, key_columns, normalize_date_columns=date_columns)
        if key in seen_keys:
            deduplicated += 1
            continue
        if require_delta_after_prior and row_date is not None and row_date <= prior_date:
            rejected_backdated += 1
            continue
        seen_keys.add(key)
        accepted_indices.append(idx)

    if not accepted_indices:
        merged = base.reset_index(drop=True)
    elif base.empty:
        merged = delta_frame.iloc[accepted_indices].reset_index(drop=True)
    else:
        appended = delta_frame.iloc[accepted_indices]
        merged = pd.concat([base, appended], ignore_index=True)

    return AppendOnlyFrameMergeResult(
        frame=merged,
        prior_row_count=len(prior_records),
        appended_row_count=len(accepted_indices),
        rejected_backdated_count=rejected_backdated,
        rejected_future_count=rejected_future,
        deduplicated_count=deduplicated,
    )


def _default_event_id(event: Any) -> str:
    if isinstance(event, Mapping):
        value = str(event.get("event_id") or "").strip()
    else:
        value = str(getattr(event, "event_id", "") or "").strip()
    if not value:
        raise ValueError("event must provide a non-empty event_id")
    return value


def _default_event_availability_date(event: Any) -> date:
    if isinstance(event, Mapping):
        raw = (
            event.get("available_at")
            or event.get("announced_at")
            or event.get("effective_date")
        )
    else:
        raw = (
            getattr(event, "available_at", None)
            or getattr(event, "announced_at", None)
            or getattr(event, "effective_date", None)
        )
    parsed = _parse_iso_date(raw)
    if parsed is None:
        raise ValueError(f"event is missing a valid availability date: {raw!r}")
    return parsed


def merge_append_only_events(
    prior_events: Sequence[Any],
    delta_events: Sequence[Any],
    *,
    prior_cutoff: str | date,
    requested_cutoff: str | date,
    event_id_fn: Callable[[Any], str] = _default_event_id,
    availability_date_fn: Callable[[Any], date] = _default_event_availability_date,
) -> AppendOnlyEventMergeResult:
    """Append strictly new events in ``(prior_cutoff, requested_cutoff]`` onto prior events.

    Every verified prior event with ``availability_date <= prior_cutoff`` is
    retained verbatim and can never be mutated or overwritten. Future events
    with ``availability_date > requested_cutoff`` and backdated delta events
    with ``availability_date <= prior_cutoff`` are strictly rejected.
    """

    prior_date = _require_iso_date(prior_cutoff, label="prior_cutoff")
    target_date = _require_iso_date(requested_cutoff, label="requested_cutoff")
    if target_date <= prior_date:
        raise ValueError(
            f"requested_cutoff ({target_date}) must be strictly after prior_cutoff ({prior_date})"
        )

    sealed_prior: dict[str, Any] = {}
    for event in prior_events:
        avail = availability_date_fn(event)
        if avail > prior_date:
            continue
        eid = event_id_fn(event)
        sealed_prior.setdefault(eid, event)

    appended: dict[str, Any] = {}
    rejected_backdated = 0
    rejected_future = 0
    deduplicated = 0

    for event in delta_events:
        avail = availability_date_fn(event)
        if avail > target_date:
            rejected_future += 1
            continue
        eid = event_id_fn(event)
        if eid in sealed_prior or eid in appended:
            deduplicated += 1
            continue
        if avail <= prior_date:
            rejected_backdated += 1
            continue
        appended[eid] = event

    ordered_prior = sorted(sealed_prior.values(), key=event_id_fn)
    ordered_appended = sorted(appended.values(), key=event_id_fn)
    return AppendOnlyEventMergeResult(
        events=tuple(ordered_prior + ordered_appended),
        prior_count=len(ordered_prior),
        appended_count=len(ordered_appended),
        rejected_backdated_count=rejected_backdated,
        rejected_future_count=rejected_future,
        deduplicated_count=deduplicated,
    )
