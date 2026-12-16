"""Parameterized research data slice reader and immutable receipt generator.

Governed under Track B (RI-03B / #1296) and ADR-0005 (PIT Information State Semantics).
Bound by AGENTS.md: research_only=true, trade_ready=false.
Provides pure functional in-memory extraction over existing verified market evidence,
enforcing strict PIT cutoff filtering without copying data into duplicate databases.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import pandas as pd
import yaml

DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]
LIFECYCLE_REGISTRY_RELPATH = Path("configs/data_quality/symbol_identity_and_lifecycle_v1.yaml")
LIFECYCLE_REGISTRY_ID = "symbol_identity_and_lifecycle_v1"

LifecycleMaskMode = Literal["strict", "governed_panel"]
VALID_LIFECYCLE_MASK_MODES: tuple[str, ...] = ("strict", "governed_panel")

MARKET_TIMEZONES: dict[str, ZoneInfo] = {
    "us": ZoneInfo("America/New_York"),
    "cn": ZoneInfo("Asia/Shanghai"),
}
MARKET_CLOSE_TIMES: dict[str, time] = {
    "us": time(16, 0, 0),
    "cn": time(15, 0, 0),
}
PIT_RELEASE_AVAILABILITY_FIELDS: tuple[str, ...] = (
    "announced_at",
    "announced_date",
    "announcement_date",
    "available_at",
)

PIT_QUALIFICATION_OBSERVATION_ONLY = "observation_cutoff_verified_not_revision_certified"
PIT_QUALIFICATION_BLOCKED = "blocked_unverified"

PIT_LIMITATIONS = [
    "observation_cutoff_bound_enforced: end_date <= as_of_cutoff",
    "corporate_action_announcement_enforced_where_bridge_exists: announced_at <= as_of_cutoff",
    "vendor_available_time_unverified: t_available timestamps are not certified across all upstream provider raw feeds",
    "historical_restatements_untracked: multi-vintage revision history and restatement lineage are not yet reconstructed under ADR-0005",
]


class ResearchDataSliceError(Exception):
    """Raised when data slice resolution fails system integrity checks."""


@dataclass(frozen=True)
class DataSliceRequest:
    """Declared parameter specification for one research data slice."""

    market: str
    pool_id: str
    symbols: tuple[str, ...]
    start_date: str
    end_date: str
    as_of_cutoff: str
    price_mode: str = "anchored_adjusted"
    required_fields: tuple[str, ...] = ("open", "high", "low", "close", "volume")
    include_corporate_actions: bool = False
    lifecycle_mask_mode: LifecycleMaskMode = "strict"
    corporate_action_store_path: str | None = None

    def __post_init__(self) -> None:
        if self.lifecycle_mask_mode not in VALID_LIFECYCLE_MASK_MODES:
            raise ResearchDataSliceError(
                f"Unsupported lifecycle_mask_mode '{self.lifecycle_mask_mode}'. "
                f"Allowed: {list(VALID_LIFECYCLE_MASK_MODES)}."
            )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "market": self.market,
            "pool_id": self.pool_id,
            "symbols": list(self.symbols),
            "start_date": self.start_date,
            "end_date": self.end_date,
            "as_of_cutoff": self.as_of_cutoff,
            "price_mode": self.price_mode,
            "required_fields": list(self.required_fields),
            "include_corporate_actions": self.include_corporate_actions,
        }
        if self.lifecycle_mask_mode != "strict":
            payload["lifecycle_mask_mode"] = self.lifecycle_mask_mode
        if self.corporate_action_store_path is not None:
            payload["corporate_action_store_path"] = self.corporate_action_store_path
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DataSliceRequest:
        raw_symbols = data.get("symbols", [])
        if isinstance(raw_symbols, str):
            symbols = tuple(s.strip() for s in raw_symbols.split(",") if s.strip())
        else:
            symbols = tuple(str(s).strip() for s in raw_symbols)

        raw_fields = data.get("required_fields", ("open", "high", "low", "close", "volume"))
        if isinstance(raw_fields, str):
            fields = tuple(f.strip() for f in raw_fields.split(",") if f.strip())
        else:
            fields = tuple(str(f).strip() for f in raw_fields)

        raw_mode = str(data.get("lifecycle_mask_mode", "strict")).strip().lower()
        if raw_mode not in VALID_LIFECYCLE_MASK_MODES:
            raise ResearchDataSliceError(
                f"Unsupported lifecycle_mask_mode '{raw_mode}'. "
                f"Allowed: {list(VALID_LIFECYCLE_MASK_MODES)}."
            )
        mode: LifecycleMaskMode = "governed_panel" if raw_mode == "governed_panel" else "strict"

        raw_ca_store = data.get("corporate_action_store_path")
        ca_store = str(raw_ca_store).strip() if raw_ca_store not in (None, "") else None

        return cls(
            market=str(data["market"]).strip().lower(),
            pool_id=str(data["pool_id"]).strip(),
            symbols=symbols,
            start_date=str(data["start_date"]).strip(),
            end_date=str(data["end_date"]).strip(),
            as_of_cutoff=str(data["as_of_cutoff"]).strip(),
            price_mode=str(data.get("price_mode", "anchored_adjusted")).strip().lower(),
            required_fields=fields,
            include_corporate_actions=bool(data.get("include_corporate_actions", False)),
            lifecycle_mask_mode=mode,
            corporate_action_store_path=ca_store,
        )


@dataclass(frozen=True)
class BlockerReason:
    """Structured fail-closed reason explaining why a slice was blocked."""

    code: str
    symbol: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class DataSliceResult:
    """Immutable return object containing verified data and its cryptographic receipt."""

    receipt: dict[str, Any]
    data: pd.DataFrame | None

    @property
    def is_ready(self) -> bool:
        return self.receipt.get("status") == "ready"

    @property
    def is_blocked(self) -> bool:
        return self.receipt.get("status") == "blocked"


def _validate_iso_date(val: str, field_name: str) -> None:
    try:
        date.fromisoformat(val)
    except (ValueError, TypeError) as exc:
        raise ResearchDataSliceError(f"{field_name} must be a valid ISO date YYYY-MM-DD, got '{val}'") from exc


def _extract_iso_date(val: Any, *, context: str) -> str:
    text = str(val or "").strip()
    if not text:
        return ""
    if len(text) == 10:
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError as exc:
            raise ResearchDataSliceError(f"Invalid ISO date for {context}: '{text}'") from exc
    normalized = text.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(normalized).date().isoformat()
    except ValueError as exc:
        raise ResearchDataSliceError(f"Invalid ISO timestamp for {context}: '{text}'") from exc


def _parse_pit_timestamp(
    val: Any,
    *,
    market: str,
    context: str,
) -> tuple[str, time | None]:
    """Parse an ISO date or timestamp into market-local (YYYY-MM-DD, time_of_day | None).

    - Date-only strings (YYYY-MM-DD) return (date_str, None).
    - Timezone-aware timestamps are converted to the market's local timezone
      (America/New_York for US, Asia/Shanghai for CN) before extracting date & time.
    - Naive timestamps are interpreted conservatively in the market's local timezone.
    """
    text = str(val or "").strip()
    if not text:
        return "", None
    if len(text) == 10:
        try:
            return date.fromisoformat(text).isoformat(), None
        except ValueError as exc:
            raise ResearchDataSliceError(f"Invalid ISO date for {context}: '{text}'") from exc
    normalized = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ResearchDataSliceError(f"Invalid ISO timestamp for {context}: '{text}'") from exc

    market_tz = MARKET_TIMEZONES.get(market.strip().lower(), timezone.utc)
    if parsed.tzinfo is not None:
        local_dt = parsed.astimezone(market_tz)
    else:
        local_dt = parsed
    return local_dt.date().isoformat(), local_dt.time().replace(tzinfo=None)


def _is_post_cutoff(
    local_date: str,
    local_tod: time | None,
    *,
    cutoff: str,
    market: str,
) -> bool:
    """Return True if (local_date, local_tod) is strictly after the market-close PIT cutoff."""
    if not local_date:
        return False
    if local_date > cutoff:
        return True
    if local_date < cutoff:
        return False
    if local_tod is None:
        return False
    close_time = MARKET_CLOSE_TIMES.get(market.strip().lower(), time(16, 0, 0))
    return local_tod > close_time


@dataclass(frozen=True)
class _ListingBoundary:
    symbol: str
    market: str
    listing_start_date: str
    pre_start_disallowed: bool


@dataclass(frozen=True)
class _TerminalBoundary:
    symbol: str
    market: str
    terminal_date: str
    suspension_effective_date: str
    reason: str


@dataclass(frozen=True)
class _LifecycleRegistry:
    registry_id: str
    sha256: str
    listing_boundaries: dict[str, _ListingBoundary]
    terminal_listings: dict[str, _TerminalBoundary]
    orphan_or_corrupt: frozenset[str]


def _load_lifecycle_registry(repo_root: Path, *, market: str) -> _LifecycleRegistry:
    """Load symbol_identity_and_lifecycle_v1.yaml and bind its raw SHA256."""
    registry_path = repo_root / LIFECYCLE_REGISTRY_RELPATH
    if not registry_path.is_file():
        raise ResearchDataSliceError(
            f"Lifecycle registry missing: {registry_path}"
        )
    raw_bytes = registry_path.read_bytes()
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    try:
        payload = yaml.safe_load(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ResearchDataSliceError(f"Corrupted lifecycle registry: {registry_path}") from exc

    if not isinstance(payload, dict) or payload.get("registry_id") != LIFECYCLE_REGISTRY_ID:
        raise ResearchDataSliceError(
            f"Lifecycle registry identity mismatch in {registry_path}: "
            f"expected '{LIFECYCLE_REGISTRY_ID}'."
        )
    rules = payload.get("rules")
    if not isinstance(rules, dict):
        raise ResearchDataSliceError(f"Lifecycle registry has no rules section: {registry_path}")

    market_key = market.strip().lower()
    listing_boundaries: dict[str, _ListingBoundary] = {}
    raw_listings = rules.get("independent_listing_boundaries", {})
    if not isinstance(raw_listings, dict):
        raise ResearchDataSliceError("Lifecycle registry independent_listing_boundaries must be a mapping.")
    for raw_sym, entry in raw_listings.items():
        if not isinstance(entry, dict):
            raise ResearchDataSliceError(f"Invalid independent_listing_boundaries entry for '{raw_sym}'.")
        entry_market = str(entry.get("market", "")).strip().lower()
        if entry_market != market_key:
            continue
        sym_key = str(raw_sym).strip().upper()
        start_raw = (
            entry.get("public_trading_start")
            or entry.get("independent_history_start")
            or entry.get("listing_start_date")
        )
        start_iso = _extract_iso_date(start_raw, context=f"listing start for {sym_key}")
        if not start_iso:
            raise ResearchDataSliceError(f"Missing listing start date for '{sym_key}' in lifecycle registry.")
        pre_start_disallowed = (
            entry.get("authoritative_backtest_before_start_allowed") is False
            or entry.get("eligible_after_start_only") is True
        )
        listing_boundaries[sym_key] = _ListingBoundary(
            symbol=sym_key,
            market=entry_market,
            listing_start_date=start_iso,
            pre_start_disallowed=pre_start_disallowed,
        )

    terminal_listings: dict[str, _TerminalBoundary] = {}
    raw_terminals = rules.get("terminal_listings", {})
    if not isinstance(raw_terminals, dict):
        raise ResearchDataSliceError("Lifecycle registry terminal_listings must be a mapping.")
    for raw_sym, entry in raw_terminals.items():
        if not isinstance(entry, dict):
            raise ResearchDataSliceError(f"Invalid terminal_listings entry for '{raw_sym}'.")
        entry_market = str(entry.get("market", "")).strip().lower()
        if entry_market != market_key:
            continue
        if entry.get("active_universe_after_terminal_date_allowed") is not False:
            continue
        sym_key = str(raw_sym).strip().upper()
        terminal_iso = _extract_iso_date(entry.get("terminal_date"), context=f"terminal_date for {sym_key}")
        if not terminal_iso:
            raise ResearchDataSliceError(f"Missing terminal_date for '{sym_key}' in lifecycle registry.")
        suspension_raw = entry.get("suspension_effective_date")
        if suspension_raw:
            suspension_iso = _extract_iso_date(
                suspension_raw,
                context=f"suspension_effective_date for {sym_key}",
            )
        else:
            suspension_iso = (date.fromisoformat(terminal_iso) + timedelta(days=1)).isoformat()
        if suspension_iso <= terminal_iso:
            raise ResearchDataSliceError(
                f"suspension_effective_date '{suspension_iso}' must be after terminal_date '{terminal_iso}' for '{sym_key}'."
            )
        terminal_listings[sym_key] = _TerminalBoundary(
            symbol=sym_key,
            market=entry_market,
            terminal_date=terminal_iso,
            suspension_effective_date=suspension_iso,
            reason=str(entry.get("reason") or entry.get("event_type") or "").strip(),
        )

    orphan_set: set[str] = set()
    raw_orphans = rules.get("orphan_or_corrupt_files", {})
    if isinstance(raw_orphans, dict):
        for raw_sym, entry in raw_orphans.items():
            if isinstance(entry, dict) and str(entry.get("market", "")).strip().lower() == market_key:
                orphan_set.add(str(raw_sym).strip().upper())

    return _LifecycleRegistry(
        registry_id=LIFECYCLE_REGISTRY_ID,
        sha256=sha256,
        listing_boundaries=listing_boundaries,
        terminal_listings=terminal_listings,
        orphan_or_corrupt=frozenset(orphan_set),
    )


def _read_corporate_action_events(store_path: Path) -> tuple[list[dict[str, Any]], str]:
    """Read corporate-action records from a JSON bridge or JSONL event store."""
    raw_bytes = store_path.read_bytes()
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ResearchDataSliceError(f"Corrupted corporate action store: {store_path}") from exc

    if store_path.suffix.lower() == ".jsonl":
        events: list[dict[str, Any]] = []
        for idx, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                record = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ResearchDataSliceError(
                    f"Corrupted corporate action JSONL line {idx}: {store_path}"
                ) from exc
            if not isinstance(record, dict):
                raise ResearchDataSliceError(
                    f"Corporate action JSONL line {idx} must be a JSON object: {store_path}"
                )
            events.append(record)
        return events, file_sha256

    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ResearchDataSliceError(f"Corrupted price basis bridge: {store_path}") from exc

    if isinstance(payload, dict):
        raw_events = payload.get("events", [])
        if not isinstance(raw_events, list):
            raise ResearchDataSliceError(f"Corporate action store 'events' must be a list: {store_path}")
        return [ev for ev in raw_events if isinstance(ev, dict)], file_sha256
    if isinstance(payload, list):
        return [ev for ev in payload if isinstance(ev, dict)], file_sha256
    raise ResearchDataSliceError(f"Unsupported corporate action store structure: {store_path}")


def _collect_pit_corporate_action_violations(
    repo_root: Path,
    request: DataSliceRequest,
) -> tuple[dict[str, list[dict[str, str]]], dict[str, str]]:
    """Inspect governed bridges/JSONL and optional explicit store for post-cutoff announcements."""
    candidate_sources: list[tuple[str, Path, bool]] = []
    if request.market == "cn":
        candidate_sources.append(
            (
                "corporate_actions.cn27_price_basis_bridge",
                repo_root / "data/research/source_reconciliations/cn27/price-basis-v1.json",
                False,
            )
        )
    candidate_sources.append(
        (
            f"corporate_actions.{request.market}_price_basis_bridge",
            repo_root / "data/research/source_reconciliations" / request.market / "price-basis-v1.json",
            False,
        )
    )
    candidate_sources.append(
        (
            f"corporate_actions.{request.pool_id}.events_jsonl",
            repo_root
            / "data/research/model_data_bundle_v1/sources"
            / f"{request.market}_events/corporate_actions/events.jsonl",
            False,
        )
    )
    if request.corporate_action_store_path is not None:
        explicit_path = Path(request.corporate_action_store_path)
        if not explicit_path.is_absolute():
            explicit_path = repo_root / explicit_path
        candidate_sources.append(("corporate_actions.explicit_store", explicit_path, True))

    # Build lookup from normalized uppercase symbol to requested symbol(s)
    requested_lookup: dict[str, list[str]] = {}
    for sym in dict.fromkeys(request.symbols):
        requested_lookup.setdefault(sym.strip().upper(), []).append(sym)

    violations_by_symbol: dict[str, list[dict[str, str]]] = {}
    seen_keys: set[tuple[str, str, str, str, str]] = set()
    store_hashes: dict[str, str] = {}
    seen_paths: set[Path] = set()

    for source_key, store_path, required in candidate_sources:
        resolved = store_path.resolve()
        if resolved in seen_paths:
            continue
        if not store_path.is_file():
            if required:
                raise ResearchDataSliceError(f"Corporate action store missing: {store_path}")
            continue
        seen_paths.add(resolved)

        events, file_sha256 = _read_corporate_action_events(store_path)
        if required or request.lifecycle_mask_mode == "governed_panel":
            store_hashes[source_key] = file_sha256

        for event in events:
            ev_market = str(event.get("market", "")).strip().lower()
            if ev_market and ev_market != request.market:
                continue
            ev_sym_raw = str(event.get("symbol", "")).strip()
            matched_symbols = requested_lookup.get(ev_sym_raw.upper())
            if not matched_symbols:
                continue

            ex_field_name = "ex_date" if str(event.get("ex_date", "")).strip() else "effective_date"
            ex_raw = str(event.get("ex_date") or event.get("effective_date") or "").strip()
            ex_date, ex_tod = _parse_pit_timestamp(
                ex_raw,
                market=request.market,
                context=f"{ex_field_name} for {ev_sym_raw}",
            )

            # ADR-0005 §2.3: evaluate ALL populated release and availability timestamps;
            # fail closed on ex_date/effective_date when all release/availability fields are empty.
            pit_candidates: list[tuple[str, str, str, time | None]] = []
            for field_name in PIT_RELEASE_AVAILABILITY_FIELDS:
                raw_val = str(event.get(field_name, "")).strip()
                if not raw_val:
                    continue
                local_date, local_tod = _parse_pit_timestamp(
                    raw_val,
                    market=request.market,
                    context=f"{field_name} for {ev_sym_raw}",
                )
                pit_candidates.append((field_name, raw_val, local_date, local_tod))

            if not pit_candidates and ex_date:
                pit_candidates.append((ex_field_name, ex_raw, ex_date, ex_tod))

            post_cutoff_hits = [
                cand
                for cand in pit_candidates
                if _is_post_cutoff(
                    cand[2],
                    cand[3],
                    cutoff=request.as_of_cutoff,
                    market=request.market,
                )
            ]
            if not post_cutoff_hits:
                continue

            # Select the latest post-cutoff release/availability timestamp (max(t_release, t_available))
            trigger_field, trigger_raw, trigger_date, _ = max(
                post_cutoff_hits,
                key=lambda item: (item[2], item[3] or time.min, item[0]),
            )

            if request.lifecycle_mask_mode == "strict":
                affects_slice = (
                    request.price_mode == "anchored_adjusted"
                    or request.end_date >= trigger_date
                    or (bool(ex_date) and request.end_date >= ex_date)
                )
            else:
                if request.price_mode == "anchored_adjusted":
                    affects_slice = (not ex_date) or (ex_date >= request.start_date)
                else:
                    affects_slice = (
                        request.end_date >= trigger_date
                        or (bool(ex_date) and request.start_date <= ex_date <= request.end_date)
                    )

            if not affects_slice:
                continue

            announced_raw = str(event.get("announced_at", "")).strip() or trigger_raw
            for matched_sym in matched_symbols:
                dedupe_key = (matched_sym, trigger_field, trigger_raw, ex_date, source_key)
                if dedupe_key in seen_keys:
                    continue
                seen_keys.add(dedupe_key)
                violations_by_symbol.setdefault(matched_sym, []).append(
                    {
                        "symbol": matched_sym,
                        "trigger_field": trigger_field,
                        "trigger_timestamp": trigger_raw,
                        "announced_at": announced_raw,
                        "announced_date": trigger_date,
                        "ex_date": ex_date,
                        "event_type": str(event.get("event_type", "")).strip(),
                        "source": source_key,
                    }
                )

    return violations_by_symbol, store_hashes


def get_research_data_slice(
    request: DataSliceRequest,
    root: Path | None = None,
) -> DataSliceResult:
    """Extract a research data slice and generate an immutable evidence receipt.

    Contract & PIT Semantics:
    - Pure functional execution directly from verified market evidence.
    - status='ready' certifies that the extracted slice complies with candidate pool
      governance and observation cutoff boundaries (end_date <= as_of_cutoff).
    - Default lifecycle_mask_mode='strict' preserves exact all-or-nothing blocking.
    - Opt-in lifecycle_mask_mode='governed_panel' retains valid in-life bars across
      multi-year windows with explicit row-level is_eligible/ineligible_reason masks
      and a complete per-symbol symbol_lifecycle_ledger bound to the lifecycle YAML SHA256.
    - It does NOT assert full multi-vintage PIT certification under ADR-0005 (e.g.
      vendor availability timestamps t_available across unbridged series or historical
      financial statement restatements).
    """
    if request.lifecycle_mask_mode not in VALID_LIFECYCLE_MASK_MODES:
        raise ResearchDataSliceError(
            f"Unsupported lifecycle_mask_mode '{request.lifecycle_mask_mode}'. "
            f"Allowed: {list(VALID_LIFECYCLE_MASK_MODES)}."
        )

    repo_root = (root or DEFAULT_REPO_ROOT).resolve()
    blockers: list[BlockerReason] = []
    is_governed_panel = request.lifecycle_mask_mode == "governed_panel"

    # 1. Validate dates
    _validate_iso_date(request.start_date, "start_date")
    _validate_iso_date(request.end_date, "end_date")
    _validate_iso_date(request.as_of_cutoff, "as_of_cutoff")

    if request.start_date > request.end_date:
        blockers.append(
            BlockerReason(
                code="INVALID_DATE_RANGE",
                symbol="*",
                message=f"start_date '{request.start_date}' is after end_date '{request.end_date}'.",
            )
        )

    if request.end_date > request.as_of_cutoff:
        blockers.append(
            BlockerReason(
                code="PIT_VIOLATION_LOOKAHEAD_CUTOFF",
                symbol="*",
                message=(
                    f"Requested end_date '{request.end_date}' is after as_of_cutoff "
                    f"'{request.as_of_cutoff}'; lookahead evaluation is strictly forbidden."
                ),
            )
        )

    # 2. Validate market and pool governance
    pool_registry_path = repo_root / "configs/pools/selected_pool_registry_v1.yaml"
    if not pool_registry_path.is_file():
        raise ResearchDataSliceError(f"Pool registry missing: {pool_registry_path}")

    with pool_registry_path.open("r", encoding="utf-8") as f:
        pool_reg = yaml.safe_load(f)

    markets_cfg = pool_reg.get("markets", {})
    market_valid = request.market in markets_cfg
    if not market_valid:
        blockers.append(
            BlockerReason(
                code="INVALID_MARKET",
                symbol="*",
                message=f"Unsupported market '{request.market}'. Allowed: {list(markets_cfg.keys())}.",
            )
        )
    else:
        market_cfg = markets_cfg[request.market]
        active_pool_id = market_cfg.get("active_pool_id", "")
        if request.pool_id != active_pool_id:
            blockers.append(
                BlockerReason(
                    code="MARKET_POOL_MISMATCH",
                    symbol="*",
                    message=(
                        f"pool_id '{request.pool_id}' is not the active pool for market "
                        f"'{request.market}' (expected '{active_pool_id}')."
                    ),
                )
            )

        pool_spec_rel = market_cfg.get("pool_spec", "")
        pool_spec_path = repo_root / pool_spec_rel
        if not pool_spec_path.is_file():
            raise ResearchDataSliceError(f"Pool spec missing: {pool_spec_path}")

        with pool_spec_path.open("r", encoding="utf-8") as f:
            pool_spec = yaml.safe_load(f)

        governed_symbols = set(pool_spec.get("symbols", []))

        # Include authorized benchmark and reference instruments for this market
        ref_reg_rel = pool_reg.get("reference_instrument_registry", "")
        if ref_reg_rel:
            ref_reg_path = repo_root / ref_reg_rel
            if ref_reg_path.is_file():
                with ref_reg_path.open("r", encoding="utf-8") as rf:
                    ref_reg = yaml.safe_load(rf)
                mkt_refs = ref_reg.get("markets", {}).get(request.market, {}).get("instruments", {})
                for _, ref_info in mkt_refs.items():
                    if isinstance(ref_info, dict):
                        canon = str(ref_info.get("canonical_symbol", "")).split(".")[0].strip()
                        if canon:
                            governed_symbols.add(canon)
                        for alias in ref_info.get("provider_aliases", []):
                            clean_alias = str(alias).split(".")[0].replace("sh", "").replace("sz", "").replace("SH", "").replace("SZ", "").strip()
                            if clean_alias:
                                governed_symbols.add(clean_alias)

        catalog_path = repo_root / "data/research/market_evidence" / request.market / "catalog.json"
        if catalog_path.is_file():
            try:
                cat_data = json.loads(catalog_path.read_text(encoding="utf-8"))
                cat_bench = cat_data.get("benchmark")
                if cat_bench:
                    governed_symbols.add(str(cat_bench).strip())
                for aux in cat_data.get("auxiliary_symbols", []):
                    governed_symbols.add(str(aux).strip())
            except Exception:
                pass

        for symbol in request.symbols:
            if symbol not in governed_symbols:
                blockers.append(
                    BlockerReason(
                        code="SYMBOL_NOT_IN_GOVERNED_POOL",
                        symbol=symbol,
                        message=f"Symbol '{symbol}' is not a member of governed pool or reference registry for '{request.pool_id}'.",
                    )
                )

    # 2b. Load governed lifecycle registry when operating in governed_panel mode
    lifecycle: _LifecycleRegistry | None = None
    if is_governed_panel:
        lifecycle = _load_lifecycle_registry(repo_root, market=request.market)

    # 3. Check Corporate Actions & PIT Boundary (Bridges + Governed/Explicit Event Stores)
    pit_violations_by_symbol, ca_store_hashes = _collect_pit_corporate_action_violations(
        repo_root,
        request,
    )
    if not is_governed_panel:
        for ev_sym, sym_violations in pit_violations_by_symbol.items():
            for violation in sym_violations:
                blockers.append(
                    BlockerReason(
                        code="PIT_VIOLATION_FUTURE_EVENT_ANNOUNCEMENT",
                        symbol=ev_sym,
                        message=(
                            f"Corporate action {violation['trigger_field']} "
                            f"'{violation['trigger_timestamp']}' is after "
                            f"as_of_cutoff '{request.as_of_cutoff}'; "
                            "lookahead adjustment is strictly forbidden."
                        ),
                    )
                )

    # 4. Stream and filter symbol market evidence
    all_rows: list[dict[str, Any]] = []
    symbol_row_counts: dict[str, int] = {}
    symbol_lifecycle_ledger: dict[str, dict[str, Any]] = {}
    total_eligible_rows = 0
    total_ineligible_rows = 0

    evidence_root = repo_root / "data/research/market_evidence" / request.market / "symbols"

    if not is_governed_panel:
        for symbol in request.symbols:
            symbol_file = evidence_root / f"{symbol}.json"
            if not symbol_file.is_file():
                blockers.append(
                    BlockerReason(
                        code="DATA_MISSING_FOR_DATE_RANGE",
                        symbol=symbol,
                        message=f"Market evidence file missing for symbol '{symbol}': {symbol_file}",
                    )
                )
                continue

            try:
                symbol_data = json.loads(symbol_file.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ResearchDataSliceError(f"Corrupted symbol evidence file: {symbol_file}") from exc

            bars: list[dict[str, Any]] = symbol_data.get("bars", [])
            if not bars:
                blockers.append(
                    BlockerReason(
                        code="DATA_MISSING_FOR_DATE_RANGE",
                        symbol=symbol,
                        message=f"No bar records found for symbol '{symbol}'.",
                    )
                )
                continue

            bar_dates = [str(b.get("time", "")) for b in bars if isinstance(b, dict) and str(b.get("time", ""))]
            if not bar_dates:
                blockers.append(
                    BlockerReason(
                        code="DATA_MISSING_FOR_DATE_RANGE",
                        symbol=symbol,
                        message=f"No dated bar records found for symbol '{symbol}'.",
                    )
                )
                continue
            first_date = min(bar_dates)
            last_date = max(bar_dates)

            if request.end_date < first_date:
                blockers.append(
                    BlockerReason(
                        code="SYMBOL_NOT_YET_LISTED",
                        symbol=symbol,
                        message=(
                            f"Symbol '{symbol}' first available date is '{first_date}', "
                            f"which is after requested end_date '{request.end_date}'."
                        ),
                    )
                )
                continue

            if request.start_date > last_date:
                blockers.append(
                    BlockerReason(
                        code="DATA_MISSING_FOR_DATE_RANGE",
                        symbol=symbol,
                        message=(
                            f"Requested start_date '{request.start_date}' is after symbol '{symbol}' "
                            f"last available date '{last_date}'."
                        ),
                    )
                )
                continue

            # Filter bars in requested range [start_date, end_date]
            matched_bars = [b for b in bars if request.start_date <= str(b.get("time", "")) <= request.end_date]
            if not matched_bars:
                blockers.append(
                    BlockerReason(
                        code="DATA_MISSING_FOR_DATE_RANGE",
                        symbol=symbol,
                        message=f"No trading days found in requested range for symbol '{symbol}'.",
                    )
                )
                continue

            symbol_rows: list[dict[str, Any]] = []
            for b in matched_bars:
                row: dict[str, Any] = {
                    "symbol": symbol,
                    "time": b["time"],
                }
                for field in request.required_fields:
                    if field not in b:
                        blockers.append(
                            BlockerReason(
                                code="REQUIRED_FIELD_MISSING",
                                symbol=symbol,
                                message=f"Required field '{field}' missing from bar at '{b.get('time')}'.",
                            )
                        )
                        break
                    row[field] = b[field]
                symbol_rows.append(row)

            symbol_row_counts[symbol] = len(symbol_rows)
            all_rows.extend(symbol_rows)
    else:
        assert lifecycle is not None
        unique_symbols = list(dict.fromkeys(request.symbols))
        for symbol in unique_symbols:
            sym_key = symbol.strip().upper()
            listing_boundary = lifecycle.listing_boundaries.get(sym_key)
            terminal_boundary = lifecycle.terminal_listings.get(sym_key)
            is_orphan = sym_key in lifecycle.orphan_or_corrupt
            sym_pit_violations = pit_violations_by_symbol.get(symbol, [])

            def _make_ledger(
                *,
                lifecycle_status: str,
                eligible_rows: int = 0,
                ineligible_rows: int = 0,
                first_eligible_date: str | None = None,
                last_eligible_date: str | None = None,
                observed_first_bar_date: str | None = None,
                observed_last_bar_date: str | None = None,
                reason: str = "",
                pit_blocked_events: list[dict[str, str]] | None = None,
            ) -> dict[str, Any]:
                return {
                    "symbol": symbol,
                    "lifecycle_status": lifecycle_status,
                    "is_eligible": eligible_rows > 0,
                    "eligible_rows": eligible_rows,
                    "ineligible_rows": ineligible_rows,
                    "total_rows": eligible_rows + ineligible_rows,
                    "first_eligible_date": first_eligible_date,
                    "last_eligible_date": last_eligible_date,
                    "listing_start_date": listing_boundary.listing_start_date if listing_boundary else None,
                    "observed_first_bar_date": observed_first_bar_date,
                    "observed_last_bar_date": observed_last_bar_date,
                    "terminal_date": terminal_boundary.terminal_date if terminal_boundary else None,
                    "suspension_effective_date": (
                        terminal_boundary.suspension_effective_date if terminal_boundary else None
                    ),
                    "reason": reason,
                    "pit_blocked_events": list(pit_blocked_events or []),
                }

            if is_orphan:
                symbol_lifecycle_ledger[symbol] = _make_ledger(
                    lifecycle_status="data_missing",
                    reason="Symbol is flagged in orphan_or_corrupt_files.",
                )
                symbol_row_counts[symbol] = 0
                continue

            if not market_valid:
                symbol_lifecycle_ledger[symbol] = _make_ledger(
                    lifecycle_status="data_missing",
                    reason=f"Unsupported market '{request.market}'.",
                )
                symbol_row_counts[symbol] = 0
                continue

            symbol_file = evidence_root / f"{symbol}.json"
            if not symbol_file.is_file():
                if sym_pit_violations:
                    lead_hit = sym_pit_violations[0]
                    symbol_lifecycle_ledger[symbol] = _make_ledger(
                        lifecycle_status="pit_action_blocked",
                        reason=(
                            f"Post-cutoff corporate action {lead_hit['trigger_field']} "
                            f"({lead_hit['trigger_timestamp']} > {request.as_of_cutoff}); "
                            "market evidence file missing."
                        ),
                        pit_blocked_events=sym_pit_violations,
                    )
                elif terminal_boundary and request.start_date > terminal_boundary.terminal_date:
                    symbol_lifecycle_ledger[symbol] = _make_ledger(
                        lifecycle_status="terminated_after_date",
                        reason=(
                            f"Symbol terminated on '{terminal_boundary.terminal_date}' "
                            f"before requested start_date '{request.start_date}'."
                        ),
                    )
                elif listing_boundary and request.end_date < listing_boundary.listing_start_date:
                    symbol_lifecycle_ledger[symbol] = _make_ledger(
                        lifecycle_status="not_yet_listed",
                        reason=(
                            f"Symbol listing start '{listing_boundary.listing_start_date}' "
                            f"is after requested end_date '{request.end_date}'."
                        ),
                    )
                else:
                    symbol_lifecycle_ledger[symbol] = _make_ledger(
                        lifecycle_status="data_missing",
                        reason=f"Market evidence file missing for symbol '{symbol}': {symbol_file}",
                    )
                symbol_row_counts[symbol] = 0
                continue

            try:
                symbol_data = json.loads(symbol_file.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ResearchDataSliceError(f"Corrupted symbol evidence file: {symbol_file}") from exc

            if not isinstance(symbol_data, dict) or not isinstance(symbol_data.get("bars", []), list):
                raise ResearchDataSliceError(f"Corrupted symbol evidence schema: {symbol_file}")

            bars = symbol_data.get("bars", [])
            if not bars:
                if terminal_boundary and request.start_date > terminal_boundary.terminal_date:
                    symbol_lifecycle_ledger[symbol] = _make_ledger(
                        lifecycle_status="terminated_after_date",
                        reason=(
                            f"Symbol terminated on '{terminal_boundary.terminal_date}' "
                            f"before requested start_date '{request.start_date}'."
                        ),
                    )
                else:
                    symbol_lifecycle_ledger[symbol] = _make_ledger(
                        lifecycle_status="data_missing",
                        reason=f"No bar records found for symbol '{symbol}'.",
                    )
                symbol_row_counts[symbol] = 0
                continue

            bar_dates = [
                str(b.get("time", ""))
                for b in bars
                if isinstance(b, dict) and str(b.get("time", ""))
            ]
            if not bar_dates:
                symbol_lifecycle_ledger[symbol] = _make_ledger(
                    lifecycle_status="data_missing",
                    reason=f"No dated bar records found for symbol '{symbol}'.",
                )
                symbol_row_counts[symbol] = 0
                continue
            observed_first_date = min(bar_dates)
            observed_last_date = max(bar_dates)
            enforced_listing_start = (
                listing_boundary.listing_start_date
                if (listing_boundary and listing_boundary.pre_start_disallowed)
                else None
            )
            effective_start = (
                max(observed_first_date, enforced_listing_start)
                if enforced_listing_start
                else observed_first_date
            )

            matched_bars = [
                b for b in bars if request.start_date <= str(b.get("time", "")) <= request.end_date
            ]

            missing_field_error: str | None = None
            for b in matched_bars:
                if not isinstance(b, dict):
                    raise ResearchDataSliceError(f"Corrupted bar record in {symbol_file}")
                for field in request.required_fields:
                    if field not in b:
                        missing_field_error = (
                            f"Required field '{field}' missing from bar at '{b.get('time')}'."
                        )
                        break
                if missing_field_error:
                    break

            if missing_field_error:
                symbol_lifecycle_ledger[symbol] = _make_ledger(
                    lifecycle_status="data_missing",
                    observed_first_bar_date=observed_first_date,
                    observed_last_bar_date=observed_last_date,
                    reason=missing_field_error,
                )
                symbol_row_counts[symbol] = 0
                continue

            symbol_rows = []
            eligible_dates: list[str] = []
            sym_ineligible_count = 0

            for b in matched_bars:
                bar_time = str(b["time"])
                if sym_pit_violations:
                    row_eligible = False
                    ineligible_reason: str | None = "pit_action_blocked"
                elif enforced_listing_start and bar_time < enforced_listing_start:
                    row_eligible = False
                    ineligible_reason = (
                        "not_yet_listed"
                        if request.end_date < enforced_listing_start
                        else "before_listing_start"
                    )
                elif terminal_boundary and bar_time > terminal_boundary.terminal_date:
                    row_eligible = False
                    ineligible_reason = "after_terminal_date"
                else:
                    row_eligible = True
                    ineligible_reason = None

                row = {
                    "symbol": symbol,
                    "time": bar_time,
                }
                for field in request.required_fields:
                    row[field] = b[field]
                row["is_eligible"] = row_eligible
                row["ineligible_reason"] = ineligible_reason
                symbol_rows.append(row)

                if row_eligible:
                    eligible_dates.append(bar_time)
                else:
                    sym_ineligible_count += 1

            sym_eligible_count = len(eligible_dates)
            first_elig = min(eligible_dates) if eligible_dates else None
            last_elig = max(eligible_dates) if eligible_dates else None

            if sym_pit_violations:
                lead_hit = sym_pit_violations[0]
                status = "pit_action_blocked"
                reason = (
                    f"Post-cutoff corporate action {lead_hit['trigger_field']} "
                    f"({lead_hit['trigger_timestamp']} > {request.as_of_cutoff})."
                )
            elif sym_eligible_count == 0:
                if request.end_date < effective_start:
                    status = "not_yet_listed"
                    reason = (
                        f"First eligible date '{effective_start}' is after "
                        f"requested end_date '{request.end_date}'."
                    )
                elif terminal_boundary and request.start_date > terminal_boundary.terminal_date:
                    status = "terminated_after_date"
                    reason = (
                        f"Symbol terminated on '{terminal_boundary.terminal_date}' "
                        f"before requested start_date '{request.start_date}'."
                    )
                else:
                    status = "data_missing"
                    reason = (
                        f"No eligible trading bars found in [{request.start_date}, {request.end_date}] "
                        f"(observed [{observed_first_date}, {observed_last_date}])."
                    )
            else:
                is_terminated_before_end = bool(
                    terminal_boundary and terminal_boundary.terminal_date < request.end_date
                )
                is_late_ipo = effective_start > request.start_date
                if is_terminated_before_end:
                    assert terminal_boundary is not None
                    status = "terminated_before_end"
                    reason = (
                        f"Terminated on '{terminal_boundary.terminal_date}' "
                        f"before requested end_date '{request.end_date}'."
                    )
                    if is_late_ipo:
                        reason += (
                            f" Eligible trading started on '{effective_start}' "
                            f"after requested start_date '{request.start_date}'."
                        )
                elif is_late_ipo:
                    status = "partial_window_late_ipo"
                    reason = (
                        f"Eligible trading started on '{effective_start}' "
                        f"after requested start_date '{request.start_date}'."
                    )
                else:
                    status = "active"
                    reason = ""

            symbol_lifecycle_ledger[symbol] = _make_ledger(
                lifecycle_status=status,
                eligible_rows=sym_eligible_count,
                ineligible_rows=sym_ineligible_count,
                first_eligible_date=first_elig,
                last_eligible_date=last_elig,
                observed_first_bar_date=observed_first_date,
                observed_last_bar_date=observed_last_date,
                reason=reason,
                pit_blocked_events=sym_pit_violations,
            )
            symbol_row_counts[symbol] = len(symbol_rows)
            total_eligible_rows += sym_eligible_count
            total_ineligible_rows += sym_ineligible_count
            all_rows.extend(symbol_rows)

        # Reconcile weekend/holiday start_date offsets against the panel's earliest
        # observed trading session: a symbol without a governed listing boundary whose
        # first bar falls on the panel's first trading day within a holiday/weekend gap
        # is active across the window, not a late IPO.
        panel_first_trading_date = min(
            (
                str(entry["first_eligible_date"])
                for entry in symbol_lifecycle_ledger.values()
                if entry["first_eligible_date"]
            ),
            default=None,
        )
        req_start_dt = date.fromisoformat(request.start_date)
        for entry in symbol_lifecycle_ledger.values():
            if entry["lifecycle_status"] != "partial_window_late_ipo":
                continue
            declared_start = entry["listing_start_date"]
            if declared_start and str(declared_start) > request.start_date:
                continue
            obs_first = entry["observed_first_bar_date"]
            if (
                obs_first
                and panel_first_trading_date is not None
                and str(obs_first) <= panel_first_trading_date
                and (date.fromisoformat(str(obs_first)) - req_start_dt).days <= 10
            ):
                entry["lifecycle_status"] = "active"
                entry["reason"] = ""

        if not blockers and total_eligible_rows == 0:
            blockers.append(
                BlockerReason(
                    code="NO_ELIGIBLE_SYMBOLS",
                    symbol="*",
                    message=(
                        "Zero eligible symbols/rows remain in governed_panel mode after "
                        "lifecycle and PIT filtering."
                    ),
                )
            )

    # 5. Load authoritative Source Manifest Hashes
    source_manifest_hashes: dict[str, str] = {}
    catalog_path = repo_root / "data/research/market_evidence" / request.market / "catalog.json"
    if catalog_path.is_file():
        try:
            catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
            if "provider_manifest_sha256" in catalog:
                source_manifest_hashes[f"prices.{request.pool_id}"] = catalog["provider_manifest_sha256"]
        except json.JSONDecodeError:
            pass

    ca_manifest_path = (
        repo_root
        / "data/research/model_data_bundle_v1/sources"
        / f"{request.market}_events/corporate_actions/component_manifest.json"
    )
    if ca_manifest_path.is_file():
        try:
            ca_manifest = json.loads(ca_manifest_path.read_text(encoding="utf-8"))
            if "manifest_sha256" in ca_manifest:
                source_manifest_hashes[f"corporate_actions.{request.pool_id}"] = ca_manifest["manifest_sha256"]
            elif "details" in ca_manifest and "events_sha256" in ca_manifest["details"]:
                source_manifest_hashes[f"corporate_actions.{request.pool_id}"] = ca_manifest["details"]["events_sha256"]
        except json.JSONDecodeError:
            pass

    source_manifest_hashes.update(ca_store_hashes)
    if lifecycle is not None:
        source_manifest_hashes[f"lifecycle.{lifecycle.registry_id}"] = lifecycle.sha256

    # 6. Compute request hash & slice ID
    request_dict = request.to_dict()
    canonical_req_bytes = json.dumps(request_dict, sort_keys=True, separators=(",", ":")).encode("utf-8")
    request_hash = hashlib.sha256(canonical_req_bytes).hexdigest()
    slice_id = f"slice_{request.market}_{request_hash[:12]}"

    governed_panel_extras: dict[str, Any] = {}
    if is_governed_panel and lifecycle is not None:
        eligible_symbol_count = sum(
            1 for entry in symbol_lifecycle_ledger.values() if entry["is_eligible"]
        )
        governed_panel_extras = {
            "lifecycle_registry_id": lifecycle.registry_id,
            "lifecycle_registry_sha256": lifecycle.sha256,
            "symbol_lifecycle_ledger": symbol_lifecycle_ledger,
            "eligible_rows": total_eligible_rows,
            "ineligible_rows": total_ineligible_rows,
            "eligible_symbol_count": eligible_symbol_count,
            "requested_symbol_count": len(dict.fromkeys(request.symbols)),
        }

    # 7. Assemble outcome
    if blockers:
        receipt: dict[str, Any] = {
            "schema_version": "research_data_slice_v1",
            "slice_id": slice_id,
            "request_hash": request_hash,
            "status": "blocked",
            "lifecycle_mask_mode": request.lifecycle_mask_mode,
            "pit_qualification": PIT_QUALIFICATION_BLOCKED,
            "pit_certified": False,
            "pit_limitations": list(PIT_LIMITATIONS),
            "readiness_scope": "governed_pool_and_cutoff_compliance_only",
            "blocked_reasons": [b.to_dict() for b in blockers],
            "data_hash": None,
            "total_rows": 0,
            "symbol_row_counts": symbol_row_counts,
            "source_manifest_hashes": source_manifest_hashes,
            "market": request.market,
            "pool_id": request.pool_id,
            "as_of_cutoff": request.as_of_cutoff,
            "rights_label": "academic_and_internal_research_only",
            "research_only": True,
            "trade_ready": False,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            **governed_panel_extras,
        }
        return DataSliceResult(receipt=receipt, data=None)

    # Sort rows deterministically by (symbol, time)
    all_rows.sort(key=lambda r: (r["symbol"], r["time"]))
    canonical_data_bytes = json.dumps(all_rows, sort_keys=True, separators=(",", ":")).encode("utf-8")
    data_hash = hashlib.sha256(canonical_data_bytes).hexdigest()

    df = pd.DataFrame(all_rows)
    if is_governed_panel and not df.empty:
        df["is_eligible"] = df["is_eligible"].astype(bool)

    receipt = {
        "schema_version": "research_data_slice_v1",
        "slice_id": slice_id,
        "request_hash": request_hash,
        "status": "ready",
        "lifecycle_mask_mode": request.lifecycle_mask_mode,
        "pit_qualification": PIT_QUALIFICATION_OBSERVATION_ONLY,
        "pit_certified": False,
        "pit_limitations": list(PIT_LIMITATIONS),
        "readiness_scope": "governed_pool_and_cutoff_compliance_only",
        "blocked_reasons": [],
        "data_hash": data_hash,
        "total_rows": len(all_rows),
        "symbol_row_counts": symbol_row_counts,
        "source_manifest_hashes": source_manifest_hashes,
        "market": request.market,
        "pool_id": request.pool_id,
        "as_of_cutoff": request.as_of_cutoff,
        "rights_label": "academic_and_internal_research_only",
        "research_only": True,
        "trade_ready": False,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        **governed_panel_extras,
    }
    return DataSliceResult(receipt=receipt, data=df)
