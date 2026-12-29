"""Resolve the latest complete provider session available for formal refresh."""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Mapping
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from scripts.data.refresh_selected_pool_prices_v2 import (
    _terminal_listing_entries,
    build_hardened_router,
)
from src.data.router import MarketDataRouter, RouterResponse
from src.governance.active_strategy_catalog import load_active_strategy_catalog
from src.research.market_session_clock import completed_market_date

BENCHMARKS = {"us": "QQQ", "cn": "000300"}
# Strategy pools whose members must be complete before the market cutoff is
# blessed: the benchmark-only probe over-promised when members lagged the
# benchmark (vendor EOD delays), melting the whole market build. Symbols are
# derived from pool files, never hand-listed here.
STRATEGY_POOL_PATHS = {"cn": "configs/pools/cn_all_weather_alpha_rotation_v1.yaml"}
SELECTED_UNIVERSE_PATHS = {
    "us": "configs/research_universes/us_selected_equities_v2.yaml",
}
PROBE_DELAY_SECONDS = 1.0
# Vendor EOD endpoints answer intermittently. A single transient failure must
# not block a whole market, so each symbol is probed a bounded number of times
# with linear backoff before it is recorded as failed.
PROBE_ATTEMPTS = 3
PROBE_RETRY_DELAY_SECONDS = 4.0


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def _write_github_output(path: Path | None, values: dict[str, str]) -> None:
    if path is None:
        return
    with path.open("a", encoding="utf-8") as stream:
        for key, value in values.items():
            stream.write(f"{key}={value}\n")


def _previous_completed(market: str, cutoff: str) -> str:
    requested = (date.fromisoformat(cutoff) - timedelta(days=1)).isoformat()
    return completed_market_date(market, requested)


def _strategy_probe_symbols(root: Path, market_key: str) -> list[str]:
    """Derive strategy-critical symbols that gate the market cutoff."""
    symbols: list[str] = []
    relative = STRATEGY_POOL_PATHS.get(market_key)
    if relative:
        pool = yaml.safe_load((root / relative).read_text(encoding="utf-8"))
        for entry in pool.get("symbols", []):
            symbol = entry.get("symbol") if isinstance(entry, dict) else entry
            if str(symbol or "").strip():
                symbols.append(str(symbol).strip().upper())
        references = pool.get("references", {})
        if isinstance(references, dict):
            for key, entry in references.items():
                if not isinstance(entry, Mapping):
                    continue
                role = str(entry.get("role") or "")
                if "benchmark" in role.lower():
                    continue
                symbol = entry.get("symbol") or entry.get("provider_symbol") or key
                if str(symbol or "").strip():
                    symbols.append(
                        str(symbol).strip().upper().lstrip("^").split(".", 1)[0]
                    )
    universe_relative = SELECTED_UNIVERSE_PATHS.get(market_key)
    if universe_relative:
        universe = yaml.safe_load((root / universe_relative).read_text(encoding="utf-8"))
        for value in universe.get("symbols", []):
            if str(value or "").strip():
                symbols.append(str(value).strip().upper())
    return sorted(set(symbols))


def _normalize_probe_symbol(value: object) -> str:
    text = str(value or "").strip().upper()
    if not text:
        return ""
    return text.lstrip("^").split(".", 1)[0]


def _load_yaml_mapping(path: Path) -> Mapping[str, Any]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, Mapping):
        raise ValueError(f"expected mapping YAML in {path}")
    return loaded


def _qqq_rotation_contract_symbols(root: Path, contract_path: Path) -> list[str]:
    """Derive qqq_rotation required probe symbols from its governed model contract."""

    contract = _load_yaml_mapping(contract_path)
    baseline = contract.get("current_research_baseline")
    if not isinstance(baseline, Mapping):
        raise ValueError(f"qqq_rotation contract missing current_research_baseline: {contract_path}")

    symbols: list[str] = []
    slow_bear = baseline.get("slow_bear_defense")
    if isinstance(slow_bear, Mapping):
        allocation = slow_bear.get("allocation")
        if isinstance(allocation, Mapping):
            for key in allocation:
                normalized = _normalize_probe_symbol(key)
                if normalized:
                    symbols.append(normalized)

    state_engine = baseline.get("formal_state_engine")
    if isinstance(state_engine, Mapping) and state_engine.get("contract"):
        engine_path = root / str(state_engine["contract"])
        engine = _load_yaml_mapping(engine_path)
        boundaries = engine.get("boundaries")
        if isinstance(boundaries, Mapping):
            price_sym = _normalize_probe_symbol(boundaries.get("price_signal_symbol"))
            if price_sym:
                symbols.append(price_sym)
            vix_sym = _normalize_probe_symbol(boundaries.get("vix_symbol"))
            if vix_sym:
                symbols.append(vix_sym)
            vxn_sym = str(boundaries.get("vxn_symbol") or "").strip().upper()
            if vxn_sym:
                symbols.append(vxn_sym)
            tradable = boundaries.get("tradable_symbols")
            if isinstance(tradable, list):
                for item in tradable:
                    normalized = _normalize_probe_symbol(item)
                    if normalized:
                        symbols.append(normalized)
    return sorted(set(symbols))


def _us_ranker_contract_symbols(root: Path, contract_path: Path) -> list[str]:
    """Derive us_x1_3 required probe symbols from its governed model contract."""

    contract = _load_yaml_mapping(contract_path)
    symbols: list[str] = []
    benchmark = _normalize_probe_symbol(contract.get("benchmark"))
    if benchmark:
        symbols.append(benchmark)
    universe = contract.get("universe")
    if isinstance(universe, Mapping) and universe.get("source"):
        universe_path = root / str(universe["source"])
        universe_payload = _load_yaml_mapping(universe_path)
        for item in universe_payload.get("symbols", []):
            normalized = str(item or "").strip().upper()
            if normalized:
                symbols.append(normalized)
    return sorted(set(symbols))


def _strategy_scope_specs(root: Path, market_key: str) -> dict[str, dict[str, Any]]:
    """Return contract-derived per-strategy probe scopes for one market."""

    if market_key != "us":
        return {}
    registry_path = root / "configs/strategies/registry.json"
    if not registry_path.is_file():
        return {}
    active = load_active_strategy_catalog(registry_path)
    specs: dict[str, dict[str, Any]] = {}
    for strategy in active.strategies:
        if strategy.market != market_key:
            continue
        contract_path = root / strategy.model_contract
        if not contract_path.is_file():
            continue
        if strategy.strategy_id == "qqq_rotation":
            symbols = _qqq_rotation_contract_symbols(root, contract_path)
            if strategy.benchmark_id:
                symbols = sorted(set(symbols) | {_normalize_probe_symbol(strategy.benchmark_id)})
            specs["qqq_rotation"] = {
                "strategy_id": strategy.strategy_id,
                "model_version_id": strategy.model_version_id,
                "contract": strategy.model_contract,
                "symbols": symbols,
            }
        elif strategy.model_version_id == "us_x1_3":
            symbols = _us_ranker_contract_symbols(root, contract_path)
            specs["us_x1_3"] = {
                "strategy_id": strategy.strategy_id,
                "model_version_id": strategy.model_version_id,
                "contract": strategy.model_contract,
                "symbols": symbols,
            }
    return specs


def _evaluate_strategy_cutoff(
    *,
    market_key: str,
    requested: str,
    published_raw: str,
    spec: Mapping[str, Any],
    watermarks_cache: Mapping[str, str | None],
    terminals: set[str],
) -> dict[str, Any]:
    """Compute scoped readiness for one strategy without leaking unrelated symbols."""

    raw_symbols = [str(sym).strip().upper() for sym in spec.get("symbols", []) if str(sym).strip()]
    terminal_excluded = sorted(set(raw_symbols) & terminals)
    active_symbols = sorted(sym for sym in set(raw_symbols) if sym not in terminals)
    scoped_watermarks = {sym: watermarks_cache.get(sym) for sym in active_symbols}
    failed_symbols = sorted(
        sym
        for sym, mark in scoped_watermarks.items()
        if mark is None or (published_raw and mark < published_raw)
    )
    lagging_symbols = [
        f"{sym}@{mark if mark is not None else 'missing'}"
        for sym, mark in sorted(scoped_watermarks.items())
        if mark is None or str(mark) < requested
    ]
    base_entry: dict[str, Any] = {
        "strategy_id": str(spec["strategy_id"]),
        "model_version_id": str(spec["model_version_id"]),
        "contract": str(spec["contract"]),
        "required_symbols": active_symbols,
        "terminal_excluded_symbols": terminal_excluded,
        "watermarks": scoped_watermarks,
        "failed_symbols": failed_symbols,
        "lagging_symbols": lagging_symbols,
    }
    if failed_symbols:
        return {
            **base_entry,
            "status": "blocked",
            "effective_cutoff": None,
            "effective_seed_cutoff": None,
            "blocker": "strategy provider fetch failed: " + ", ".join(failed_symbols),
        }
    valid_marks = [str(mark) for mark in scoped_watermarks.values() if mark is not None]
    if not valid_marks:
        return {
            **base_entry,
            "status": "blocked",
            "effective_cutoff": None,
            "effective_seed_cutoff": None,
            "blocker": "strategy has no probed watermarks",
        }
    strat_floor = min(valid_marks)
    strat_effective = min(strat_floor, requested)
    if strat_effective == requested:
        return {
            **base_entry,
            "status": "ready",
            "effective_cutoff": requested,
            "effective_seed_cutoff": _previous_completed(market_key, requested),
            "blocker": None,
        }
    return {
        **base_entry,
        "status": "blocked",
        "effective_cutoff": strat_effective,
        "effective_seed_cutoff": _previous_completed(market_key, strat_effective),
        "blocker": "required strategy symbols lag requested cutoff: " + ", ".join(lagging_symbols),
    }


def _fetch_with_retries(
    data_router: MarketDataRouter,
    *,
    market_key: str,
    symbol: str,
    start: str,
    end: str,
) -> "RouterResponse":
    """Fetch one symbol, retrying transient vendor failures with linear backoff."""

    response: RouterResponse | None = None
    for attempt in range(PROBE_ATTEMPTS):
        response = data_router.fetch_daily_bars(
            symbol=symbol, market=market_key, start=start, end=end, validate=True,
            prefer_complete_end=True,
        )
        if response.ok and response.result is not None:
            return response
        if attempt + 1 < PROBE_ATTEMPTS:
            time.sleep(PROBE_RETRY_DELAY_SECONDS * (attempt + 1))
    assert response is not None
    return response


def _probe_watermark(
    data_router: MarketDataRouter,
    *,
    market_key: str,
    symbol: str,
    start: str,
    end: str,
) -> str | None:
    response = _fetch_with_retries(
        data_router, market_key=market_key, symbol=symbol, start=start, end=end
    )
    if not response.ok or response.result is None:
        return None
    dates = pd.to_datetime(response.result.df.get("date"), errors="coerce").dropna()
    dates = dates.loc[dates <= pd.Timestamp(end)]
    if dates.empty:
        return None
    return pd.Timestamp(dates.max()).tz_localize(None).date().isoformat()


def resolve_formal_provider_cutoff(
    *,
    market: str,
    requested_cutoff: str,
    seed_cutoff: str,
    published_cutoff: str | None = None,
    router: MarketDataRouter | None = None,
) -> dict[str, Any]:
    market_key = str(market).strip().lower()
    if market_key not in BENCHMARKS:
        raise ValueError(f"unsupported market: {market}")
    requested = date.fromisoformat(str(requested_cutoff)).isoformat()
    seed = date.fromisoformat(str(seed_cutoff)).isoformat()
    if seed > requested:
        raise ValueError("seed cutoff cannot exceed requested cutoff")

    benchmark = BENCHMARKS[market_key]
    repository_root = Path(__file__).resolve().parents[2]
    strategy_specs = _strategy_scope_specs(repository_root, market_key)
    terminals = set(_terminal_listing_entries(market_key, requested))
    base = {
        "schema_version": "1.2",
        "evidence_type": "formal_provider_readiness_v1",
        "market": market_key,
        "benchmark": benchmark,
        "requested_cutoff": requested,
        "seed_cutoff": seed,
        "attempts": [],
        "research_only": True,
        "trade_ready": False,
    }

    def _uniform_scopes(
        blocker_reason: str | None, effective_seed: str | None = None
    ) -> dict[str, dict[str, Any]]:
        return {
            scope_key: {
                "strategy_id": str(spec["strategy_id"]),
                "model_version_id": str(spec["model_version_id"]),
                "contract": str(spec["contract"]),
                "required_symbols": sorted(
                    sym for sym in set(spec["symbols"]) if sym not in terminals
                ),
                "terminal_excluded_symbols": sorted(set(spec["symbols"]) & terminals),
                "watermarks": {},
                "failed_symbols": [],
                "lagging_symbols": [],
                "status": "blocked" if blocker_reason else "ready",
                "effective_cutoff": None if blocker_reason else requested,
                "effective_seed_cutoff": effective_seed,
                "blocker": blocker_reason,
            }
            for scope_key, spec in sorted(strategy_specs.items())
        }

    # The governed catalog already published this session, which validated member
    # coverage when it was sealed. Reuse it without any network probe: this keeps
    # push-triggered refreshes free of vendor availability risk.
    published_raw = str(published_cutoff or "").strip()
    coverage_floor = seed
    if published_raw:
        published = date.fromisoformat(published_raw).isoformat()
        if published >= requested:
            effective_seed = _previous_completed(market_key, requested)
            return {
                **base,
                "status": "current" if published == requested else "delayed",
                "observed_cutoff": published,
                "published_cutoff": published,
                "watermark_source": "published_catalog",
                "member_watermarks": {},
                "lagging_symbols": [],
                "terminal_excluded_symbols": [],
                "strategy_cutoffs": _uniform_scopes(None, effective_seed),
                "effective_cutoff": requested,
                "effective_seed_cutoff": effective_seed,
                "blocker": None,
            }
        # Legacy callers may still pass a holiday seed. Require coverage back
        # to the last sealed session when it predates the proposed seed.
        coverage_floor = min(seed, published)

    base["probe_start"] = coverage_floor

    data_router = router or build_hardened_router(market_key)
    response = _fetch_with_retries(
        data_router, market_key=market_key, symbol=benchmark, start=coverage_floor, end=requested
    )
    base["attempts"] = [attempt.to_dict() for attempt in response.attempts]
    if not response.ok or response.result is None:
        reason = "benchmark provider fetch failed"
        return {
            **base,
            "status": "blocked",
            "strategy_cutoffs": _uniform_scopes(reason),
            "effective_cutoff": None,
            "effective_seed_cutoff": None,
            "blocker": reason,
        }

    dates = pd.to_datetime(response.result.df.get("date"), errors="coerce").dropna()
    dates = dates.loc[dates <= pd.Timestamp(requested)]
    if dates.empty:
        reason = "benchmark provider returned no complete session"
        return {
            **base,
            "status": "blocked",
            "strategy_cutoffs": _uniform_scopes(reason),
            "effective_cutoff": None,
            "effective_seed_cutoff": None,
            "blocker": reason,
        }
    observed = pd.Timestamp(dates.max()).tz_localize(None).date().isoformat()
    if observed < coverage_floor or (published_raw and observed < published_raw):
        reason = "provider complete-session watermark regressed behind governed seed"
        return {
            **base,
            "status": "blocked",
            "observed_cutoff": observed,
            "strategy_cutoffs": _uniform_scopes(reason),
            "effective_cutoff": None,
            "effective_seed_cutoff": None,
            "blocker": reason,
        }

    # A shared benchmark can bound every active US strategy at the exact
    # already-sealed session. This says nothing about individual equity dates.
    # Retain the published cutoff and let the usual cache verification run.
    if (
        market_key == "us"
        and observed == published_raw < requested
        and published_raw == seed == _previous_completed(market_key, requested)
        and benchmark not in terminals
        and strategy_specs
        and all(benchmark in spec["symbols"] for spec in strategy_specs.values())
    ):
        lag = f"{benchmark}@{observed}"
        scopes = _uniform_scopes(f"required strategy benchmark lags requested cutoff: {lag}")
        effective_seed = _previous_completed(market_key, observed)
        for scope in scopes.values():
            scope.update(
                watermarks={benchmark: observed},
                lagging_symbols=[lag],
                effective_cutoff=observed,
                effective_seed_cutoff=effective_seed,
            )
        return {
            **base,
            "status": "delayed",
            "observed_cutoff": observed,
            "published_cutoff": published_raw,
            "watermark_source": "published_catalog",
            "member_probes_skipped": True,
            "member_watermarks": {},
            "lagging_symbols": [
                {"symbol": benchmark, "watermark": observed, "requested": requested}
            ],
            "terminal_excluded_symbols": sorted(
                set(_strategy_probe_symbols(repository_root, market_key)) & terminals
            ),
            "strategy_cutoffs": scopes,
            "effective_cutoff": observed,
            "effective_seed_cutoff": effective_seed,
            "blocker": None,
        }

    # Strategy-critical members gate the cutoff: blessing a session the
    # strategies cannot consume melts the market build downstream. The
    # watermark read is vendor-independent (dates only), so fallback vendors
    # stay representative even when their adjustment differs. Both markets
    # gate on their full member set: CN through its strategy pool, US through
    # the selected 87-name universe. Per-strategy scoped cutoffs are computed
    # from the same memoized probe pass so an unrelated lagging equity never
    # blocks a self-contained strategy (e.g. qqq_rotation).
    probe_symbols = [
        symbol
        for symbol in _strategy_probe_symbols(repository_root, market_key)
        if symbol != benchmark
    ]
    # Lifecycle-declared terminals (delisted/taken-private) carry governed
    # retained history and need no fresh vendor session: probing them would
    # block every run forever after delisting.
    terminal_excluded = sorted(set(probe_symbols) & terminals)
    probe_symbols = [symbol for symbol in probe_symbols if symbol not in terminals]

    # Short-lived in-process probe memoization: every unique symbol across the
    # benchmark, market pool, and strategy contracts is probed at most once.
    watermarks_cache: dict[str, str | None] = {benchmark: observed}

    def _get_or_probe(sym: str) -> str | None:
        if sym in watermarks_cache:
            return watermarks_cache[sym]
        mark = _probe_watermark(
            data_router,
            market_key=market_key,
            symbol=sym,
            start=coverage_floor,
            end=requested,
        )
        watermarks_cache[sym] = mark
        time.sleep(PROBE_DELAY_SECONDS)
        return mark

    # Probe strategy-specific symbols (e.g., QQQI, SGOV, TQQQ, VIX for
    # qqq_rotation) alongside the market pool members.
    extra_strategy_symbols = sorted(
        {
            sym
            for spec in strategy_specs.values()
            for sym in spec["symbols"]
            if sym != benchmark and sym not in terminals and sym not in set(probe_symbols)
        }
    )
    for symbol in extra_strategy_symbols:
        _get_or_probe(symbol)

    # CN uses a single market floor. When one required member caps it at
    # the already sealed prior session, more reads cannot make this request
    # current. Never use this shortcut for a backfill or a scoped strategy.
    can_retain = (
        market_key == "cn"
        and not strategy_specs
        and observed >= published_raw
        and published_raw == seed < requested
        and seed == _previous_completed(market_key, requested)
    )
    watermarks: dict[str, str | None] = {}
    skipped: list[str] = []
    for index, symbol in enumerate(probe_symbols):
        mark = watermarks[symbol] = _get_or_probe(symbol)
        if mark is None or mark < seed:
            can_retain = False
        if can_retain and mark == seed:
            skipped = probe_symbols[index + 1 :]
            break

    strategy_cutoffs = {
        scope_key: _evaluate_strategy_cutoff(
            market_key=market_key,
            requested=requested,
            published_raw=published_raw,
            spec=spec,
            watermarks_cache=watermarks_cache,
            terminals=terminals,
        )
        for scope_key, spec in sorted(strategy_specs.items())
    }

    failed = sorted(
        symbol for symbol, mark in watermarks.items()
        if mark is None or (published_raw and mark < published_raw)
    )
    if failed:
        any_strategy_ready = any(
            entry.get("status") == "ready" for entry in strategy_cutoffs.values()
        )
        if market_key == "us" and published_raw and any_strategy_ready:
            published_iso = date.fromisoformat(published_raw).isoformat()
            lagging_with_failed = [
                {
                    "symbol": symbol,
                    "watermark": (
                        str(watermarks[symbol])
                        if watermarks[symbol] is not None
                        else "missing"
                    ),
                    "requested": requested,
                }
                for symbol in sorted(watermarks)
                if watermarks[symbol] is None or str(watermarks[symbol]) < requested
            ]
            return {
                **base,
                "status": "delayed",
                "observed_cutoff": observed,
                "published_cutoff": published_iso,
                "member_watermarks": watermarks,
                "failed_symbols": failed,
                "lagging_symbols": lagging_with_failed,
                "terminal_excluded_symbols": terminal_excluded,
                "strategy_cutoffs": strategy_cutoffs,
                "effective_cutoff": published_iso,
                "effective_seed_cutoff": _previous_completed(market_key, published_iso),
                "blocker": "strategy-critical provider fetch failed: " + ", ".join(failed),
            }
        return {
            **base,
            "status": "blocked",
            "observed_cutoff": observed,
            "member_watermarks": watermarks,
            "failed_symbols": failed,
            "terminal_excluded_symbols": terminal_excluded,
            "strategy_cutoffs": strategy_cutoffs,
            "effective_cutoff": None,
            "effective_seed_cutoff": None,
            "blocker": "strategy-critical provider fetch failed: " + ", ".join(failed),
        }
    member_floor = min([observed] + [str(mark) for mark in watermarks.values() if mark])
    effective = min(member_floor, requested)
    if skipped:
        base.update(
            published_cutoff=published_raw,
            watermark_source="published_catalog",
            member_probes_skipped=True,
            unprobed_symbols=skipped,
        )
    lagging = [
        {"symbol": symbol, "watermark": str(mark), "requested": requested}
        for symbol, mark in sorted(watermarks.items())
        if mark is not None and str(mark) < requested
    ]
    return {
        **base,
        "status": "current" if effective == requested else "delayed",
        "observed_cutoff": observed,
        "member_watermarks": watermarks,
        "lagging_symbols": lagging,
        "terminal_excluded_symbols": terminal_excluded,
        "strategy_cutoffs": strategy_cutoffs,
        "effective_cutoff": effective,
        "effective_seed_cutoff": _previous_completed(market_key, effective),
        "blocker": None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market", choices=("us", "cn"), required=True)
    parser.add_argument("--requested-cutoff", required=True)
    parser.add_argument("--seed-cutoff", required=True)
    parser.add_argument(
        "--published-cutoff",
        default="",
        help=(
            "Governed catalog cutoff for the market. When it already covers the "
            "requested session, readiness is reused without any network probe."
        ),
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--github-output", type=Path)
    args = parser.parse_args()

    payload = resolve_formal_provider_cutoff(
        market=args.market,
        requested_cutoff=args.requested_cutoff,
        seed_cutoff=args.seed_cutoff,
        published_cutoff=args.published_cutoff,
    )
    _write_json(args.output, payload)
    strategy_cutoffs_json = json.dumps(
        payload.get("strategy_cutoffs", {}),
        sort_keys=True,
        separators=(",", ":"),
    )
    if payload["status"] == "blocked":
        _write_github_output(
            args.github_output,
            {
                "provider_status": str(payload["status"]),
                "effective_cutoff": "",
                "effective_seed_cutoff": "",
                "lagging_members": "",
                "strategy_cutoffs_json": strategy_cutoffs_json,
            },
        )
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 1
    lagging_members = ", ".join(
        f"{row['symbol']}@{row['watermark']}" for row in payload["lagging_symbols"]
    )
    _write_github_output(
        args.github_output,
        {
            "provider_status": str(payload["status"]),
            "effective_cutoff": str(payload["effective_cutoff"]),
            "effective_seed_cutoff": str(payload["effective_seed_cutoff"]),
            "lagging_members": lagging_members,
            "strategy_cutoffs_json": strategy_cutoffs_json,
        },
    )
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
