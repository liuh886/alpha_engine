"""Run selected-pool refresh with source-aware provider governance.

This wrapper preserves the atomic refresh implementation from v1 while adding
credential-aware providers, upstream-family lineage and promotion gates.
HTTP-level retries stay inside each provider adapter; ``max_rounds`` bounds
symbol-level fallback without leaking failure state across the selected pool.
Provider-normalization rules, including bounded adjusted-OHLC reconciliation,
are part of this same selected-pool evidence contract.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

import yaml

from scripts.data.refresh_selected_pool_prices import (
    BENCHMARKS,
    REGISTRY,
    _load_pool,
    refresh_selected_pool_prices,
)
from src.data.adapters.akshare_adapter import AkShareAdapter
from src.data.adapters.akshare_sina_adapter import AkShareSinaAdapter
from src.data.adapters.akshare_sina_fund_adapter import AkShareSinaFundAdapter
from src.data.adapters.alpaca_adapter import AlpacaAdapter
from src.data.adapters.baostock_adapter import BaoStockAdapter
from src.data.adapters.base import MarketDataAdapter
from src.data.adapters.cboe_vix_adapter import CboeVixAdapter
from src.data.adapters.efinance_adapter import EFinanceAdapter
from src.data.adapters.stooq_adapter import StooqAdapter
from src.data.adapters.tushare_adapter import TushareAdapter
from src.data.adapters.tencent_fqkline_adapter import TencentQfqHistoryAdapter
from src.data.adapters.yfinance_adapter import YFinanceAdapter
from src.data.auxiliary_scope import (
    OPTIONAL_REFERENCE_AUXILIARIES as GOVERNED_OPTIONAL_REFERENCE_AUXILIARIES,
)
from src.data.auxiliary_scope import (
    REQUIRED_FORMAL_AUXILIARIES as GOVERNED_REQUIRED_FORMAL_AUXILIARIES,
)
from src.data.provider_catalog import (
    independent_provider_names,
    provider_manifest_entry,
)
from src.data.router import MarketDataRouter
from src.data.selected_pool_price_publication import (
    MANIFEST_RELATIVE_PATH,
    PUBLICATION_MANIFEST_NAME,
    write_selected_pool_price_publication_manifest,
)

FORMAL_MARKET_AUXILIARIES: dict[str, tuple[str, ...]] = GOVERNED_REQUIRED_FORMAL_AUXILIARIES
OPTIONAL_REFERENCE_AUXILIARIES: dict[str, tuple[str, ...]] = (
    GOVERNED_OPTIONAL_REFERENCE_AUXILIARIES
)
_FORMAL_AUXILIARY_FETCH_ACTIONS = {
    "fetched_full_refresh",
    "fetched_incremental_update",
    "fetched_replacement",
}
COMPARISON_REFERENCE_AUXILIARIES: dict[str, tuple[str, ...]] = {
    "us": ("CGDV",),
    "cn": (),
}

REPO_ROOT = Path(__file__).resolve().parents[2]
LIFECYCLE_REGISTRY_PATH = REPO_ROOT / "configs/data_quality/symbol_identity_and_lifecycle_v1.yaml"


def _terminal_listing_entries(
    market: str,
    cutoff: str,
    *,
    registry_path: str | Path = LIFECYCLE_REGISTRY_PATH,
) -> dict[str, dict[str, Any]]:
    """Return declared terminal listings for the selected pool cutoff."""

    market_key = str(market or "").strip().lower()
    cutoff_key = str(cutoff or "").strip()
    if not market_key or not cutoff_key:
        return {}
    spec = Path(registry_path)
    if not spec.exists():
        return {}
    payload = yaml.safe_load(spec.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        return {}
    rules = payload.get("rules")
    if not isinstance(rules, dict):
        return {}
    entries = rules.get("terminal_listings")
    if not isinstance(entries, dict):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for raw_symbol, entry in entries.items():
        if not isinstance(entry, dict):
            continue
        if str(entry.get("market", "")).strip().lower() != market_key:
            continue
        if (
            str(entry.get("active_universe_after_terminal_date_allowed", ""))
            .strip()
            .lower()
            == "true"
        ):
            continue
        terminal_date = str(entry.get("terminal_date") or "").strip()
        if not terminal_date or terminal_date > cutoff_key:
            continue
        symbol = str(raw_symbol).strip().upper()
        if symbol:
            result[symbol] = entry
    return result



def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def build_hardened_router(market: str) -> MarketDataRouter:
    market_key = str(market or "").strip().lower()
    adapters: list[MarketDataAdapter] = []
    providers: list[str] = []
    if market_key == "cn":        # The formal CN provider contract is QFQ-adjusted bars: the accepted
        # frozen baselines (e.g. CN_27 V1.3 source_ohlcv) were materialized from
        # tencent_qfq_history, and extend_bars refuses (rtol 1e-6) to splice raw
        # eastmoney bars onto adjusted history. Tencent therefore leads so the
        # provider reproduces frozen semantics; every later vendor is an
        # availability fallback whose raw bars fail closed at the restatement
        # gate instead of silently mixing adjustments.
        adapters.append(TencentQfqHistoryAdapter())
        providers.append("tencent_qfq_history")
        token = os.getenv("TUSHARE_TOKEN", "").strip()
        if token:
            adapters.append(TushareAdapter(token=token))
            providers.append("tushare")
        adapters.extend(
            [
                AkShareSinaAdapter(),
                AkShareAdapter(),
                BaoStockAdapter(),
                EFinanceAdapter(),
                YFinanceAdapter(),
                # The Sina ETF/fund transport is an explicit last resort. It runs
                # only after the Eastmoney fund endpoint (akshare) exhausts its
                # bounded transport retry AND after the governed Yahoo
                # formal-auxiliary fallback. Keeping it last preserves the
                # existing Yahoo fallback authorization, which requires every
                # preferred provider ahead of Yahoo to fail. It rejects non-ETF
                # symbols without a network call, normalizes Sina shares to the
                # governed CN ETF lot basis, and the refresh fails closed if the
                # sealed overlap does not reproduce the governed lots at 100:1.
                AkShareSinaFundAdapter(),
            ]
        )
        providers.extend(
            [
                "akshare_sina",
                "akshare",
                "baostock",
                "efinance",
                "yfinance",
                "akshare_sina_fund",
            ]
        )
    elif market_key == "us":
        # The selected US pool is bulk research evidence. The credentialed
        # Tiingo quota is intentionally reserved for the separate governed
        # QQQ/QQQI/TQQQ executable-ETF reference bundle, where professional
        # dual-source reconciliation is a hard contract.
        #
        # Independent US EOD fallback: optional credentialed Alpaca SIP (when
        # both APCA_API_KEY_ID and APCA_API_SECRET_KEY are set) followed by
        # free zero-key Stooq daily CSV so transient single-symbol Yahoo
        # glitches do not stall daily refreshes or cutoff probes.
        #
        # VIX is pinned to the governed CBOE public history source. Yahoo is
        # never tried for VIX: its adjusted OHLC envelope failed the governed
        # check, and no volatility ETF may substitute for the index.
        # SPX (^GSPC) is pinned to Yahoo since equity fallback endpoints do not
        # serve the S&P 500 index.
        adapters.append(YFinanceAdapter())
        providers.append("yfinance")
        alpaca_key = os.getenv("APCA_API_KEY_ID", "").strip()
        alpaca_secret = os.getenv("APCA_API_SECRET_KEY", "").strip()
        if alpaca_key and alpaca_secret:
            adapters.append(
                AlpacaAdapter(key_id=alpaca_key, secret_key=alpaca_secret, feed="sip")
            )
            providers.append("alpaca_sip")
        adapters.append(StooqAdapter())
        providers.append("stooq")
        adapters.append(CboeVixAdapter())
    else:
        raise ValueError(f"unsupported market: {market}")
    policy: dict[str, list[str]] = {market_key: providers}
    if market_key == "us":
        policy["us:VIX"] = ["cboe_public"]
        policy["us:SPX"] = ["yfinance"]
        policy["us:^VXN"] = ["yfinance"]
    try:
        from src.governance.auxiliary_derivation import (
            strategy_symbol_vendor_overrides,
        )

        for symbol, preferred in strategy_symbol_vendor_overrides().get(
            market_key, {}
        ).items():
            chain = [preferred] + [name for name in providers if name != preferred]
            policy[f"{market_key}:{symbol}"] = chain
    except (ImportError, ValueError, OSError):
        # No sealed vendor provenance (or unreadable): market-wide order
        # stands. Unit-test trees without the evidence file hit this path.
        pass
    if market_key == "cn":
        # Yahoo-only selected-pool evidence is quarantined at publication.
        # Exclude it before readiness probing too; a newer inadmissible source
        # must not advance the market cutoff past valid domestic observations.
        registry = yaml.safe_load((REPO_ROOT / REGISTRY).read_text(encoding="utf-8"))
        pool_path = REPO_ROOT / registry["markets"]["cn"]["pool_spec"]
        for symbol in [*_load_pool(pool_path, "cn"), BENCHMARKS["cn"]]:
            if symbol in FORMAL_MARKET_AUXILIARIES["cn"]:
                continue
            key = f"cn:{symbol}"
            policy[key] = [name for name in policy.get(key, providers) if name != "yfinance"]
    return MarketDataRouter(
        adapters=adapters,
        policy=policy,
        cache_ttl_seconds=300.0 if market_key == "us" else None,
    )


def _decorate_attempt(attempt: dict[str, Any]) -> None:
    provider = str(attempt.get("provider", "")).strip().lower()
    attempt["provider_contract"] = provider_manifest_entry(provider)


def _governed_formal_auxiliary_yahoo_fallback(
    record: dict[str, Any],
    *,
    market: str,
    provider_order: list[str],
) -> bool:
    """Allow Yahoo only as a proven last-resort source for formal auxiliaries.

    CN selected-pool members remain fail-closed on Yahoo-only evidence. A formal
    auxiliary is different: it exists to publish evidence for an already accepted
    traded instrument, not to train or promote the CN ranker. The fallback is
    acceptable only when every configured provider ahead of Yahoo was attempted
    and failed in the same governed fallback chain and Yahoo itself succeeded.
    Adapter-level schema and OHLC reconciliation still run before this manifest
    is produced.
    """

    symbol = str(record.get("symbol", "")).strip().upper()
    if (
        market != "cn"
        or symbol not in FORMAL_MARKET_AUXILIARIES.get(market, ())
        or str(record.get("provider", "")).strip().lower() != "yfinance"
        or record.get("action") not in _FORMAL_AUXILIARY_FETCH_ACTIONS
    ):
        return False

    try:
        yahoo_index = provider_order.index("yfinance")
    except ValueError:
        return False
    preferred = provider_order[:yahoo_index]
    attempts = record.get("attempts", [])
    if not isinstance(attempts, list):
        return False

    normalized = [attempt for attempt in attempts if isinstance(attempt, dict)]
    yahoo_succeeded = any(
        str(attempt.get("provider", "")).strip().lower() == "yfinance"
        and attempt.get("ok") is True
        for attempt in normalized
    )
    if not yahoo_succeeded:
        return False

    for provider in preferred:
        provider_attempts = [
            attempt
            for attempt in normalized
            if str(attempt.get("provider", "")).strip().lower() == provider
        ]
        if not provider_attempts or any(
            attempt.get("ok") is not False for attempt in provider_attempts
        ):
            return False
    return True


def _decorate_manifest(path: Path, router: MarketDataRouter) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    market = str(payload.get("market", "")).strip().lower()
    cutoff = str(payload.get("cutoff") or "").strip()
    terminal_listings = _terminal_listing_entries(market, cutoff)
    payload["lifecycle_declared_terminal_symbols"] = sorted(terminal_listings)
    payload["terminal_listing_evidence"] = {
        symbol: {
            "terminal_date": entry.get("terminal_date"),
            "reason": entry.get("reason"),
            "event_type": entry.get("event_type"),
        }
        for symbol, entry in sorted(terminal_listings.items())
    }
    auxiliaries = payload.get("auxiliary_symbols", [])
    if isinstance(auxiliaries, list):
        materialized_auxiliaries = {
            str(value).strip().upper()
            for value in auxiliaries
            if str(value).strip()
        }
        comparison_references = materialized_auxiliaries.intersection(
            COMPARISON_REFERENCE_AUXILIARIES.get(market, ())
        )
        payload["comparison_reference_symbols"] = sorted(comparison_references)
        payload["auxiliary_symbols"] = [
            value
            for value in auxiliaries
            if str(value).strip().upper() not in comparison_references
        ]
    else:
        payload["comparison_reference_symbols"] = []
    provider_order = router.providers_for_market(market)
    selected_providers: dict[str, str] = {}
    quarantined: list[str] = []
    # v1 partial builds already name fetch-failure quarantines; v2 merges its
    # own quality quarantines instead of overwriting them.
    predeclared = payload.get("quarantined_symbols", [])
    predeclared_set: set[str] = set()
    if isinstance(predeclared, list):
        predeclared_set = {
            str(value).strip().upper() for value in predeclared if str(value).strip()
        }
        quarantined.extend(sorted(predeclared_set))
    governed_auxiliary_fallbacks: list[str] = []
    copied_legacy: list[str] = []
    terminal_history: list[str] = []

    records = payload.get("records", [])
    if isinstance(records, list):
        for record in records:
            if not isinstance(record, dict):
                continue
            attempts = record.get("attempts", [])
            if isinstance(attempts, list):
                for attempt in attempts:
                    if isinstance(attempt, dict):
                        _decorate_attempt(attempt)
            provider = str(record.get("provider", "")).strip().lower()
            symbol = str(record.get("symbol", "")).strip().upper()
            if provider:
                record["provider_contract"] = provider_manifest_entry(provider)
                selected_providers[symbol] = provider
            if market == "cn" and provider == "yfinance":
                if _governed_formal_auxiliary_yahoo_fallback(
                    record,
                    market=market,
                    provider_order=router.providers_for_request(market, symbol),
                ):
                    record["promotion_status"] = (
                        "formal_auxiliary_governed_yahoo_fallback"
                    )
                    governed_auxiliary_fallbacks.append(symbol)
                else:
                    record["promotion_status"] = "quarantined_yahoo_only_cn"
                    quarantined.append(symbol)
            elif provider:
                record["promotion_status"] = "source_semantics_recorded"
            if record.get("action") == "copied_verified_source":
                record["promotion_status"] = "legacy_source_not_refetched"
                copied_legacy.append(symbol)
            elif record.get("action") == "retained_governed_terminal_history":
                record["promotion_status"] = "governed_terminal_history"
                terminal_history.append(symbol)

    failures = payload.get("failures", [])
    if isinstance(failures, list):
        for failure in failures:
            if not isinstance(failure, dict):
                continue
            attempts = failure.get("attempts", [])
            if isinstance(attempts, list):
                for attempt in attempts:
                    if (
                        isinstance(attempt, dict)
                        and "provider_contract" not in attempt
                    ):
                        _decorate_attempt(attempt)

    payload["provider_architecture"] = {
        "schema_version": "1.2",
        "selection_mode": "credential_aware_fallback",
        "provider_order": provider_order,
        "independent_provider_order": independent_provider_names(provider_order),
        # Symbol-pinned sources (e.g. cboe_public for us:VIX) may not appear in
        # the market-wide order, but their semantic contract must still be
        # published for every selected record.
        "providers": {
            provider: provider_manifest_entry(provider)
            for provider in sorted(set(provider_order) | set(selected_providers.values()))
        },
        "same_source_warning": (
            "akshare and efinance share source_family=eastmoney and do not count "
            "as independent corroboration"
        ),
        "public_source_boundary": (
            "akshare_sina is independent from eastmoney but is throttled and may "
            "be temporarily IP-blocked; credentialed tushare remains preferred"
            if market == "cn"
            else (
                "The US selected pool is bulk research evidence from Yahoo with "
                "independent Stooq daily CSV fallback (plus optional credentialed "
                "Alpaca SIP when configured); credentialed Tiingo is reserved for "
                "the separately governed QQQ/QQQI/TQQQ professional reference "
                "bundle. The real VIX index is sourced only from the governed "
                "CBOE public history CSV; no volatility ETF is a substitute."
            )
        ),
        "formal_auxiliary_boundary": (
            "CN selected-pool members remain quarantined on Yahoo-only evidence. "
            "An explicitly declared formal auxiliary may use Yahoo only after "
            "every configured preferred provider was attempted and failed in the "
            "same governed fallback chain; adapter validation and normalization "
            "remain required."
        ),
        "health": router.provider_health_snapshot(),
    }
    payload["selected_providers"] = selected_providers
    payload["quarantined_symbols"] = sorted(set(quarantined))
    payload["formal_auxiliary_fallback_symbols"] = sorted(
        set(governed_auxiliary_fallbacks)
    )
    payload["legacy_copied_symbols"] = sorted(set(copied_legacy))
    payload["terminal_history_symbols"] = sorted(set(terminal_history))
    stale_symbols = payload.get("stale_symbols", [])
    if not isinstance(stale_symbols, list):
        stale_symbols = []
    stale_symbols = sorted(
        str(value).strip().upper()
        for value in stale_symbols
        if str(value).strip()
    )
    lifecycle_declared = set(payload.get("lifecycle_declared_terminal_symbols", []))
    payload["unresolved_stale_symbols"] = sorted(
        symbol for symbol in stale_symbols if symbol not in lifecycle_declared
    )
    payload["promotion_eligible"] = bool(
        payload.get("status") == "selected_pool_price_refresh_ready"
        and not quarantined
        and not copied_legacy
        and not payload["unresolved_stale_symbols"]
    )
    if set(quarantined) - predeclared_set:
        payload["promotion_blocker"] = "CN symbols rely on Yahoo-only adjusted data"
    elif copied_legacy:
        payload["promotion_blocker"] = (
            "repair-only build contains legacy sources without provider-semantic refresh"
        )
    elif payload["unresolved_stale_symbols"]:
        payload["promotion_blocker"] = (
            "stale selected-pool sources without an explicit lifecycle declaration"
        )
    elif payload.get("status") == "selected_pool_price_refresh_partial":
        payload["promotion_blocker"] = (
            "partial selected-pool refresh: quarantined "
            + ", ".join(sorted(set(quarantined)))
        )
    elif payload.get("status") != "selected_pool_price_refresh_ready":
        payload["promotion_blocker"] = "selected-pool refresh is not complete"
    else:
        payload["promotion_blocker"] = None
    _write_json(path, payload)
    return payload


def refresh_selected_pool_prices_v2(
    *,
    root: str | Path,
    market: str,
    source_csv_dir: str | Path,
    output_root: str | Path,
    start: str,
    cutoff: str,
    max_rounds: int = 2,
    full_refresh: bool = False,
    auxiliary_symbols: list[str] | tuple[str, ...] | None = None,
    router: MarketDataRouter | None = None,
    allow_partial: bool = False,
) -> dict[str, Any]:
    destination = Path(output_root).resolve()
    publication_path = destination / "artifacts" / PUBLICATION_MANIFEST_NAME
    publication_path.unlink(missing_ok=True)
    data_router = router or build_hardened_router(market)
    requested_auxiliaries = auxiliary_symbols
    market_key = str(market).lower()
    if requested_auxiliaries is None and full_refresh:
        requested_auxiliaries = (
            *FORMAL_MARKET_AUXILIARIES.get(market_key, ()),
            *OPTIONAL_REFERENCE_AUXILIARIES.get(market_key, ()),
        )
    requested_set = {
        str(symbol).strip().upper()
        for symbol in (requested_auxiliaries or ())
        if str(symbol).strip()
    }
    optional_requested = tuple(
        symbol
        for symbol in OPTIONAL_REFERENCE_AUXILIARIES.get(market_key, ())
        if symbol in requested_set
    )
    try:
        refresh_selected_pool_prices(
            root=root,
            market=market,
            source_csv_dir=source_csv_dir,
            output_root=destination,
            start=start,
            cutoff=cutoff,
            router=data_router,
            max_rounds=max_rounds,
            full_refresh=full_refresh,
            auxiliary_symbols=requested_auxiliaries,
            optional_auxiliary_symbols=optional_requested,
            full_history_fallback_symbols=tuple(
                symbol for symbol in FORMAL_MARKET_AUXILIARIES.get("cn", ())
                if str(market).lower() == "cn" and symbol in (requested_auxiliaries or ())
            ),
            allow_partial=allow_partial,
        )
    except Exception:
        manifest_path = destination / MANIFEST_RELATIVE_PATH
        if manifest_path.is_file():
            _decorate_manifest(manifest_path, data_router)
        raise
    manifest = _decorate_manifest(destination / MANIFEST_RELATIVE_PATH, data_router)
    if manifest.get("status") == "selected_pool_price_refresh_partial":
        # Partial providers are degraded operating evidence, never promotion
        # evidence: no publication projection is written for them.
        return manifest
    write_selected_pool_price_publication_manifest(
        publication_path,
        manifest,
    )
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--market", choices=("cn", "us"), required=True)
    parser.add_argument(
        "--source-csv-dir", type=Path, default=Path("data/csv_clean")
    )
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--start", default="2021-01-01")
    parser.add_argument("--cutoff", default="2026-06-18")
    parser.add_argument("--max-rounds", type=int, default=2)
    parser.add_argument(
        "--auxiliary-symbol",
        action="append",
        default=None,
        help=(
            "Additional formal/reference security. On --full-refresh, the current "
            "governed auxiliary and comparison-reference set is used when omitted."
        ),
    )
    parser.add_argument("--full-refresh", action="store_true")
    parser.add_argument(
        "--allow-partial",
        action="store_true",
        help=(
            "Quarantine symbols that fail without a ready-source fallback "
            "instead of melting the whole market build."
        ),
    )
    args = parser.parse_args()

    result = refresh_selected_pool_prices_v2(
        root=args.root,
        market=args.market,
        source_csv_dir=args.source_csv_dir,
        output_root=args.output_root,
        start=args.start,
        cutoff=args.cutoff,
        max_rounds=args.max_rounds,
        full_refresh=args.full_refresh,
        auxiliary_symbols=args.auxiliary_symbol,
        allow_partial=args.allow_partial,
    )
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
