"""Acquire CN selected-pool event sources with delta caching and timeout circuit breakers."""

from __future__ import annotations

import json
import math
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Any

import pandas as pd

from src.data.corporate_actions.ashare_public_actions import (
    AsharePublicActionClient,
    eastmoney_dividend_to_events,
)
from src.data.exact_frame_cache import (
    ExactFrameCache,
    ExactFrameSnapshot,
    PriorFrameSnapshot,
    filter_frame_by_cutoff,
    load_exact_frame_snapshot,
    merge_append_only_frames,
    write_exact_frame_snapshot,
)
from src.data.fundamentals.ashare_public_financials import (
    AsharePublicFinancialClient,
    cninfo_period_disclosures,
    sina_statement_to_events,
)
from src.data.provider_timeout import (
    DEFAULT_PER_SYMBOL_TIMEOUT_SECONDS,
    DEFAULT_REQUEST_TIMEOUT_SECONDS,
    ProviderTimeoutError,
    check_deadline,
    is_timeout_exception,
    run_lanes_with_deadline,
)
from src.data.selected_pool_event_population import SymbolPopulation

STATEMENTS = ("资产负债表", "利润表", "现金流量表")
STATEMENT_CACHE_NAMES = {
    "资产负债表": "balance_sheet",
    "利润表": "income_statement",
    "现金流量表": "cash_flow_statement",
}
_LANE_ORDER = ("cninfo_disclosures", "sina_statements", "eastmoney_dividends")
_EXACT_REUSE_MODES = {"exact_cutoff_reuse", "legacy_exact_cutoff_reuse"}
_DELTA_REUSE_MODES = {"delta_hit", "delta_reused_no_new_disclosure"}
_ALL_REUSE_MODES = _EXACT_REUSE_MODES | _DELTA_REUSE_MODES

_CNINFO_DATE_COLUMNS = ("公告时间", "公告日期", "date")
_SINA_DATE_COLUMNS = ("报告日", "报告日期", "date")
_SINA_KEY_COLUMNS = ("报告日", "报告日期", "date", "类型")
_EASTMONEY_DATE_COLUMNS = (
    "最新公告日期",
    "实施公告日",
    "业绩披露日期",
    "除权除息日",
    "除权日",
    "A股除权除息日",
)
_EASTMONEY_KEY_COLUMNS = (
    "报告期",
    "报告时间",
    "最新公告日期",
    "实施公告日",
    "业绩披露日期",
    "除权除息日",
    "除权日",
    "A股除权除息日",
)


@dataclass(frozen=True)
class CnEventSourcePopulation:
    """Exact-pool populations and the acquisition receipt used to produce them."""

    fundamentals: Mapping[str, SymbolPopulation]
    corporate_actions: Mapping[str, SymbolPopulation]
    source_reuse: Mapping[str, Any]


@dataclass(frozen=True)
class _LaneResult:
    frames: Mapping[str, pd.DataFrame] | None
    retrieved_at: str | None
    mode: str
    duration_ms: int
    error: str | None = None
    prior_cutoff: str | None = None
    cache_mode: str = "full_fetch"


def _cn_exchange(symbol: str) -> str:
    if symbol.startswith(("4", "8", "9")):
        return "BSE"
    return "SSE" if symbol.startswith(("5", "6")) else "SZSE"


def _duration_ms(started_at: float, clock: Callable[[], float]) -> int:
    return max(0, int(round((clock() - started_at) * 1000)))


def _error(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


def _next_day_compact(iso_date: str) -> str:
    return (date.fromisoformat(iso_date) + timedelta(days=1)).strftime("%Y%m%d")


def _validate_frames(
    frames: Mapping[str, pd.DataFrame],
    frame_names: Sequence[str],
) -> dict[str, pd.DataFrame]:
    expected = tuple(frame_names)
    if set(frames) != set(expected):
        raise ValueError("provider lane returned an unexpected frame set")
    normalized: dict[str, pd.DataFrame] = {}
    for name in expected:
        frame = frames[name]
        if not isinstance(frame, pd.DataFrame):
            raise TypeError(f"provider lane value is not a DataFrame: {name}")
        normalized[name] = frame
    return normalized


def _cache_mode_for_lane_mode(mode: str) -> str:
    if mode in _EXACT_REUSE_MODES:
        return "exact_hit"
    if mode in _DELTA_REUSE_MODES:
        return "delta_hit"
    if mode == "provider_timeout":
        return "timeout"
    if mode in {"source_fetch_failed", "source_transform_failed"}:
        return "failed"
    return "full_fetch"


def _acquire_lane(
    *,
    cache_root: Path | None,
    identity: Mapping[str, Any],
    frame_names: Sequence[str],
    retrieved_at: str,
    refresh_cache: bool,
    fetch: Callable[[], Mapping[str, pd.DataFrame]],
    legacy_snapshot: ExactFrameSnapshot | None,
    clock: Callable[[], float],
    exact_snapshot: ExactFrameSnapshot | None = None,
    prior_snapshot: PriorFrameSnapshot | None = None,
    delta_fetch: Callable[[PriorFrameSnapshot], Mapping[str, pd.DataFrame]] | None = None,
    merge_delta: Callable[
        [Mapping[str, pd.DataFrame], Mapping[str, pd.DataFrame], PriorFrameSnapshot],
        Mapping[str, pd.DataFrame],
    ]
    | None = None,
    pit_filter: Callable[[Mapping[str, pd.DataFrame]], Mapping[str, pd.DataFrame]] | None = None,
) -> _LaneResult:
    started_at = clock()
    try:
        if cache_root is not None and not refresh_cache:
            snapshot = exact_snapshot
            if snapshot is None:
                snapshot = load_exact_frame_snapshot(
                    cache_root,
                    identity=identity,
                    frame_names=frame_names,
                )
            if snapshot is not None:
                return _LaneResult(
                    snapshot.frames,
                    snapshot.retrieved_at,
                    "exact_cutoff_reuse",
                    _duration_ms(started_at, clock),
                    cache_mode="exact_hit",
                )
            if legacy_snapshot is not None:
                frames = _validate_frames(
                    {name: legacy_snapshot.frames[name] for name in frame_names},
                    frame_names,
                )
                write_exact_frame_snapshot(
                    cache_root,
                    identity=identity,
                    retrieved_at=legacy_snapshot.retrieved_at,
                    frames=frames,
                )
                return _LaneResult(
                    frames,
                    legacy_snapshot.retrieved_at,
                    "legacy_exact_cutoff_reuse",
                    _duration_ms(started_at, clock),
                    cache_mode="exact_hit",
                )
            if (
                prior_snapshot is not None
                and delta_fetch is not None
                and merge_delta is not None
            ):
                delta_frames = _validate_frames(delta_fetch(prior_snapshot), frame_names)
                merged_frames = _validate_frames(
                    merge_delta(prior_snapshot.frames, delta_frames, prior_snapshot),
                    frame_names,
                )
                write_exact_frame_snapshot(
                    cache_root,
                    identity=identity,
                    retrieved_at=retrieved_at,
                    frames=merged_frames,
                )
                return _LaneResult(
                    merged_frames,
                    retrieved_at,
                    "delta_hit",
                    _duration_ms(started_at, clock),
                    prior_cutoff=prior_snapshot.cutoff,
                    cache_mode="delta_hit",
                )

        frames = _validate_frames(fetch(), frame_names)
        if pit_filter is not None:
            frames = _validate_frames(pit_filter(frames), frame_names)
        if cache_root is not None:
            write_exact_frame_snapshot(
                cache_root,
                identity=identity,
                retrieved_at=retrieved_at,
                frames=frames,
            )
        return _LaneResult(
            frames,
            retrieved_at,
            "source_fetch",
            _duration_ms(started_at, clock),
            cache_mode="full_fetch",
        )
    except Exception as exc:
        mode = "provider_timeout" if is_timeout_exception(exc) else "source_fetch_failed"
        return _LaneResult(
            None,
            None,
            mode,
            _duration_ms(started_at, clock),
            _error(exc),
            cache_mode=_cache_mode_for_lane_mode(mode),
        )


def _legacy_snapshot(
    cache_root: Path | None,
    *,
    identity: Mapping[str, Any],
    refresh_cache: bool,
) -> ExactFrameSnapshot | None:
    if cache_root is None or refresh_cache:
        return None
    if (
        (cache_root / "cninfo" / "metadata.json").is_file()
        and (cache_root / "sina" / "metadata.json").is_file()
    ):
        return None
    return load_exact_frame_snapshot(
        cache_root,
        identity=identity,
        frame_names=["disclosures", *STATEMENT_CACHE_NAMES.values()],
    )


def _latest_retrieved_at(*values: str | None) -> str:
    normalized = [value for value in values if value]
    if len(normalized) != len(values):
        raise ValueError("all successful source lanes require retrieved_at")

    def parsed(value: str) -> datetime:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None:
            raise ValueError("source retrieved_at must be timezone-aware")
        return result

    return max(normalized, key=parsed)


def _percentile(values: Sequence[int], quantile: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * quantile) - 1)]


def _lane_summary(results: Mapping[str, _LaneResult]) -> dict[str, Any]:
    modes = {symbol: result.mode for symbol, result in results.items()}
    cache_modes = {symbol: result.cache_mode for symbol, result in results.items()}
    prior_cutoffs = {
        symbol: result.prior_cutoff
        for symbol, result in results.items()
        if result.prior_cutoff is not None
    }
    timed_out_symbols = sorted(
        symbol for symbol, result in results.items() if result.mode == "provider_timeout"
    )
    durations = {symbol: result.duration_ms for symbol, result in results.items()}
    slowest = sorted(durations.items(), key=lambda item: (-item[1], item[0]))[:5]
    return {
        "exact_cutoff_reuse_count": sum(
            result.mode == "exact_cutoff_reuse" for result in results.values()
        ),
        "legacy_exact_cutoff_reuse_count": sum(
            result.mode == "legacy_exact_cutoff_reuse" for result in results.values()
        ),
        "delta_hit_count": sum(
            result.mode in _DELTA_REUSE_MODES for result in results.values()
        ),
        "delta_reused_no_new_disclosure_count": sum(
            result.mode == "delta_reused_no_new_disclosure"
            for result in results.values()
        ),
        "source_fetch_count": sum(
            result.mode == "source_fetch" for result in results.values()
        ),
        "provider_timeout_count": sum(
            result.mode == "provider_timeout" for result in results.values()
        ),
        "source_fetch_failed_count": sum(
            result.mode == "source_fetch_failed" for result in results.values()
        ),
        "timed_out_symbols": timed_out_symbols,
        "modes": modes,
        "cache_modes": cache_modes,
        "prior_cutoffs": prior_cutoffs,
        "duration_ms": {
            "total_provider_work": sum(durations.values()),
            "p50": _percentile(list(durations.values()), 0.50),
            "p95": _percentile(list(durations.values()), 0.95),
            "max": max(durations.values(), default=0),
            "slowest_symbols": [
                {"symbol": symbol, "duration_ms": duration}
                for symbol, duration in slowest
            ],
        },
    }


def _aggregate_summary(modes: Mapping[str, str]) -> dict[str, Any]:
    return {
        "exact_cutoff_reuse_count": sum(
            mode == "exact_cutoff_reuse" for mode in modes.values()
        ),
        "delta_hit_count": sum(mode in _DELTA_REUSE_MODES for mode in modes.values()),
        "source_fetch_count": sum(mode == "source_fetch" for mode in modes.values()),
        "provider_timeout_count": sum(
            mode == "provider_timeout" for mode in modes.values()
        ),
        "source_fetch_failed_count": sum(
            mode in {"source_fetch_failed", "source_transform_failed"}
            for mode in modes.values()
        ),
        "mixed_source_reuse_count": sum(
            mode == "mixed_source_reuse" for mode in modes.values()
        ),
        "modes": dict(modes),
    }


def _fundamental_mode(cninfo: _LaneResult, sina: _LaneResult) -> str:
    modes = {cninfo.mode, sina.mode}
    if "provider_timeout" in modes:
        return "provider_timeout"
    if "source_fetch_failed" in modes:
        return "source_fetch_failed"
    if modes == {"source_fetch"}:
        return "source_fetch"
    if modes.issubset(_EXACT_REUSE_MODES):
        return "exact_cutoff_reuse"
    if modes.issubset(_ALL_REUSE_MODES) and bool(modes & _DELTA_REUSE_MODES):
        return "delta_hit"
    return "mixed_source_reuse"


def _default_progress(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _emit_progress(
    progress: Callable[[str], None],
    *,
    symbol: str,
    symbol_index: int,
    symbol_count: int,
    duration_ms: int,
    lanes: Mapping[str, _LaneResult],
    fundamental_status: str,
    action_status: str,
) -> None:
    progress(
        json.dumps(
            {
                "event": "cn_selected_pool_symbol_complete",
                "symbol": symbol,
                "symbol_index": symbol_index,
                "symbol_count": symbol_count,
                "duration_ms": duration_ms,
                "lane_modes": {name: lanes[name].mode for name in _LANE_ORDER},
                "lane_cache_modes": {
                    name: lanes[name].cache_mode for name in _LANE_ORDER
                },
                "lane_duration_ms": {
                    name: lanes[name].duration_ms for name in _LANE_ORDER
                },
                "fundamental_status": fundamental_status,
                "corporate_action_status": action_status,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )


def _lane_result_from_outcome(
    outcome_value: _LaneResult | None,
    outcome_error: Exception | None,
    timed_out: bool,
    duration_ms: int,
) -> _LaneResult:
    if outcome_value is not None and outcome_error is None:
        return outcome_value
    mode = "provider_timeout" if timed_out else "source_fetch_failed"
    error_text = _error(outcome_error) if outcome_error is not None else "unknown lane error"
    return _LaneResult(
        None,
        None,
        mode,
        duration_ms,
        error_text,
        cache_mode=_cache_mode_for_lane_mode(mode),
    )


def _build_client(
    factory: Callable[[], Any],
    *,
    request_timeout_seconds: float,
) -> Any:
    client = factory()
    if hasattr(client, "request_timeout_seconds"):
        client.request_timeout_seconds = float(request_timeout_seconds)
    return client


def _statement_periods(frame: pd.DataFrame) -> set[str]:
    if frame is None or frame.empty:
        return set()
    periods: set[str] = set()
    for raw in frame.to_dict(orient="records"):
        row_type = str(raw.get("类型", "")).strip()
        if row_type and "合并" not in row_type:
            continue
        report_value = raw.get("报告日", raw.get("报告日期", raw.get("date")))
        parsed = pd.to_datetime(report_value, errors="coerce")
        if not pd.isna(parsed):
            periods.add(parsed.date().isoformat())
    return periods


def _sina_covers_disclosed_periods(
    sina_frames: Mapping[str, pd.DataFrame],
    disclosures: Mapping[str, Mapping[str, str]],
    frame_names: Sequence[str],
) -> bool:
    if not disclosures:
        return True
    required = set(disclosures)
    return all(
        required.issubset(_statement_periods(sina_frames[name]))
        for name in frame_names
    )


def _filter_fundamental_events_pit(
    events: Sequence[Any],
    cutoff: date,
) -> list[Any]:
    return [
        event
        for event in events
        if datetime.fromisoformat(event.available_at).date() <= cutoff
    ]


def _filter_action_events_pit(
    events: Sequence[Any],
    cutoff: date,
) -> list[Any]:
    kept: list[Any] = []
    for event in events:
        if event.announced_at:
            avail = datetime.fromisoformat(event.announced_at).date()
        else:
            avail = date.fromisoformat(event.effective_date)
        if avail <= cutoff:
            kept.append(event)
    return kept


def populate_cn_selected_pool_event_sources(
    symbols: Sequence[str],
    field_map: Mapping[str, Any],
    retrieved_at: str,
    *,
    start_date: str,
    end_date: str,
    source_cache_root: Path | None = None,
    refresh_source_cache: bool = False,
    per_symbol_timeout_seconds: float = DEFAULT_PER_SYMBOL_TIMEOUT_SECONDS,
    request_timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
    allow_delta_cache: bool = True,
    clock: Callable[[], float] = perf_counter,
    progress: Callable[[str], None] = _default_progress,
) -> CnEventSourcePopulation:
    """Populate one exact CN pool with delta caching and bounded provider deadlines."""

    selected_symbols = [str(symbol).strip().upper() for symbol in symbols]
    if not selected_symbols or len(selected_symbols) != len(set(selected_symbols)):
        raise ValueError("CN selected-pool symbols must be non-empty and unique")
    if per_symbol_timeout_seconds <= 0:
        raise ValueError("per_symbol_timeout_seconds must be positive")
    if request_timeout_seconds <= 0:
        raise ValueError("request_timeout_seconds must be positive")

    cutoff_date = date.fromisoformat(end_date)
    disclosure_client = _build_client(
        AsharePublicFinancialClient,
        request_timeout_seconds=request_timeout_seconds,
    )
    statement_client = _build_client(
        AsharePublicFinancialClient,
        request_timeout_seconds=request_timeout_seconds,
    )
    action_client = _build_client(
        AsharePublicActionClient,
        request_timeout_seconds=request_timeout_seconds,
    )
    cache_root = Path(source_cache_root) if source_cache_root is not None else None
    start_compact = start_date.replace("-", "")
    end_compact = end_date.replace("-", "")
    fundamentals: dict[str, SymbolPopulation] = {}
    actions: dict[str, SymbolPopulation] = {}
    lane_results: dict[str, dict[str, _LaneResult]] = {
        name: {} for name in _LANE_ORDER
    }
    fundamental_modes: dict[str, str] = {}
    action_modes: dict[str, str] = {}
    timed_out_receipts: list[dict[str, Any]] = []
    run_started_at = clock()

    for symbol_index, symbol in enumerate(selected_symbols, start=1):
        symbol_started_at = clock()
        symbol_wall_start = perf_counter()
        symbol_wall_deadline = symbol_wall_start + float(per_symbol_timeout_seconds)
        exchange = _cn_exchange(symbol)
        base_identity = {
            "market": "cn",
            "symbol": symbol,
            "exchange": exchange,
            "start": start_date,
            "cutoff": end_date,
        }
        cninfo_root = (
            cache_root / "fundamentals" / symbol / "cninfo"
            if cache_root is not None
            else None
        )
        sina_root = (
            cache_root / "fundamentals" / symbol / "sina"
            if cache_root is not None
            else None
        )
        action_root = (
            cache_root / "corporate_actions" / symbol
            if cache_root is not None
            else None
        )
        cninfo_identity = {
            **base_identity,
            "source_provider": "akshare_cninfo_disclosures",
        }
        sina_identity = {
            **base_identity,
            "source_provider": "akshare_sina_financial_reports",
        }
        action_identity = {
            **base_identity,
            "source_provider": "akshare_eastmoney_dividend",
        }
        statement_frame_names = list(STATEMENT_CACHE_NAMES.values())

        legacy = _legacy_snapshot(
            cache_root / "fundamentals" / symbol if cache_root is not None else None,
            identity={
                **base_identity,
                "source_provider": "akshare_sina_financial_report_cninfo_time",
            },
            refresh_cache=refresh_source_cache,
        )

        cninfo_exact: ExactFrameSnapshot | None = None
        sina_exact: ExactFrameSnapshot | None = None
        action_exact: ExactFrameSnapshot | None = None
        cninfo_prior: PriorFrameSnapshot | None = None
        sina_prior: PriorFrameSnapshot | None = None
        action_prior: PriorFrameSnapshot | None = None

        if cache_root is not None and not refresh_source_cache:
            if cninfo_root is not None:
                cninfo_cache = ExactFrameCache(cninfo_root)
                cninfo_exact = cninfo_cache.load_exact(
                    identity=cninfo_identity,
                    frame_names=["disclosures"],
                )
                if allow_delta_cache and cninfo_exact is None and legacy is None:
                    cninfo_prior = cninfo_cache.find_latest_prior(
                        identity=cninfo_identity,
                        frame_names=["disclosures"],
                    )
            if sina_root is not None:
                sina_cache = ExactFrameCache(sina_root)
                sina_exact = sina_cache.load_exact(
                    identity=sina_identity,
                    frame_names=statement_frame_names,
                )
                if allow_delta_cache and sina_exact is None and legacy is None:
                    sina_prior = sina_cache.find_latest_prior(
                        identity=sina_identity,
                        frame_names=statement_frame_names,
                    )
            if action_root is not None:
                action_cache = ExactFrameCache(action_root)
                action_exact = action_cache.load_exact(
                    identity=action_identity,
                    frame_names=["dividends"],
                )
                if allow_delta_cache and action_exact is None:
                    action_prior = action_cache.find_latest_prior(
                        identity=action_identity,
                        frame_names=["dividends"],
                    )

        def _fetch_cninfo_full(sym: str = symbol) -> Mapping[str, pd.DataFrame]:
            return {
                "disclosures": disclosure_client.fetch_disclosures(
                    symbol=sym,
                    start_date=start_compact,
                    end_date=end_compact,
                )
            }

        def _fetch_cninfo_delta(
            prior: PriorFrameSnapshot,
            sym: str = symbol,
        ) -> Mapping[str, pd.DataFrame]:
            return {
                "disclosures": disclosure_client.fetch_disclosures(
                    symbol=sym,
                    start_date=_next_day_compact(prior.cutoff),
                    end_date=end_compact,
                )
            }

        def _merge_cninfo_delta(
            prior_frames: Mapping[str, pd.DataFrame],
            delta_frames: Mapping[str, pd.DataFrame],
            prior: PriorFrameSnapshot,
        ) -> Mapping[str, pd.DataFrame]:
            merged = merge_append_only_frames(
                prior_frames["disclosures"],
                delta_frames["disclosures"],
                prior_cutoff=prior.cutoff,
                requested_cutoff=end_date,
                date_columns=_CNINFO_DATE_COLUMNS,
                require_delta_after_prior=True,
            )
            return {"disclosures": merged.frame}

        def _pit_filter_cninfo(
            frames: Mapping[str, pd.DataFrame],
        ) -> Mapping[str, pd.DataFrame]:
            filtered, _ = filter_frame_by_cutoff(
                frames["disclosures"],
                requested_cutoff=end_date,
                date_columns=_CNINFO_DATE_COLUMNS,
            )
            return {"disclosures": filtered}

        def _fetch_sina_all(
            sym: str = symbol,
            exch: str = exchange,
            wall_deadline: float = symbol_wall_deadline,
            wall_start: float = symbol_wall_start,
        ) -> Mapping[str, pd.DataFrame]:
            fetched: dict[str, pd.DataFrame] = {}
            for statement in STATEMENTS:
                check_deadline(
                    wall_deadline,
                    lane="sina_statements",
                    timeout_seconds=per_symbol_timeout_seconds,
                    started_at=wall_start,
                )
                fetched[STATEMENT_CACHE_NAMES[statement]] = statement_client.fetch_statement(
                    symbol=sym,
                    exchange=exch,
                    statement=statement,
                )
            return fetched

        def _merge_sina_delta(
            prior_frames: Mapping[str, pd.DataFrame],
            delta_frames: Mapping[str, pd.DataFrame],
            prior: PriorFrameSnapshot,
        ) -> Mapping[str, pd.DataFrame]:
            merged_map: dict[str, pd.DataFrame] = {}
            for frame_name in statement_frame_names:
                merged = merge_append_only_frames(
                    prior_frames[frame_name],
                    delta_frames[frame_name],
                    prior_cutoff=prior.cutoff,
                    requested_cutoff=end_date,
                    date_columns=_SINA_DATE_COLUMNS,
                    key_columns=_SINA_KEY_COLUMNS,
                    require_delta_after_prior=False,
                )
                merged_map[frame_name] = merged.frame
            return merged_map

        def _pit_filter_sina(
            frames: Mapping[str, pd.DataFrame],
        ) -> Mapping[str, pd.DataFrame]:
            filtered_map: dict[str, pd.DataFrame] = {}
            for frame_name in statement_frame_names:
                filtered, _ = filter_frame_by_cutoff(
                    frames[frame_name],
                    requested_cutoff=end_date,
                    date_columns=_SINA_DATE_COLUMNS,
                )
                filtered_map[frame_name] = filtered
            return filtered_map

        def _fetch_dividends(sym: str = symbol) -> Mapping[str, pd.DataFrame]:
            return {"dividends": action_client.fetch_dividends(symbol=sym)}

        def _merge_dividends_delta(
            prior_frames: Mapping[str, pd.DataFrame],
            delta_frames: Mapping[str, pd.DataFrame],
            prior: PriorFrameSnapshot,
        ) -> Mapping[str, pd.DataFrame]:
            merged = merge_append_only_frames(
                prior_frames["dividends"],
                delta_frames["dividends"],
                prior_cutoff=prior.cutoff,
                requested_cutoff=end_date,
                date_columns=_EASTMONEY_DATE_COLUMNS,
                key_columns=_EASTMONEY_KEY_COLUMNS,
                require_delta_after_prior=True,
            )
            return {"dividends": merged.frame}

        def _pit_filter_dividends(
            frames: Mapping[str, pd.DataFrame],
        ) -> Mapping[str, pd.DataFrame]:
            filtered, _ = filter_frame_by_cutoff(
                frames["dividends"],
                requested_cutoff=end_date,
                date_columns=_EASTMONEY_DATE_COLUMNS,
            )
            return {"dividends": filtered}

        def _run_cninfo() -> _LaneResult:
            return _acquire_lane(
                cache_root=cninfo_root,
                identity=cninfo_identity,
                frame_names=["disclosures"],
                retrieved_at=retrieved_at,
                refresh_cache=refresh_source_cache,
                fetch=_fetch_cninfo_full,
                legacy_snapshot=legacy,
                clock=clock,
                exact_snapshot=cninfo_exact,
                prior_snapshot=cninfo_prior,
                delta_fetch=_fetch_cninfo_delta if cninfo_prior is not None else None,
                merge_delta=_merge_cninfo_delta if cninfo_prior is not None else None,
                pit_filter=_pit_filter_cninfo,
            )

        def _run_sina() -> _LaneResult:
            return _acquire_lane(
                cache_root=sina_root,
                identity=sina_identity,
                frame_names=statement_frame_names,
                retrieved_at=retrieved_at,
                refresh_cache=refresh_source_cache,
                fetch=_fetch_sina_all,
                legacy_snapshot=legacy,
                clock=clock,
                exact_snapshot=sina_exact,
                prior_snapshot=sina_prior,
                delta_fetch=(
                    (lambda _prior: _fetch_sina_all())
                    if sina_prior is not None
                    else None
                ),
                merge_delta=_merge_sina_delta if sina_prior is not None else None,
                pit_filter=_pit_filter_sina,
            )

        def _run_actions() -> _LaneResult:
            return _acquire_lane(
                cache_root=action_root,
                identity=action_identity,
                frame_names=["dividends"],
                retrieved_at=retrieved_at,
                refresh_cache=refresh_source_cache,
                fetch=_fetch_dividends,
                legacy_snapshot=None,
                clock=clock,
                exact_snapshot=action_exact,
                prior_snapshot=action_prior,
                delta_fetch=(
                    (lambda _prior: _fetch_dividends())
                    if action_prior is not None
                    else None
                ),
                merge_delta=_merge_dividends_delta if action_prior is not None else None,
                pit_filter=_pit_filter_dividends,
            )

        smart_sina_delta = (
            allow_delta_cache
            and not refresh_source_cache
            and cninfo_prior is not None
            and sina_prior is not None
            and cninfo_prior.cutoff == sina_prior.cutoff
            and cninfo_exact is None
            and sina_exact is None
            and legacy is None
        )

        if smart_sina_delta:
            assert cninfo_prior is not None and sina_prior is not None
            phase1 = run_lanes_with_deadline(
                {
                    "cninfo_disclosures": _run_cninfo,
                    "eastmoney_dividends": _run_actions,
                },
                deadline_seconds=per_symbol_timeout_seconds,
                request_timeout_seconds=request_timeout_seconds,
                clock=clock,
            )
            cninfo_res = _lane_result_from_outcome(
                phase1["cninfo_disclosures"].value,
                phase1["cninfo_disclosures"].error,
                phase1["cninfo_disclosures"].timed_out,
                phase1["cninfo_disclosures"].duration_ms,
            )
            action_res = _lane_result_from_outcome(
                phase1["eastmoney_dividends"].value,
                phase1["eastmoney_dividends"].error,
                phase1["eastmoney_dividends"].timed_out,
                phase1["eastmoney_dividends"].duration_ms,
            )
            if cninfo_res.error is not None or cninfo_res.frames is None:
                # CNINFO failed or timed out; do not write an unverified Sina snapshot.
                sina_res = _LaneResult(
                    None,
                    None,
                    "source_fetch_failed",
                    0,
                    "skipped because cninfo_disclosures did not complete",
                    cache_mode="failed",
                )
            else:
                sina_started = clock()
                prior_disclosures = cninfo_period_disclosures(
                    cninfo_prior.frames["disclosures"]
                )
                merged_disclosures = cninfo_period_disclosures(
                    cninfo_res.frames["disclosures"]
                )
                can_reuse_sina = (
                    merged_disclosures == prior_disclosures
                    and _sina_covers_disclosed_periods(
                        sina_prior.frames,
                        merged_disclosures,
                        statement_frame_names,
                    )
                )
                if can_reuse_sina:
                    # Verified unchanged CNINFO disclosures in (prior_cutoff, end_date] AND
                    # every disclosed period is already present across all 3 statements in the
                    # SHA256-verified sealed Sina snapshot -> skip Sina network calls safely.
                    reused_frames = {
                        name: sina_prior.frames[name] for name in statement_frame_names
                    }
                    if sina_root is not None:
                        write_exact_frame_snapshot(
                            sina_root,
                            identity=sina_identity,
                            retrieved_at=sina_prior.retrieved_at,
                            frames=reused_frames,
                        )
                    sina_res = _LaneResult(
                        reused_frames,
                        sina_prior.retrieved_at,
                        "delta_reused_no_new_disclosure",
                        _duration_ms(sina_started, clock),
                        prior_cutoff=sina_prior.cutoff,
                        cache_mode="delta_hit",
                    )
                else:
                    remaining_budget = symbol_wall_deadline - perf_counter()
                    if remaining_budget <= 0:
                        elapsed_ms = _duration_ms(symbol_started_at, clock)
                        timeout_exc = ProviderTimeoutError(
                            (
                                f"lane 'sina_statements' exceeded "
                                f"{float(per_symbol_timeout_seconds):.2f}s "
                                f"wall-clock deadline (elapsed {elapsed_ms} ms)"
                            ),
                            lane="sina_statements",
                            timeout_seconds=per_symbol_timeout_seconds,
                            elapsed_ms=elapsed_ms,
                        )
                        sina_res = _LaneResult(
                            None,
                            None,
                            "provider_timeout",
                            elapsed_ms,
                            _error(timeout_exc),
                            cache_mode="timeout",
                        )
                    else:
                        phase2 = run_lanes_with_deadline(
                            {"sina_statements": _run_sina},
                            deadline_seconds=remaining_budget,
                            request_timeout_seconds=min(
                                request_timeout_seconds,
                                remaining_budget,
                            ),
                            clock=clock,
                        )
                        sina_res = _lane_result_from_outcome(
                            phase2["sina_statements"].value,
                            phase2["sina_statements"].error,
                            phase2["sina_statements"].timed_out,
                            phase2["sina_statements"].duration_ms,
                        )
            current_lanes = {
                "cninfo_disclosures": cninfo_res,
                "sina_statements": sina_res,
                "eastmoney_dividends": action_res,
            }
        else:
            outcomes = run_lanes_with_deadline(
                {
                    "cninfo_disclosures": _run_cninfo,
                    "sina_statements": _run_sina,
                    "eastmoney_dividends": _run_actions,
                },
                deadline_seconds=per_symbol_timeout_seconds,
                request_timeout_seconds=request_timeout_seconds,
                clock=clock,
            )
            current_lanes = {
                lane_name: _lane_result_from_outcome(
                    outcomes[lane_name].value,
                    outcomes[lane_name].error,
                    outcomes[lane_name].timed_out,
                    outcomes[lane_name].duration_ms,
                )
                for lane_name in _LANE_ORDER
            }

        for lane_name, result in current_lanes.items():
            lane_results[lane_name][symbol] = result
            if result.mode == "provider_timeout":
                timed_out_receipts.append(
                    {
                        "symbol": symbol,
                        "lane": lane_name,
                        "status": "provider_timeout",
                        "duration_ms": result.duration_ms,
                        "error": result.error,
                    }
                )

        cninfo = current_lanes["cninfo_disclosures"]
        sina = current_lanes["sina_statements"]
        fundamental_modes[symbol] = _fundamental_mode(cninfo, sina)
        if cninfo.error or sina.error:
            failures = [
                f"{name}: {result.error}"
                for name, result in (
                    ("cninfo_disclosures", cninfo),
                    ("sina_statements", sina),
                )
                if result.error
            ]
            fundamental_status = (
                "provider_timeout"
                if "provider_timeout" in {cninfo.mode, sina.mode}
                else "provider_missing"
            )
            fundamentals[symbol] = SymbolPopulation(
                symbol,
                fundamental_status,
                [],
                ["akshare_sina_financial_report_cninfo_time"],
                "; ".join(failures),
            )
        else:
            try:
                if cninfo.frames is None or sina.frames is None:
                    raise ValueError("successful fundamental lanes require frames")
                source_retrieved_at = _latest_retrieved_at(
                    cninfo.retrieved_at,
                    sina.retrieved_at,
                )
                disclosures = cninfo_period_disclosures(cninfo.frames["disclosures"])
                events = []
                for statement in STATEMENTS:
                    events.extend(
                        sina_statement_to_events(
                            sina.frames[STATEMENT_CACHE_NAMES[statement]],
                            disclosures=disclosures,
                            symbol=symbol,
                            exchange=exchange,
                            statement=statement,
                            field_map=field_map,
                            retrieved_at=source_retrieved_at,
                        )
                    )
                unique = {event.event_id: event for event in events}
                ordered = _filter_fundamental_events_pit(
                    sorted(unique.values(), key=lambda event: event.event_id),
                    cutoff_date,
                )
                fundamentals[symbol] = SymbolPopulation(
                    symbol,
                    "ready" if ordered else "partial",
                    ordered,
                    ["akshare_sina_financial_report_cninfo_time"],
                )
            except Exception as exc:
                fundamental_modes[symbol] = "source_transform_failed"
                fundamentals[symbol] = SymbolPopulation(
                    symbol,
                    "provider_missing",
                    [],
                    ["akshare_sina_financial_report_cninfo_time"],
                    _error(exc),
                )

        action = current_lanes["eastmoney_dividends"]
        action_modes[symbol] = action.mode
        if action.error:
            action_status = (
                "provider_timeout"
                if action.mode == "provider_timeout"
                else "provider_missing"
            )
            actions[symbol] = SymbolPopulation(
                symbol,
                action_status,
                [],
                ["akshare_eastmoney_dividend"],
                action.error,
            )
        else:
            try:
                if action.frames is None or action.retrieved_at is None:
                    raise ValueError("successful dividend lane requires frames")
                action_events = _filter_action_events_pit(
                    eastmoney_dividend_to_events(
                        action.frames["dividends"],
                        symbol=symbol,
                        exchange=exchange,
                        retrieved_at=action.retrieved_at,
                    ),
                    cutoff_date,
                )
                actions[symbol] = SymbolPopulation(
                    symbol,
                    "ready" if action_events else "no_event_observed",
                    action_events,
                    ["akshare_eastmoney_dividend"],
                )
            except Exception as exc:
                action_modes[symbol] = "source_transform_failed"
                actions[symbol] = SymbolPopulation(
                    symbol,
                    "provider_missing",
                    [],
                    ["akshare_eastmoney_dividend"],
                    _error(exc),
                )

        _emit_progress(
            progress,
            symbol=symbol,
            symbol_index=symbol_index,
            symbol_count=len(selected_symbols),
            duration_ms=_duration_ms(symbol_started_at, clock),
            lanes=current_lanes,
            fundamental_status=fundamentals[symbol].status,
            action_status=actions[symbol].status,
        )

    lane_summaries = {
        name: _lane_summary(lane_results[name]) for name in _LANE_ORDER
    }
    cache_reuse_summary = {
        "exact_hits": sum(
            summary["exact_cutoff_reuse_count"]
            + summary["legacy_exact_cutoff_reuse_count"]
            for summary in lane_summaries.values()
        ),
        "delta_hits": sum(
            summary["delta_hit_count"] for summary in lane_summaries.values()
        ),
        "full_fetches": sum(
            summary["source_fetch_count"] for summary in lane_summaries.values()
        ),
        "timeouts": sum(
            summary["provider_timeout_count"] for summary in lane_summaries.values()
        ),
        "failures": sum(
            summary["source_fetch_failed_count"] for summary in lane_summaries.values()
        ),
        "sina_calls_skipped_no_new_disclosure": lane_summaries["sina_statements"][
            "delta_reused_no_new_disclosure_count"
        ],
    }
    source_reuse = {
        "schema_version": "2.0",
        "identity_policy": (
            "market_symbol_exchange_start_cutoff_provider_with_append_only_delta"
            if allow_delta_cache
            else "market_symbol_exchange_start_exact_cutoff_provider"
        ),
        "expected_symbol_count": len(selected_symbols),
        "execution": {
            "symbol_order": "selected_pool_order",
            "cross_symbol_concurrency": 1,
            "provider_lane_count": 3,
            "max_concurrency_per_provider": 1,
            "elapsed_ms": _duration_ms(run_started_at, clock),
        },
        "timeout_policy": {
            "per_symbol_timeout_seconds": float(per_symbol_timeout_seconds),
            "request_timeout_seconds": float(request_timeout_seconds),
        },
        "timed_out_symbols": timed_out_receipts,
        "cache_reuse_summary": cache_reuse_summary,
        "fundamentals": _aggregate_summary(fundamental_modes),
        "corporate_actions": _aggregate_summary(action_modes),
        "provider_lanes": lane_summaries,
        "cached_retrieved_at_is_preserved": True,
        "research_only": True,
        "trade_ready": False,
    }
    return CnEventSourcePopulation(
        fundamentals=fundamentals,
        corporate_actions=actions,
        source_reuse=source_reuse,
    )
