from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from threading import Lock
import time
from typing import Any

import pandas as pd

from src.data.adapters.base import DataFetchError, FetchRequest, FetchResult, MarketDataAdapter
from src.data.provider_catalog import provider_capability


@dataclass(frozen=True)
class RouterAttempt:
    provider: str
    ok: bool
    provider_symbol: str
    rows: int = 0
    first_date: str | None = None
    last_date: str | None = None
    error: str | None = None
    schema_errors: tuple[str, ...] = ()
    source_family: str | None = None
    independent_group: str | None = None
    circuit_breaker_open: bool = False
    requested_end_present: bool | None = None
    source_provenance: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["schema_errors"] = list(self.schema_errors)
        if self.requested_end_present is None:
            payload.pop("requested_end_present")
        if self.source_provenance is None:
            payload.pop("source_provenance")
        return payload


@dataclass(frozen=True)
class RouterResponse:
    result: FetchResult | None
    attempts: list[RouterAttempt]

    @property
    def ok(self) -> bool:
        return self.result is not None


class MarketDataRouter:
    """Route market-data requests through auditable provider fallback.

    Market defaults use ``{market: [provider, ...]}``. A single logical symbol can
    override that order with ``{"market:SYMBOL": [provider, ...]}`` without
    changing the provider preference for the rest of the market.

    When ``failure_threshold`` is configured, repeated failures open a circuit for
    the provider's *source family*. This prevents two adapters over one failed
    upstream (for example AKShare and EFinance over Eastmoney) from consuming the
    full selected-pool run with repeated network timeouts.
    """

    def __init__(
        self,
        *,
        adapters: Iterable[MarketDataAdapter],
        policy: dict | None = None,
        failure_threshold: int | None = None,
        cache_ttl_seconds: float | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self._adapters = {adapter.name: adapter for adapter in adapters}
        self._policy = policy or {}
        if failure_threshold is not None and failure_threshold < 1:
            raise ValueError("failure_threshold must be at least 1")
        if cache_ttl_seconds is not None and cache_ttl_seconds < 0.0:
            raise ValueError("cache_ttl_seconds must be non-negative")
        self._failure_threshold = failure_threshold
        self._cache_ttl_seconds = cache_ttl_seconds
        self._monotonic = monotonic
        self._group_failures: dict[str, int] = {}
        self._open_groups: set[str] = set()
        self._response_cache: dict[
            tuple[str, str, str, str | None, bool, bool],
            tuple[float, RouterResponse],
        ] = {}
        self._state_lock = Lock()

    @staticmethod
    def _provider_list(value: object) -> list[str] | None:
        if not isinstance(value, list) or not value:
            return None
        providers = [str(item).strip() for item in value if str(item).strip()]
        return providers or None

    def providers_for_market(self, market: str) -> list[str]:
        market = str(market or "").strip().lower()
        providers = self._provider_list(self._policy.get(market))
        if providers is not None:
            return providers
        return sorted(self._adapters.keys())

    def providers_for_request(self, market: str, symbol: str) -> list[str]:
        normalized_market = str(market or "").strip().lower()
        normalized_symbol = str(symbol or "").strip().upper()
        symbol_key = f"{normalized_market}:{normalized_symbol}"
        providers = self._provider_list(self._policy.get(symbol_key))
        if providers is not None:
            return providers
        return self.providers_for_market(normalized_market)

    @staticmethod
    def _provider_symbol(adapter: MarketDataAdapter, req: FetchRequest) -> str:
        resolver = getattr(adapter, "provider_symbol", None)
        if callable(resolver):
            resolved = str(resolver(req) or "").strip()
            if resolved:
                return resolved
        return str(req.symbol)

    @staticmethod
    def _frame_evidence(frame: pd.DataFrame | None) -> tuple[int, str | None, str | None]:
        if frame is None or frame.empty:
            return 0, None, None
        if "date" not in frame.columns:
            return int(len(frame)), None, None
        dates = pd.to_datetime(frame["date"], errors="coerce").dropna()
        if dates.empty:
            return int(len(frame)), None, None
        return (
            int(len(frame)),
            pd.Timestamp(dates.min()).strftime("%Y-%m-%d"),
            pd.Timestamp(dates.max()).strftime("%Y-%m-%d"),
        )

    @staticmethod
    def _source_context(provider: str) -> dict[str, str]:
        capability = provider_capability(provider)
        return {
            "source_family": capability.source_family,
            "independent_group": capability.independent_group,
        }

    def _record_failure(self, provider: str) -> None:
        if self._failure_threshold is None:
            return
        group = provider_capability(provider).independent_group
        with self._state_lock:
            failures = self._group_failures.get(group, 0) + 1
            self._group_failures[group] = failures
            if failures >= self._failure_threshold:
                self._open_groups.add(group)

    def _record_success(self, provider: str) -> None:
        group = provider_capability(provider).independent_group
        with self._state_lock:
            self._group_failures[group] = 0
            self._open_groups.discard(group)

    def _is_open(self, provider: str) -> bool:
        group = provider_capability(provider).independent_group
        with self._state_lock:
            return group in self._open_groups

    def provider_health_snapshot(self) -> dict[str, Any]:
        with self._state_lock:
            return {
                "failure_threshold": self._failure_threshold,
                "source_family_failures": dict(sorted(self._group_failures.items())),
                "open_source_families": sorted(self._open_groups),
            }

    @staticmethod
    def _clone_response(response: RouterResponse) -> RouterResponse:
        result = response.result
        if result is None:
            return RouterResponse(result=None, attempts=list(response.attempts))
        cloned_df = result.df.copy(deep=True) if result.df is not None else result.df
        cloned_result = FetchResult(
            provider=result.provider,
            symbol=result.symbol,
            market=result.market,
            start=result.start,
            end=result.end,
            df=cloned_df,
            provider_symbol=result.provider_symbol,
            provenance=(
                dict(result.provenance) if result.provenance is not None else None
            ),
        )
        return RouterResponse(result=cloned_result, attempts=list(response.attempts))

    def fetch_daily_bars(
        self,
        *,
        symbol: str,
        market: str,
        start: str,
        end: str | None = None,
        validate: bool = False,
        prefer_complete_end: bool = False,
    ) -> RouterResponse:
        """Fetch one source, optionally preferring an actual bar at ``end``.

        Completed-session callers opt in after resolving their market cutoff.
        If every source lags, retain the latest valid single-source response;
        this is availability evidence, not proof that the cutoff was reached.
        """

        if prefer_complete_end and not end:
            raise ValueError("prefer_complete_end requires end")
        target = pd.Timestamp(end).normalize() if prefer_complete_end else None
        if target is not None and pd.isna(target):
            raise ValueError("prefer_complete_end requires a valid end")
        req = FetchRequest(symbol=symbol, market=market, start=start, end=end)
        cache_key = (
            str(market or "").strip().lower(),
            str(symbol or "").strip().upper(),
            str(start or "").strip(),
            str(end).strip() if end is not None else None,
            bool(validate),
            bool(prefer_complete_end),
        )
        if self._cache_ttl_seconds and self._cache_ttl_seconds > 0.0:
            now = self._monotonic()
            with self._state_lock:
                cached = self._response_cache.get(cache_key)
                if cached is not None:
                    expires_at, cached_response = cached
                    if now < expires_at:
                        return self._clone_response(cached_response)
                    self._response_cache.pop(cache_key, None)
        attempts: list[RouterAttempt] = []
        latest_result: FetchResult | None = None
        latest_date: pd.Timestamp | None = None
        for provider in self.providers_for_request(market, symbol):
            context = self._source_context(provider)
            adapter = self._adapters.get(provider)
            if self._is_open(provider):
                attempts.append(
                    RouterAttempt(
                        provider=provider,
                        ok=False,
                        provider_symbol=str(symbol),
                        error="source-family circuit breaker is open",
                        circuit_breaker_open=True,
                        **context,
                    )
                )
                continue
            if adapter is None:
                self._record_failure(provider)
                attempts.append(
                    RouterAttempt(
                        provider=provider,
                        ok=False,
                        provider_symbol=str(symbol),
                        error="adapter not registered",
                        **context,
                    )
                )
                continue

            provider_symbol = self._provider_symbol(adapter, req)
            try:
                result = adapter.fetch_daily_bars(req)
                provider_symbol = str(result.provider_symbol or provider_symbol)
                rows, first_date, last_date = self._frame_evidence(result.df)

                if validate and result.df is not None and not result.df.empty:
                    try:
                        from src.data.validation.schema import validate_market_data

                        ok, _, errors = validate_market_data(result.df, symbol)
                        if not ok:
                            self._record_failure(provider)
                            attempts.append(
                                RouterAttempt(
                                    provider=provider,
                                    ok=False,
                                    provider_symbol=provider_symbol,
                                    rows=rows,
                                    first_date=first_date,
                                    last_date=last_date,
                                    error="schema validation failed",
                                    schema_errors=tuple(str(item) for item in errors),
                                    **context,
                                )
                            )
                            continue
                    except ImportError:
                        pass

                self._record_success(provider)
                if target is not None:
                    raw_dates = result.df.get("date")
                    dates = pd.Series(dtype="datetime64[ns]")
                    if raw_dates is not None:
                        dates = pd.to_datetime(raw_dates, errors="coerce").dropna()
                        dates = dates.dt.tz_localize(None).dt.normalize()
                    if not dates.eq(target).any():
                        observed = dates.loc[dates <= target].max()
                        if pd.notna(observed) and (latest_date is None or observed > latest_date):
                            latest_result, latest_date = result, observed
                        attempts.append(
                            RouterAttempt(
                                provider=provider,
                                ok=False,
                                provider_symbol=provider_symbol,
                                rows=rows,
                                first_date=first_date,
                                last_date=last_date,
                                error=f"provider response has no bar for requested end {end}",
                                requested_end_present=False,
                                **context,
                            )
                        )
                        continue
                attempts.append(
                    RouterAttempt(
                        provider=provider,
                        ok=True,
                        provider_symbol=provider_symbol,
                        rows=rows,
                        first_date=first_date,
                        last_date=last_date,
                        requested_end_present=True if target is not None else None,
                        source_provenance=result.provenance,
                        **context,
                    )
                )
                response = RouterResponse(result=result, attempts=attempts)
                if self._cache_ttl_seconds and self._cache_ttl_seconds > 0.0:
                    expires_at = self._monotonic() + self._cache_ttl_seconds
                    cached_copy = self._clone_response(response)
                    with self._state_lock:
                        self._response_cache[cache_key] = (expires_at, cached_copy)
                return response
            except DataFetchError as exc:
                self._record_failure(provider)
                attempts.append(
                    RouterAttempt(
                        provider=provider,
                        ok=False,
                        provider_symbol=provider_symbol,
                        error=str(exc),
                        **context,
                    )
                )
            except Exception as exc:
                self._record_failure(provider)
                attempts.append(
                    RouterAttempt(
                        provider=provider,
                        ok=False,
                        provider_symbol=provider_symbol,
                        error=f"unexpected: {exc}",
                        **context,
                    )
                )
        return RouterResponse(result=latest_result, attempts=attempts)

    def fetch_multi_source_bars(
        self,
        *,
        symbol: str,
        market: str,
        start: str,
        end: str | None = None,
        limit: int = 2,
        independent_only: bool = False,
    ) -> dict[str, FetchResult]:
        """Fetch multiple providers, optionally one per independent source family."""

        req = FetchRequest(symbol=symbol, market=market, start=start, end=end)
        results: dict[str, FetchResult] = {}
        selected_groups: set[str] = set()
        for provider in self.providers_for_request(market, symbol):
            if len(results) >= limit:
                break
            capability = provider_capability(provider)
            if independent_only and capability.independent_group in selected_groups:
                continue
            if self._is_open(provider):
                continue
            adapter = self._adapters.get(provider)
            if adapter is None:
                continue
            try:
                result = adapter.fetch_daily_bars(req)
                if result and not result.df.empty:
                    results[provider] = result
                    selected_groups.add(capability.independent_group)
                    self._record_success(provider)
                else:
                    self._record_failure(provider)
            except Exception:
                self._record_failure(provider)
                continue
        return results
