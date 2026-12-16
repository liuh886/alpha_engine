from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pytest

from src.data.adapters.base import (
    DataFetchError,
    FetchRequest,
    ProviderContractError,
    ProviderRateLimitError,
)
from src.data.adapters.stooq_adapter import (
    STOOQ_AMOUNT_BASIS,
    STOOQ_PRICE_MODE,
    STOOQ_PROVIDER,
    STOOQ_VOLUME_BASIS,
    StooqAdapter,
    parse_stooq_csv,
    stooq_us_symbol,
)
from src.data.provider_catalog import provider_capability
from src.data.provider_retry import RetryPolicy
from src.data.symbol_identity import validate_selected_pool_provider_identity

VALID_STOOQ_CSV = (
    "Date,Open,High,Low,Close,Volume\n"
    "2026-11-18,100.0,102.5,99.5,101.25,1500000\n"
    "2026-11-19,101.5,103.0,101.0,102.75,1600000\n"
    "2026-11-20,102.5,104.0,102.0,103.50,1750000\n"
)


def _fast_retry(max_attempts: int = 2) -> RetryPolicy:
    return RetryPolicy(
        max_attempts=max_attempts,
        base_delay_seconds=0.0,
        max_delay_seconds=0.0,
        jitter_ratio=0.0,
    )


def test_stooq_symbol_mapping_normalizes_us_equities_and_rejects_indices() -> None:
    assert stooq_us_symbol("AAPL") == "aapl.us"
    assert stooq_us_symbol("QQQ") == "qqq.us"
    assert stooq_us_symbol("BRK-B") == "brk-b.us"
    assert stooq_us_symbol("BRK.B") == "brk-b.us"
    assert stooq_us_symbol("tigo.us") == "tigo.us"

    for unsupported in ("^GSPC", "^VIX", "^VXN", "SPX", "VIX", "VXN", "", "BAD/SYM"):
        with pytest.raises(ProviderContractError):
            stooq_us_symbol(unsupported)


def test_stooq_adapter_rejects_index_symbols_without_network_call() -> None:
    called = False

    def fail_if_called(url: str) -> bytes:
        nonlocal called
        called = True
        raise AssertionError(f"unexpected network call: {url}")

    adapter = StooqAdapter(
        fetcher=fail_if_called,
        min_request_interval_seconds=0.0,
        retry_policy=_fast_retry(),
    )
    for symbol in ("^GSPC", "SPX", "VIX", "^VXN"):
        with pytest.raises(ProviderContractError, match="index symbol"):
            adapter.fetch_daily_bars(
                FetchRequest(symbol=symbol, market="us", start="2026-11-18", end="2026-11-20")
            )
    assert called is False


def test_stooq_adapter_parses_valid_csv_and_never_fabricates_amount() -> None:
    requested_urls: list[str] = []

    def fake_fetch(url: str) -> bytes:
        requested_urls.append(url)
        return VALID_STOOQ_CSV.encode("utf-8")

    fixed_now = datetime(2026, 11, 21, 0, 15, 0, tzinfo=timezone.utc)
    adapter = StooqAdapter(
        fetcher=fake_fetch,
        clock=lambda: fixed_now,
        min_request_interval_seconds=0.0,
        retry_policy=_fast_retry(),
    )
    result = adapter.fetch_daily_bars(
        FetchRequest(symbol="BRK.B", market="us", start="2026-11-19", end="2026-11-20")
    )

    assert len(requested_urls) == 1
    assert "s=brk-b.us" in requested_urls[0]
    assert "d1=20261119" in requested_urls[0]
    assert "d2=20261120" in requested_urls[0]
    assert "i=d" in requested_urls[0]

    assert result.provider == STOOQ_PROVIDER
    assert result.symbol == "BRK.B"
    assert result.provider_symbol == "brk-b.us"
    assert result.df["date"].dt.strftime("%Y-%m-%d").tolist() == ["2026-11-19", "2026-11-20"]
    assert result.df["close"].tolist() == [102.75, 103.5]
    assert result.df["volume"].tolist() == [1600000.0, 1750000.0]
    assert result.df["factor"].tolist() == [1.0, 1.0]
    # Stooq never fabricates reported amount from close * volume.
    assert result.df["amount"].isna().all()
    assert result.df.attrs["amount_is_reported"] is False
    assert result.df.attrs["price_mode"] == STOOQ_PRICE_MODE
    assert result.df.attrs["volume_basis"] == STOOQ_VOLUME_BASIS
    assert result.df.attrs["amount_basis"] == STOOQ_AMOUNT_BASIS

    assert result.provenance is not None
    assert result.provenance["provider"] == "stooq"
    assert result.provenance["provider_symbol"] == "brk-b.us"
    assert result.provenance["amount_is_reported"] is False
    assert result.provenance["amount_basis"] == "not_reported"
    assert result.provenance["price_basis"] == "provider_adjusted"
    assert result.provenance["research_only"] is True
    assert result.provenance["trade_ready"] is False
    assert len(result.provenance["response_sha256"]) == 64


@pytest.mark.parametrize(
    ("payload", "exc_type", "match"),
    [
        ("", DataFetchError, "empty CSV"),
        ("No data\n", DataFetchError, "no data"),
        ("Exceeded the daily hits limit", ProviderRateLimitError, "daily hits limit"),
        ("<html><body>Error</body></html>", ProviderContractError, "HTML"),
        ("Date,Open,High,Low,Close\n2026-11-20,1,2,1,2\n", ProviderContractError, "header mismatch"),
        (
            "Date,Open,High,Low,Close,Volume\n2026-11-20,10,12,9,11\n",
            ProviderContractError,
            "columns",
        ),
        (
            "Date,Open,High,Low,Close,Volume\n"
            "2026-11-20,10,12,9,11,100\n"
            "2026-11-20,10,12,9,11,100\n",
            ProviderContractError,
            "duplicate date",
        ),
        (
            "Date,Open,High,Low,Close,Volume\n2026-11-20,0,12,9,11,100\n",
            ProviderContractError,
            "non-positive OHLC",
        ),
        (
            "Date,Open,High,Low,Close,Volume\n2026-11-20,10,12,9,11,-5\n",
            ProviderContractError,
            "negative volume",
        ),
        (
            "Date,Open,High,Low,Close,Volume\n2026-11-20,10,9.5,9,11,100\n",
            ProviderContractError,
            "OHLC envelope",
        ),
        (
            "Date,Open,High,Low,Close,Volume\n2026-11-10,10,12,9,11,100\n",
            DataFetchError,
            "no rows in requested window",
        ),
    ],
)
def test_parse_stooq_csv_fails_closed_on_malformed_or_empty_payloads(
    payload: str, exc_type: type[Exception], match: str
) -> None:
    with pytest.raises(exc_type, match=match):
        parse_stooq_csv(payload, symbol="AAPL", start="2026-11-18", end="2026-11-20")


def test_stooq_adapter_retries_transient_rate_limit_and_paces_requests() -> None:
    attempts = 0
    sleeps: list[float] = []
    now = [100.0]

    def fake_monotonic() -> float:
        return now[0]

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    def flaky_fetch(_url: str) -> bytes:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return b"Exceeded the daily hits limit"
        return VALID_STOOQ_CSV.encode("utf-8")

    adapter = StooqAdapter(
        fetcher=flaky_fetch,
        min_request_interval_seconds=0.25,
        retry_policy=_fast_retry(max_attempts=2),
        sleep=fake_sleep,
        monotonic=fake_monotonic,
    )
    result = adapter.fetch_daily_bars(
        FetchRequest(symbol="AAPL", market="us", start="2026-11-19", end="2026-11-20")
    )
    assert attempts == 2
    assert any(np.isclose(value, 0.25) for value in sleeps)
    assert result.provenance is not None
    assert result.provenance["retry_attempts"] == 2
    assert result.provenance["retry_outcome"] == "succeeded_after_retry"


def test_stooq_provider_catalog_and_tigo_identity_contract() -> None:
    capability = provider_capability("stooq")
    assert capability.source_family == "stooq_public"
    assert capability.independent_group == "stooq_public"
    assert capability.markets == ("us",)
    assert capability.price_mode == "provider_adjusted"
    assert capability.volume_unit == "shares"
    assert capability.amount_unit == "not_reported"
    assert capability.credentialed is False
    assert capability.research_only is True

    contract = validate_selected_pool_provider_identity(
        market="us", symbol="TIGO", provider_symbol="tigo.us"
    )
    assert contract is not None
    assert contract["expected_provider_symbol"] == "TIGO"

    with pytest.raises(ValueError, match="forbidden identity substitution"):
        validate_selected_pool_provider_identity(
            market="us", symbol="TIGO", provider_symbol="tygo.us"
        )
