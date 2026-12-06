"""Populate exact selected-pool PIT fundamentals and explicit corporate actions."""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter
from typing import Any

import pandas as pd
import yaml

from src.data.cn_selected_pool_event_sources import (
    populate_cn_selected_pool_event_sources,
)
from src.data.corporate_actions.yfinance_events import (
    fetch_yfinance_actions,
    yfinance_actions_to_corporate_actions,
)
from src.data.exact_frame_cache import (
    ExactFrameCache,
    filter_frame_by_cutoff,
    merge_append_only_events,
    merge_append_only_frames,
)
from src.data.fundamentals.event_store import FundamentalEvent, normalize_event_record
from src.data.fundamentals.sec_companyfacts import (
    SecCompanyFactsClient,
    companyfacts_to_events,
)
from src.data.model_data_bundle import ComponentSpec, build_model_data_bundle
from src.data.provider_timeout import (
    DEFAULT_PER_SYMBOL_TIMEOUT_SECONDS,
    DEFAULT_REQUEST_TIMEOUT_SECONDS,
    is_timeout_exception,
    run_with_deadline,
)
from src.data.selected_pool_event_population import (
    SymbolPopulation,
    publish_selected_pool_event_bundle,
    verify_selected_pool_event_bundle,
)

_FUNDAMENTAL_EVENT_COLUMNS = (
    "market",
    "symbol",
    "exchange",
    "entity_id",
    "fiscal_period_end",
    "fiscal_year",
    "fiscal_period",
    "reported_at",
    "available_at",
    "filing_type",
    "source_provider",
    "source_document_id",
    "source_endpoint",
    "field",
    "value",
    "unit",
    "currency",
    "is_quarterly",
    "is_derived",
    "derivation_rule",
    "revision_sequence",
    "supersedes_event_id",
    "retrieved_at",
    "source_hash",
    "event_id",
)
_YFINANCE_DATE_COLUMNS = ("Date", "date", "index")


def _load_yaml(path: Path) -> dict[str, Any]:
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"YAML must be a mapping: {path}")
    return payload


def _symbols(pool: dict[str, Any]) -> list[str]:
    values = [str(value).strip().upper() for value in pool.get("symbols", [])]
    expected = int(pool.get("candidate_count", 0))
    if len(values) != expected or len(set(values)) != expected:
        raise ValueError("selected-pool identity is not exact")
    return values


def _sec_mapping(symbols: list[str], identity_mapping_path: Path) -> dict[str, dict[str, str]]:
    """Load the reviewed SEC identity contract without runtime ticker discovery."""

    payload = _load_yaml(identity_mapping_path)
    if str(payload.get("pool_id", "")) != "us_selected_equities_v2":
        raise ValueError("SEC identity mapping pool_id mismatch")
    rows = payload.get("symbols")
    if not isinstance(rows, dict):
        raise ValueError("SEC identity mapping symbols must be a mapping")
    mapping: dict[str, dict[str, str]] = {}
    for symbol, row in rows.items():
        normalized_symbol = str(symbol).strip().upper()
        if isinstance(row, dict):
            cik = str(row.get("cik", "")).strip()
            title = str(row.get("title", "")).strip()
        else:
            cik = str(row).strip()
            title = ""
        if len(cik) != 10 or not cik.isdigit():
            raise ValueError(f"invalid reviewed CIK for {normalized_symbol}")
        mapping[normalized_symbol] = {
            "cik": cik,
            "title": title,
            "entity_id": f"CIK{cik}",
        }
    expected = set(symbols)
    if not set(mapping).issubset(expected):
        raise ValueError("SEC identity mapping contains symbols outside selected pool")
    declared_missing = {str(value).strip().upper() for value in payload.get("missing_symbols", [])}
    if expected - set(mapping) != declared_missing:
        raise ValueError("SEC identity mapping missing-symbol declaration is stale")
    exceptions = payload.get("declared_exceptions", {})
    if not isinstance(exceptions, dict):
        raise ValueError("SEC identity mapping exceptions must be a mapping")
    for symbol in declared_missing:
        exception = exceptions.get(symbol)
        if not isinstance(exception, dict):
            raise ValueError(f"missing SEC identity exception for {symbol}")
        entity_id = str(exception.get("entity_id", "")).strip()
        if not entity_id:
            raise ValueError(f"missing non-SEC entity_id for {symbol}")
        mapping[symbol] = {
            "cik": "",
            "title": str(exception.get("entity", "")).strip(),
            "entity_id": entity_id,
        }
    return mapping


def _fixture_population(symbols: list[str], *, kind: str) -> dict[str, SymbolPopulation]:
    status = "partial" if kind == "fundamentals" else "no_event_observed"
    return {
        symbol: SymbolPopulation(
            symbol=symbol,
            status=status,
            events=[],
            providers=["fixture"],
        )
        for symbol in symbols
    }


def _events_to_frame(events: list[FundamentalEvent]) -> pd.DataFrame:
    if not events:
        return pd.DataFrame(columns=list(_FUNDAMENTAL_EVENT_COLUMNS))
    return pd.DataFrame([event.to_dict() for event in events])


def _frame_to_fundamental_events(frame: pd.DataFrame) -> list[FundamentalEvent]:
    if frame is None or frame.empty:
        return []
    events: list[FundamentalEvent] = []
    for raw in frame.to_dict(orient="records"):
        record = {
            str(key): ("" if (key in {"derivation_rule", "supersedes_event_id"} and pd.isna(val)) else val)
            for key, val in raw.items()
        }
        record["is_quarterly"] = bool(record.get("is_quarterly", False))
        record["is_derived"] = bool(record.get("is_derived", False))
        events.append(normalize_event_record(record))
    return events


def _normalize_yfinance_frame(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame(columns=["Date", "Dividends", "Stock Splits"])
    normalized = frame.copy()
    if any(col in normalized.columns for col in _YFINANCE_DATE_COLUMNS):
        normalized = normalized.reset_index(drop=True)
    else:
        normalized = normalized.reset_index()
    if "index" in normalized.columns and "Date" not in normalized.columns:
        normalized = normalized.rename(columns={"index": "Date"})
    return normalized


def _filter_us_fundamental_events_pit(
    events: list[FundamentalEvent],
    cutoff_date: date | None,
) -> list[FundamentalEvent]:
    if cutoff_date is None:
        return events
    return [
        event
        for event in events
        if datetime.fromisoformat(event.available_at).date() <= cutoff_date
    ]


def _filter_us_action_events_pit(
    events: list[Any],
    cutoff_date: date | None,
) -> list[Any]:
    if cutoff_date is None:
        return events
    kept: list[Any] = []
    for event in events:
        avail = (
            datetime.fromisoformat(event.announced_at).date()
            if event.announced_at
            else date.fromisoformat(event.effective_date)
        )
        if avail <= cutoff_date:
            kept.append(event)
    return kept


def _populate_us(
    symbols: list[str],
    field_map: dict[str, Any],
    retrieved_at: str,
    *,
    identity_mapping_path: Path,
    sec_client: SecCompanyFactsClient | None = None,
    end_date: str | None = None,
    source_cache_root: Path | None = None,
    refresh_source_cache: bool = False,
    per_symbol_timeout_seconds: float = DEFAULT_PER_SYMBOL_TIMEOUT_SECONDS,
    request_timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
    source_reuse_out: dict[str, Any] | None = None,
) -> tuple[dict[str, SymbolPopulation], dict[str, SymbolPopulation]]:
    mapping = _sec_mapping(symbols, identity_mapping_path)
    sec = sec_client or SecCompanyFactsClient(
        timeout_seconds=min(float(request_timeout_seconds), float(per_symbol_timeout_seconds))
    )
    cutoff_date = date.fromisoformat(end_date) if end_date else None
    cache_root = Path(source_cache_root) if source_cache_root is not None else None
    fundamentals: dict[str, SymbolPopulation] = {}
    actions: dict[str, SymbolPopulation] = {}
    sec_modes: dict[str, str] = {}
    sec_prior_cutoffs: dict[str, str] = {}
    action_modes: dict[str, str] = {}
    action_prior_cutoffs: dict[str, str] = {}
    timed_out_receipts: list[dict[str, Any]] = []

    for symbol in symbols:
        identity = mapping[symbol]
        cik = identity["cik"]
        if not cik:
            sec_modes[symbol] = "identity_missing"
            fundamentals[symbol] = SymbolPopulation(
                symbol,
                "identity_missing",
                [],
                ["sec_companyfacts"],
                "SEC registrant CIK is not applicable or unavailable",
            )
        else:
            sec_started = perf_counter()
            sec_cache = (
                ExactFrameCache(cache_root / "fundamentals" / symbol / "sec_companyfacts")
                if cache_root is not None and end_date is not None
                else None
            )
            sec_identity = {
                "market": "us",
                "symbol": symbol,
                "exchange": "US",
                "cik": cik,
                "cutoff": end_date or "",
                "source_provider": "sec_companyfacts",
            }
            try:
                exact_sec = (
                    sec_cache.load_exact(identity=sec_identity, frame_names=["events"])
                    if sec_cache is not None and not refresh_source_cache
                    else None
                )
                if exact_sec is not None:
                    events = _filter_us_fundamental_events_pit(
                        _frame_to_fundamental_events(exact_sec.frames["events"]),
                        cutoff_date,
                    )
                    sec_modes[symbol] = "exact_hit"
                else:
                    prior_sec = (
                        sec_cache.find_latest_prior(
                            identity=sec_identity,
                            frame_names=["events"],
                        )
                        if sec_cache is not None and not refresh_source_cache
                        else None
                    )
                    payload = run_with_deadline(
                        lambda c=cik: sec.fetch_companyfacts(c),
                        timeout_seconds=per_symbol_timeout_seconds,
                        request_timeout_seconds=request_timeout_seconds,
                        label=f"sec_companyfacts:{symbol}",
                    )
                    if prior_sec is not None and end_date is not None:
                        prior_events = _frame_to_fundamental_events(
                            prior_sec.frames["events"]
                        )
                        # Include filings on prior_cutoff itself because available_at is filed + 1 day.
                        filed_floor = (
                            date.fromisoformat(prior_sec.cutoff) - timedelta(days=1)
                        ).isoformat()
                        delta_events = companyfacts_to_events(
                            payload,
                            symbol=symbol,
                            cik=cik,
                            exchange="US",
                            field_map=field_map,
                            retrieved_at=retrieved_at,
                            filed_after=filed_floor,
                        )
                        merged = merge_append_only_events(
                            prior_events,
                            delta_events,
                            prior_cutoff=prior_sec.cutoff,
                            requested_cutoff=end_date,
                        )
                        events = list(merged.events)
                        sec_modes[symbol] = "delta_hit"
                        sec_prior_cutoffs[symbol] = prior_sec.cutoff
                    else:
                        events = _filter_us_fundamental_events_pit(
                            companyfacts_to_events(
                                payload,
                                symbol=symbol,
                                cik=cik,
                                exchange="US",
                                field_map=field_map,
                                retrieved_at=retrieved_at,
                            ),
                            cutoff_date,
                        )
                        sec_modes[symbol] = "full_fetch"
                    if sec_cache is not None:
                        sec_cache.write_exact(
                            identity=sec_identity,
                            retrieved_at=retrieved_at,
                            frames={"events": _events_to_frame(events)},
                        )
                fundamentals[symbol] = SymbolPopulation(
                    symbol,
                    "ready" if events else "partial",
                    events,
                    ["sec_companyfacts"],
                )
            except Exception as exc:
                elapsed_ms = max(0, int(round((perf_counter() - sec_started) * 1000)))
                timed_out = is_timeout_exception(exc)
                status = "provider_timeout" if timed_out else "provider_missing"
                sec_modes[symbol] = "timeout" if timed_out else "failed"
                error_text = f"{type(exc).__name__}: {exc}"
                if timed_out:
                    timed_out_receipts.append(
                        {
                            "symbol": symbol,
                            "lane": "sec_companyfacts",
                            "status": "provider_timeout",
                            "duration_ms": elapsed_ms,
                            "error": error_text,
                        }
                    )
                fundamentals[symbol] = SymbolPopulation(
                    symbol,
                    status,
                    [],
                    ["sec_companyfacts"],
                    error_text,
                )

        action_started = perf_counter()
        action_cache = (
            ExactFrameCache(cache_root / "corporate_actions" / symbol / "yfinance_actions")
            if cache_root is not None and end_date is not None
            else None
        )
        action_identity = {
            "market": "us",
            "symbol": symbol,
            "exchange": "US",
            "cutoff": end_date or "",
            "source_provider": "yfinance_actions",
        }
        try:
            exact_action = (
                action_cache.load_exact(identity=action_identity, frame_names=["actions"])
                if action_cache is not None and not refresh_source_cache
                else None
            )
            if exact_action is not None:
                action_frame = exact_action.frames["actions"]
                action_retrieved_at = exact_action.retrieved_at
                action_modes[symbol] = "exact_hit"
            else:
                prior_action = (
                    action_cache.find_latest_prior(
                        identity=action_identity,
                        frame_names=["actions"],
                    )
                    if action_cache is not None and not refresh_source_cache
                    else None
                )
                raw_frame = run_with_deadline(
                    lambda s=symbol: fetch_yfinance_actions(s),
                    timeout_seconds=per_symbol_timeout_seconds,
                    request_timeout_seconds=request_timeout_seconds,
                    label=f"yfinance_actions:{symbol}",
                )
                normalized_frame = _normalize_yfinance_frame(raw_frame)
                if prior_action is not None and end_date is not None:
                    merged_actions = merge_append_only_frames(
                        prior_action.frames["actions"],
                        normalized_frame,
                        prior_cutoff=prior_action.cutoff,
                        requested_cutoff=end_date,
                        date_columns=_YFINANCE_DATE_COLUMNS,
                        key_columns=_YFINANCE_DATE_COLUMNS,
                        require_delta_after_prior=True,
                    )
                    action_frame = merged_actions.frame
                    action_modes[symbol] = "delta_hit"
                    action_prior_cutoffs[symbol] = prior_action.cutoff
                else:
                    if end_date is not None:
                        action_frame, _ = filter_frame_by_cutoff(
                            normalized_frame,
                            requested_cutoff=end_date,
                            date_columns=_YFINANCE_DATE_COLUMNS,
                        )
                    else:
                        action_frame = normalized_frame
                    action_modes[symbol] = "full_fetch"
                action_retrieved_at = retrieved_at
                if action_cache is not None:
                    action_cache.write_exact(
                        identity=action_identity,
                        retrieved_at=action_retrieved_at,
                        frames={"actions": action_frame},
                    )
            action_events = _filter_us_action_events_pit(
                yfinance_actions_to_corporate_actions(
                    action_frame,
                    symbol=symbol,
                    exchange="US",
                    entity_id=identity["entity_id"],
                    retrieved_at=action_retrieved_at,
                ),
                cutoff_date,
            )
            actions[symbol] = SymbolPopulation(
                symbol,
                "ready" if action_events else "no_event_observed",
                action_events,
                ["yfinance_actions"],
            )
        except Exception as exc:
            elapsed_ms = max(0, int(round((perf_counter() - action_started) * 1000)))
            timed_out = is_timeout_exception(exc)
            status = "provider_timeout" if timed_out else "provider_missing"
            action_modes[symbol] = "timeout" if timed_out else "failed"
            error_text = f"{type(exc).__name__}: {exc}"
            if timed_out:
                timed_out_receipts.append(
                    {
                        "symbol": symbol,
                        "lane": "yfinance_actions",
                        "status": "provider_timeout",
                        "duration_ms": elapsed_ms,
                        "error": error_text,
                    }
                )
            actions[symbol] = SymbolPopulation(
                symbol,
                status,
                [],
                ["yfinance_actions"],
                error_text,
            )

    if source_reuse_out is not None:
        all_modes = [*sec_modes.values(), *action_modes.values()]
        source_reuse_out.update(
            {
                "timeout_policy": {
                    "per_symbol_timeout_seconds": float(per_symbol_timeout_seconds),
                    "request_timeout_seconds": float(request_timeout_seconds),
                },
                "timed_out_symbols": timed_out_receipts,
                "cache_reuse_summary": {
                    "exact_hits": sum(mode == "exact_hit" for mode in all_modes),
                    "delta_hits": sum(mode == "delta_hit" for mode in all_modes),
                    "full_fetches": sum(mode == "full_fetch" for mode in all_modes),
                    "timeouts": sum(mode == "timeout" for mode in all_modes),
                    "failures": sum(mode == "failed" for mode in all_modes),
                },
                "fundamentals": {
                    "transport": sec.transport_evidence(),
                    "cache_modes": sec_modes,
                    "prior_cutoffs": sec_prior_cutoffs,
                },
                "corporate_actions": {
                    "cache_modes": action_modes,
                    "prior_cutoffs": action_prior_cutoffs,
                },
            }
        )
    return fundamentals, actions


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market", choices=("us", "cn"), required=True)
    parser.add_argument(
        "--contract",
        type=Path,
        default=Path("configs/data/selected_pool_event_population_v1.yaml"),
    )
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--cutoff", required=True)
    parser.add_argument("--start", default="2021-01-01")
    parser.add_argument("--fixture", action="store_true")
    parser.add_argument("--price-manifest", type=Path, default=None)
    parser.add_argument("--model-data-output", type=Path, default=None)
    parser.add_argument("--frontend-data-dir", type=Path, default=None)
    parser.add_argument("--source-cache-root", type=Path, default=None)
    parser.add_argument("--refresh-source-cache", action="store_true")
    parser.add_argument(
        "--per-symbol-timeout-seconds",
        type=float,
        default=DEFAULT_PER_SYMBOL_TIMEOUT_SECONDS,
    )
    parser.add_argument(
        "--request-timeout-seconds",
        type=float,
        default=DEFAULT_REQUEST_TIMEOUT_SECONDS,
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Verify an existing sealed bundle without contacting providers.",
    )
    args = parser.parse_args()

    contract = _load_yaml(args.contract)
    market_contract = contract["markets"][args.market]
    pool_path = Path(str(market_contract["pool_spec"]))
    pool = _load_yaml(pool_path)
    symbols = _symbols(pool)
    governance_paths = {
        "population_contract": args.contract,
        "pool_spec": pool_path,
        "selected_pool_registry": Path("configs/pools/selected_pool_registry_v1.yaml"),
        "reference_instrument_registry": Path(
            "configs/pools/reference_instrument_registry_v1.yaml"
        ),
        "lifecycle_registry": Path(
            "configs/data_quality/symbol_identity_and_lifecycle_v1.yaml"
        ),
    }
    if args.verify_only:
        manifest = verify_selected_pool_event_bundle(
            args.output_root,
            expected_market=args.market,
            expected_pool_id=str(pool["pool_id"]),
            expected_symbols=symbols,
            expected_cutoff=args.cutoff,
            expected_governance_paths=governance_paths,
        )
        print(json.dumps(manifest, ensure_ascii=False, indent=2, default=str))
        return 0
    retrieved_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    if args.fixture:
        fundamentals = _fixture_population(symbols, kind="fundamentals")
        actions = _fixture_population(symbols, kind="corporate_actions")
        source_reuse = None
    elif args.market == "us":
        sec_client = SecCompanyFactsClient(
            timeout_seconds=min(
                float(args.request_timeout_seconds),
                float(args.per_symbol_timeout_seconds),
            )
        )
        us_source_reuse: dict[str, Any] = {}
        fundamentals, actions = _populate_us(
            symbols,
            contract["fundamental_fields"]["us"],
            retrieved_at,
            identity_mapping_path=Path(str(market_contract["identity_mapping"])),
            sec_client=sec_client,
            end_date=args.cutoff,
            source_cache_root=args.source_cache_root,
            refresh_source_cache=args.refresh_source_cache,
            per_symbol_timeout_seconds=args.per_symbol_timeout_seconds,
            request_timeout_seconds=args.request_timeout_seconds,
            source_reuse_out=us_source_reuse,
        )
        source_reuse = us_source_reuse
    else:
        population = populate_cn_selected_pool_event_sources(
            symbols,
            contract["fundamental_fields"]["cn"],
            retrieved_at,
            start_date=args.start,
            end_date=args.cutoff,
            source_cache_root=args.source_cache_root,
            refresh_source_cache=args.refresh_source_cache,
            per_symbol_timeout_seconds=args.per_symbol_timeout_seconds,
            request_timeout_seconds=args.request_timeout_seconds,
        )
        fundamentals = population.fundamentals
        actions = population.corporate_actions
        source_reuse = dict(population.source_reuse)

    manifest = publish_selected_pool_event_bundle(
        market=args.market,
        pool_id=str(pool["pool_id"]),
        symbols=symbols,
        fundamentals=fundamentals,
        corporate_actions=actions,
        evidence_cutoff=args.cutoff,
        output_root=args.output_root,
        source_reuse=source_reuse,
        governance_paths=governance_paths,
        evidence_class="contract_fixture" if args.fixture else "source_bound",
    )

    if args.price_manifest and args.model_data_output:
        if manifest.get("publication_eligible") is not True:
            parser.error("contract fixtures cannot satisfy model-data readiness")
        component_paths = {
            str(record["component_kind"]): args.output_root / str(record["manifest_path"])
            for record in manifest["components"]
        }
        component_specs = [
            ComponentSpec(
                component_id=f"prices.{pool['pool_id']}",
                component_kind="selected_pool_prices",
                manifest_path=args.price_manifest,
                market=args.market,
            ),
            ComponentSpec(
                component_id=f"fundamentals.{pool['pool_id']}",
                component_kind="fundamental_coverage",
                manifest_path=component_paths["fundamental_coverage"],
                market=args.market,
            ),
            ComponentSpec(
                component_id=f"corporate_actions.{pool['pool_id']}",
                component_kind="corporate_action_coverage",
                manifest_path=component_paths["corporate_action_coverage"],
                market=args.market,
            ),
        ]
        build_model_data_bundle(
            root=Path.cwd(),
            contract_path=Path("configs/data_contracts/model_data_bundle_v1.yaml"),
            component_specs=component_specs,
            output_root=args.model_data_output,
            evidence_cutoff=args.cutoff,
            frontend_data_dir=args.frontend_data_dir,
        )
    print(json.dumps(manifest, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
