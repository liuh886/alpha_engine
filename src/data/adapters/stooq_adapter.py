"""Independent US daily EOD CSV fallback adapter backed by Stooq.

Stooq provides credential-free daily historical CSV bars for US equities and
ETFs (``https://stooq.com/q/d/l/?s=<sym>.us&i=d``). This adapter serves as an
independent fallback behind Yahoo Finance so single-ticker Yahoo glitches or
rate limits do not stall daily US provider refreshes or cutoff probes.

Design and truth boundaries:
- US equities and ETFs only; market indices (e.g. ``^GSPC``, ``SPX``, ``VIX``,
  ``VXN``) are rejected fail-closed without issuing a network request so the
  fallback can never return mismatched or substitute series.
- Stooq daily bars do not report dollar turnover/VWAP. This adapter NEVER
  fabricates reported ``amount`` from ``close * volume``: ``amount`` is left
  ``NaN``, ``amount_is_reported`` is explicitly ``False``, and ``amount_basis``
  is recorded as ``not_reported``.
- Every response is treated as untrusted until header, date, positive/finite
  OHLC, non-negative volume, OHLC envelope, and schema checks pass.
- Downstream incremental refresh still enforces exact overlap OHLC/factor
  reconciliation (``rel_tol=1e-6``) and forward-append-only immutability.
"""

from __future__ import annotations

import csv
import hashlib
import io
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Lock
from typing import Any, Callable

import numpy as np
import pandas as pd

from src.data.adapters.base import (
    DataFetchError,
    FetchRequest,
    FetchResult,
    ProviderContractError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from src.data.provider_retry import RetryPolicy, call_with_retry

STOOQ_PROVIDER = "stooq"
STOOQ_DAILY_URL = "https://stooq.com/q/d/l/"
STOOQ_COLUMNS = ("DATE", "OPEN", "HIGH", "LOW", "CLOSE", "VOLUME")
STOOQ_SOURCE_SCHEMA = "stooq_us_daily_csv_v1"
STOOQ_PRICE_MODE = "provider_adjusted"
STOOQ_VOLUME_BASIS = "shares"
STOOQ_AMOUNT_BASIS = "not_reported"
STOOQ_DATE_FORMAT = "%Y-%m-%d"
STOOQ_TERMS_CAVEAT = (
    "Stooq public daily CSV fallback (no key; research-only internal use). "
    "Daily hit limits apply; amount/VWAP is not reported."
)
UNSUPPORTED_INDEX_SYMBOLS = frozenset({"VIX", "VXN", "SPX", "NDX", "SOX", "DJI"})
_VALID_US_SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9.-]*$")
OHLC_COMPARISON_TOLERANCE = 1e-8
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
REQUEST_TIMEOUT_SECONDS = 20.0
MIN_REQUEST_INTERVAL_SECONDS = 0.25
DEFAULT_RETRY_POLICY = RetryPolicy(
    max_attempts=2,
    base_delay_seconds=0.5,
    max_delay_seconds=2.0,
    max_honored_retry_after_seconds=10.0,
    jitter_ratio=0.0,
)
_BAR_COLUMNS = ["date", "open", "high", "low", "close", "volume", "amount", "factor"]


def stooq_us_symbol(symbol: str) -> str:
    """Map one canonical US equity/ETF ticker to its Stooq ``<sym>.us`` identity.

    Index symbols (``^...``, ``VIX``, ``VXN``, ``SPX``, etc.) are explicitly
    rejected so the equity fallback never substitutes or returns garbage.
    """

    cleaned = str(symbol or "").strip().upper()
    if not cleaned:
        raise ProviderContractError("symbol is required for Stooq")
    if cleaned.startswith("^") or cleaned in UNSUPPORTED_INDEX_SYMBOLS:
        raise ProviderContractError(
            f"Stooq US equity fallback does not support index symbol: {cleaned}"
        )
    if cleaned.endswith(".US"):
        cleaned = cleaned[:-3]
    if not _VALID_US_SYMBOL_RE.match(cleaned):
        raise ProviderContractError(f"unsupported US symbol format for Stooq: {cleaned}")
    normalized = cleaned.replace(".", "-").lower()
    return f"{normalized}.us"


def _date_param(value: str | None, *, field_name: str) -> str | None:
    if value is None or not str(value).strip():
        return None
    try:
        return pd.Timestamp(value).tz_localize(None).normalize().date().isoformat()
    except Exception as exc:
        raise ProviderContractError(f"invalid {field_name}: {value!r}") from exc


def _build_stooq_url(provider_symbol: str, *, start: str, end: str | None) -> str:
    params: dict[str, str] = {
        "s": provider_symbol,
        "d1": start.replace("-", ""),
        "i": "d",
    }
    if end is not None:
        params["d2"] = end.replace("-", "")
    return f"{STOOQ_DAILY_URL}?{urllib.parse.urlencode(params)}"


def _fetch_bytes(url: str, *, timeout_seconds: float = REQUEST_TIMEOUT_SECONDS) -> bytes:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "alpha-engine-research/1.0 (research-only; US EOD fallback)",
            "Accept": "text/csv,text/plain,*/*",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            status = getattr(response, "status", 200)
            if status == 429:
                raise ProviderRateLimitError(f"Stooq returned HTTP 429 for {url}")
            if 500 <= int(status) < 600:
                raise ProviderUnavailableError(f"Stooq returned HTTP {status} for {url}")
            if status != 200:
                raise DataFetchError(f"Stooq returned HTTP {status} for {url}")
            payload = response.read(MAX_RESPONSE_BYTES + 1)
    except DataFetchError:
        raise
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise ProviderRateLimitError(f"Stooq HTTP 429: {exc}") from exc
        if 500 <= int(exc.code) < 600:
            raise ProviderUnavailableError(f"Stooq HTTP {exc.code}: {exc}") from exc
        raise DataFetchError(f"Stooq HTTP {exc.code}: {exc}") from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, TimeoutError):
            raise ProviderTimeoutError(f"Stooq timed out: {reason}") from exc
        raise ProviderUnavailableError(f"Stooq network failure: {reason}") from exc
    except TimeoutError as exc:
        raise ProviderTimeoutError(f"Stooq timed out: {exc}") from exc
    except OSError as exc:
        raise ProviderUnavailableError(f"Stooq transport failure: {exc}") from exc

    if len(payload) > MAX_RESPONSE_BYTES:
        raise ProviderContractError("Stooq response exceeds maximum byte limit")
    if not payload:
        raise DataFetchError("Stooq response is empty")
    return payload


def _decode_csv(payload: bytes | str) -> str:
    if isinstance(payload, str):
        return payload
    try:
        return payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ProviderContractError("Stooq CSV response is not valid UTF-8") from exc


def _parse_number(raw: str, *, field_name: str, symbol: str, row_number: int) -> float:
    text = str(raw or "").strip()
    try:
        value = float(text)
    except ValueError as exc:
        raise ProviderContractError(
            f"Stooq row {row_number} has non-numeric {field_name} for {symbol}"
        ) from exc
    if not math.isfinite(value):
        raise ProviderContractError(
            f"Stooq row {row_number} has non-finite {field_name} for {symbol}"
        )
    return value


def parse_stooq_csv(
    payload: bytes | str,
    *,
    symbol: str,
    start: str,
    end: str | None = None,
) -> pd.DataFrame:
    """Parse and strictly validate a Stooq daily US equity/ETF CSV payload."""

    text = _decode_csv(payload).strip()
    if not text:
        raise DataFetchError(f"Stooq returned empty CSV for {symbol}")

    lowered = text.lower()
    if "exceeded the daily hits limit" in lowered or "daily hits limit" in lowered:
        raise ProviderRateLimitError(f"Stooq daily hits limit exceeded for {symbol}")
    if lowered == "no data" or lowered.startswith("no data"):
        raise DataFetchError(f"Stooq returned no data for {symbol}")
    if "<html" in lowered or "<!doctype" in lowered:
        raise ProviderContractError(f"Stooq returned HTML instead of CSV for {symbol}")

    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = next(reader)
    except StopIteration as exc:
        raise DataFetchError(f"Stooq CSV has no header for {symbol}") from exc

    normalized_header = tuple(str(col).strip().upper() for col in header)
    if normalized_header != STOOQ_COLUMNS:
        raise ProviderContractError(
            f"Stooq CSV header mismatch for {symbol}: "
            f"expected {STOOQ_COLUMNS}, got {normalized_header}"
        )

    records: list[dict[str, Any]] = []
    seen_dates: set[pd.Timestamp] = set()
    for row_number, row in enumerate(reader, start=2):
        if not row or all(not str(cell).strip() for cell in row):
            continue
        if len(row) != len(STOOQ_COLUMNS):
            raise ProviderContractError(
                f"Stooq row {row_number} has {len(row)} columns for {symbol}"
            )
        raw_date = str(row[0]).strip()
        try:
            parsed_dt = datetime.strptime(raw_date, STOOQ_DATE_FORMAT)
        except ValueError as exc:
            raise ProviderContractError(
                f"Stooq row {row_number} has invalid date {raw_date!r} for {symbol}"
            ) from exc
        ts = pd.Timestamp(parsed_dt.date())
        if ts in seen_dates:
            raise ProviderContractError(
                f"Stooq CSV contains duplicate date {ts.date().isoformat()} for {symbol}"
            )
        seen_dates.add(ts)

        open_val = _parse_number(row[1], field_name="open", symbol=symbol, row_number=row_number)
        high_val = _parse_number(row[2], field_name="high", symbol=symbol, row_number=row_number)
        low_val = _parse_number(row[3], field_name="low", symbol=symbol, row_number=row_number)
        close_val = _parse_number(row[4], field_name="close", symbol=symbol, row_number=row_number)
        volume_val = _parse_number(
            row[5], field_name="volume", symbol=symbol, row_number=row_number
        )

        if min(open_val, high_val, low_val, close_val) <= 0.0:
            raise ProviderContractError(
                f"Stooq row {row_number} has non-positive OHLC for {symbol}"
            )
        if volume_val < 0.0:
            raise ProviderContractError(
                f"Stooq row {row_number} has negative volume for {symbol}"
            )
        required_high = max(open_val, close_val, low_val)
        required_low = min(open_val, close_val, high_val)
        if (
            high_val + OHLC_COMPARISON_TOLERANCE < required_high
            or low_val > required_low + OHLC_COMPARISON_TOLERANCE
            or high_val + OHLC_COMPARISON_TOLERANCE < low_val
        ):
            raise ProviderContractError(
                f"Stooq OHLC envelope violation on {ts.date().isoformat()} for {symbol}"
            )

        records.append(
            {
                "date": ts,
                "open": open_val,
                "high": high_val,
                "low": low_val,
                "close": close_val,
                "volume": volume_val,
            }
        )

    if not records:
        raise DataFetchError(f"Stooq CSV has no data rows for {symbol}")

    frame = pd.DataFrame.from_records(records)
    frame["date"] = pd.to_datetime(frame["date"], errors="raise")
    frame = frame.sort_values("date").reset_index(drop=True)

    start_at = pd.Timestamp(start).normalize()
    end_at = pd.Timestamp(end).normalize() if end else None
    if end_at is not None and end_at < start_at:
        raise ProviderContractError("end must be on or after start")
    mask = frame["date"] >= start_at
    if end_at is not None:
        mask &= frame["date"] <= end_at
    frame = frame.loc[mask].copy().reset_index(drop=True)
    if frame.empty:
        raise DataFetchError(f"Stooq has no rows in requested window for {symbol}")

    # Stooq does not report dollar turnover/VWAP: never fabricate close * volume.
    frame["amount"] = np.nan
    frame["factor"] = 1.0
    output = frame[_BAR_COLUMNS]

    from src.data.validation.schema import validate_market_data

    valid, _, errors = validate_market_data(output, symbol)
    if not valid:
        raise ProviderContractError(
            f"Stooq schema validation failed for {symbol}: {'; '.join(errors)}"
        )

    output.attrs["amount_is_reported"] = False
    output.attrs["price_mode"] = STOOQ_PRICE_MODE
    output.attrs["volume_basis"] = STOOQ_VOLUME_BASIS
    output.attrs["amount_basis"] = STOOQ_AMOUNT_BASIS
    return output


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class StooqAdapter:
    """Credential-free independent US EOD fallback adapter backed by Stooq CSV."""

    _name: str = STOOQ_PROVIDER
    timeout_seconds: float = REQUEST_TIMEOUT_SECONDS
    min_request_interval_seconds: float = MIN_REQUEST_INTERVAL_SECONDS
    retry_policy: RetryPolicy = DEFAULT_RETRY_POLICY
    fetcher: Callable[[str], bytes | str] | None = None
    clock: Callable[[], datetime] | None = None
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic
    _rate_lock: Lock = field(default_factory=Lock, init=False, repr=False, compare=False)
    _last_request_at: float | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def name(self) -> str:
        return self._name

    def provider_symbol(self, req: FetchRequest) -> str:
        market = str(req.market or "").strip().lower()
        if market != "us":
            return str(req.symbol or "").strip()
        try:
            return stooq_us_symbol(req.symbol)
        except ProviderContractError:
            return str(req.symbol or "").strip().upper()

    def _pace_request(self) -> None:
        if self.min_request_interval_seconds <= 0.0:
            return
        with self._rate_lock:
            now = self.monotonic()
            if self._last_request_at is not None:
                elapsed = now - self._last_request_at
                remaining = self.min_request_interval_seconds - elapsed
                if remaining > 0.0:
                    self.sleep(remaining)
                    now = self.monotonic()
            self._last_request_at = now

    def fetch_daily_bars(self, req: FetchRequest) -> FetchResult:
        market = str(req.market or "").strip().lower()
        if market != "us":
            raise ProviderContractError("Stooq adapter supports market=us only")
        symbol = str(req.symbol or "").strip().upper()
        stooq_sym = stooq_us_symbol(symbol)
        start = _date_param(req.start, field_name="start")
        if start is None:
            raise ProviderContractError("start is required")
        end = _date_param(req.end, field_name="end")
        if end is not None and pd.Timestamp(end) < pd.Timestamp(start):
            raise ProviderContractError("end must be on or after start")

        url = _build_stooq_url(stooq_sym, start=start, end=end)
        retry_evidence: dict[str, Any] = {}

        def _call() -> bytes:
            self._pace_request()
            if self.fetcher is not None:
                raw = self.fetcher(url)
            else:
                raw = _fetch_bytes(url, timeout_seconds=self.timeout_seconds)
            payload_bytes = raw.encode("utf-8") if isinstance(raw, str) else raw
            if len(payload_bytes) > MAX_RESPONSE_BYTES:
                raise ProviderContractError("Stooq response exceeds maximum byte limit")
            if not payload_bytes:
                raise DataFetchError(f"Stooq response is empty for {symbol}")
            # Detect Stooq 200-with-rate-limit banner inside retry loop so bounded
            # backoff applies cleanly to transient throttling.
            lowered = _decode_csv(payload_bytes).strip().lower()
            if "exceeded the daily hits limit" in lowered or "daily hits limit" in lowered:
                raise ProviderRateLimitError(f"Stooq daily hits limit exceeded for {symbol}")
            return payload_bytes

        outcome = call_with_retry(
            _call,
            policy=self.retry_policy,
            sleep=self.sleep,
            evidence=retry_evidence,
            label=f"stooq:{stooq_sym}",
        )
        payload_bytes = outcome.value
        frame = parse_stooq_csv(payload_bytes, symbol=symbol, start=start, end=end)

        fetched_at = (self.clock or _utc_now)()
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        fetched_at_utc = fetched_at.astimezone(timezone.utc).isoformat()

        provenance: dict[str, Any] = {
            "provider": self.name,
            "provider_symbol": stooq_sym,
            "source_url": url,
            "response_sha256": hashlib.sha256(payload_bytes).hexdigest(),
            "response_bytes": len(payload_bytes),
            "fetched_at_utc": fetched_at_utc,
            "source_schema": STOOQ_SOURCE_SCHEMA,
            "source_date_format": STOOQ_DATE_FORMAT,
            "price_basis": STOOQ_PRICE_MODE,
            "volume_basis": STOOQ_VOLUME_BASIS,
            "amount_basis": STOOQ_AMOUNT_BASIS,
            "amount_is_reported": False,
            "requested_start": start,
            "requested_end": end,
            "first_date": frame.iloc[0]["date"].date().isoformat(),
            "last_date": frame.iloc[-1]["date"].date().isoformat(),
            "rows": int(len(frame)),
            "terms_caveat": STOOQ_TERMS_CAVEAT,
            "retry_attempts": retry_evidence["retry_attempts"],
            "retry_outcome": retry_evidence["retry_outcome"],
            "retry_history": retry_evidence["retry_history"],
            "retry_policy": retry_evidence["retry_policy"],
            "research_only": True,
            "trade_ready": False,
        }
        frame.attrs["provenance"] = provenance
        return FetchResult(
            provider=self.name,
            symbol=symbol,
            market=market,
            start=start,
            end=end,
            df=frame,
            provider_symbol=stooq_sym,
            provenance=provenance,
        )


__all__ = [
    "STOOQ_AMOUNT_BASIS",
    "STOOQ_DAILY_URL",
    "STOOQ_PRICE_MODE",
    "STOOQ_PROVIDER",
    "STOOQ_VOLUME_BASIS",
    "StooqAdapter",
    "parse_stooq_csv",
    "stooq_us_symbol",
]
