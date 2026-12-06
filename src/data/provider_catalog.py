from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class ProviderCapability:
    """Machine-readable semantics for one market-data adapter.

    ``source_family`` identifies the upstream data source. Two adapters that
    share a source family are alternate transports, not independent evidence.
    """

    name: str
    source_family: str
    independent_group: str
    markets: tuple[str, ...]
    price_mode: str
    volume_unit: str
    amount_unit: str
    corporate_actions: bool
    trade_calendar: bool
    credential_env: str | None = None
    research_only: bool = True
    usage_note: str = ""

    @property
    def credentialed(self) -> bool:
        return self.credential_env is not None

    @property
    def available(self) -> bool:
        if self.credential_env is None:
            return True
        return bool(os.getenv(self.credential_env, "").strip())

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["markets"] = list(self.markets)
        payload["credentialed"] = self.credentialed
        payload["available"] = self.available
        return payload


_PROVIDER_CATALOG: dict[str, ProviderCapability] = {
    "tushare": ProviderCapability(
        name="tushare",
        source_family="tushare_pro",
        independent_group="tushare_pro",
        markets=("cn",),
        price_mode="raw_plus_adjustment_factor",
        volume_unit="shares",
        amount_unit="CNY",
        corporate_actions=True,
        trade_calendar=True,
        credential_env="TUSHARE_TOKEN",
        usage_note="Credentialed managed CN source; token permissions determine endpoint access.",
    ),
    "akshare_sina": ProviderCapability(
        name="akshare_sina",
        source_family="sina_finance",
        independent_group="sina_finance",
        markets=("cn",),
        price_mode="qfq_adjusted",
        volume_unit="shares",
        amount_unit="CNY",
        corporate_actions=False,
        trade_calendar=False,
        usage_note=(
            "Independent public Sina transport through AKShare; throttled because "
            "repeated requests can trigger temporary IP blocking."
        ),
    ),
    "akshare": ProviderCapability(
        name="akshare",
        source_family="eastmoney",
        independent_group="eastmoney",
        markets=("cn",),
        price_mode="qfq_adjusted",
        # CN stocks are normalized from provider lots to the canonical share
        # unit; the CN ETF/fund endpoint retains provider lots because the
        # governed ETF series is on the lot basis. The exact basis for a given
        # record is recorded in its source provenance ``volume_basis``.
        volume_unit="shares_stock_lots_fund",
        amount_unit="CNY",
        corporate_actions=False,
        trade_calendar=False,
        usage_note=(
            "Public Eastmoney transport through AKShare; endpoint stability is "
            "not guaranteed. A-share volume is normalized to shares, while the "
            "CN ETF/fund endpoint keeps provider-reported lots (1 lot = 100 "
            "shares) to match the governed ETF series."
        ),
    ),
    "akshare_sina_fund": ProviderCapability(
        name="akshare_sina_fund",
        source_family="sina_finance",
        independent_group="sina_finance",
        markets=("cn",),
        price_mode="raw_unadjusted",
        volume_unit="lots",
        amount_unit="CNY",
        corporate_actions=False,
        trade_calendar=False,
        usage_note=(
            "Independent Sina ETF/fund history transport used only after the "
            "Eastmoney fund endpoint exhausts bounded retries. Prices are "
            "provider-reported raw (no adjustment parameter). Sina reports "
            "volume in shares and amount in CNY; volume is normalized to the "
            "governed lot basis (shares / 100, 1 lot = 100 shares) and amount "
            "stays provider-reported CNY. The refresh validates the normalized "
            "lots against the sealed governed overlap at 0.001 relative "
            "tolerance and fails closed on drift."
        ),
    ),
    "efinance": ProviderCapability(
        name="efinance",
        source_family="eastmoney",
        independent_group="eastmoney",
        markets=("cn",),
        price_mode="qfq_adjusted",
        volume_unit="shares",
        amount_unit="CNY",
        corporate_actions=False,
        trade_calendar=False,
        usage_note="Alternate Eastmoney transport; not independent corroboration for AKShare.",
    ),
    "baostock": ProviderCapability(
        name="baostock",
        source_family="baostock",
        independent_group="baostock",
        markets=("cn",),
        price_mode="raw_unadjusted",
        volume_unit="shares",
        amount_unit="CNY",
        corporate_actions=False,
        trade_calendar=False,
        usage_note="Independent historical fallback with bounded socket behaviour.",
    ),
    "tencent_qfq_history": ProviderCapability(
        name="tencent_qfq_history",
        source_family="tencent_finance",
        independent_group="tencent_finance",
        markets=("cn",),
        price_mode="qfq_adjusted",
        volume_unit="provider_reported",
        amount_unit="synthetic_adjusted_close_times_volume",
        corporate_actions=False,
        trade_calendar=False,
        usage_note=(
            "Credential-free paginated Tencent qfq history used only after earlier "
            "CN sources fail; synthetic amount is not reported turnover."
        ),
    ),
    "tiingo": ProviderCapability(
        name="tiingo",
        source_family="tiingo_eod",
        independent_group="tiingo_eod",
        markets=("us",),
        price_mode="adjusted_ohlcv_with_raw_and_action_fields",
        volume_unit="shares",
        amount_unit="synthetic_adjusted_close_times_volume",
        corporate_actions=True,
        trade_calendar=False,
        credential_env="TIINGO_API_TOKEN",
        research_only=True,
        usage_note=(
            "Credentialed professional US EOD source with adjusted and raw OHLCV, "
            "cash-distribution and split-factor fields. Subscription terms apply."
        ),
    ),
    "twelve_data": ProviderCapability(
        name="twelve_data",
        source_family="twelve_data",
        independent_group="twelve_data",
        markets=("us",),
        price_mode="adjusted_ohlcv",
        volume_unit="shares",
        amount_unit="synthetic_adjusted_close_times_volume",
        corporate_actions=True,
        trade_calendar=False,
        credential_env="TWELVE_DATA_API_TOKEN",
        research_only=True,
        usage_note=(
            "Independent free-tier US daily source using adjust=all. Outputs are "
            "internal-use only: the free tier is personal, non-commercial and "
            "prohibits redistribution, and it never sets professional_source_ready."
        ),
    ),
    "polygon": ProviderCapability(
        name="polygon",
        source_family="polygon_sip",
        independent_group="polygon_sip",
        markets=("us",),
        price_mode="adjusted_daily_aggregates",
        volume_unit="shares",
        amount_unit="synthetic_adjusted_close_times_volume",
        corporate_actions=True,
        trade_calendar=False,
        credential_env="POLYGON_API_KEY",
        research_only=True,
        usage_note=(
            "Credentialed independent US SIP aggregate and reference source. "
            "Plan history and recency limits apply."
        ),
    ),
    "cboe_public": ProviderCapability(
        name="cboe_public",
        source_family="cboe_public",
        independent_group="cboe_public",
        markets=("us",),
        price_mode="index_level_unadjusted",
        volume_unit="not_applicable_index",
        amount_unit="not_applicable_index",
        corporate_actions=False,
        trade_calendar=False,
        research_only=True,
        usage_note=(
            "CBOE public VIX historical CSV (no key). Index levels only: volume "
            "and amount are explicitly not applicable. CBOE states the data is "
            "compiled for convenience without an explicit redistribution grant; "
            "retain attribution, keep it local and make no licence claim."
        ),
    ),
    "stooq": ProviderCapability(
        name="stooq",
        source_family="stooq_public",
        independent_group="stooq_public",
        markets=("us",),
        price_mode="provider_adjusted",
        volume_unit="shares",
        amount_unit="not_reported",
        corporate_actions=True,
        trade_calendar=False,
        research_only=True,
        usage_note=(
            "Credential-free independent US daily EOD CSV fallback; amount/VWAP "
            "is not reported (amount_is_reported=False) and is never fabricated "
            "from close * volume."
        ),
    ),
    "alpaca_sip": ProviderCapability(
        name="alpaca_sip",
        source_family="alpaca_sip",
        independent_group="alpaca_sip",
        markets=("us",),
        price_mode="sip_adjusted_all_daily_bars",
        volume_unit="shares",
        amount_unit="derived_reported_vwap_times_reported_volume",
        corporate_actions=True,
        trade_calendar=False,
        credential_env="APCA_API_KEY_ID",
        research_only=True,
        usage_note=(
            "Optional credentialed US SIP daily bars fallback (requires both "
            "APCA_API_KEY_ID and APCA_API_SECRET_KEY)."
        ),
    ),
    "yfinance": ProviderCapability(
        name="yfinance",
        source_family="yahoo_finance",
        independent_group="yahoo_finance",
        markets=("cn", "hk", "us"),
        price_mode="provider_adjusted",
        volume_unit="shares",
        amount_unit="synthetic_close_times_volume",
        corporate_actions=True,
        trade_calendar=False,
        research_only=True,
        usage_note="Research/personal-use fallback; synthetic amount is not reported turnover.",
    ),
}


def provider_capability(name: str) -> ProviderCapability:
    key = str(name or "").strip().lower()
    if key in _PROVIDER_CATALOG:
        return _PROVIDER_CATALOG[key]
    return ProviderCapability(
        name=key or "unknown",
        source_family=key or "unknown",
        independent_group=key or "unknown",
        markets=(),
        price_mode="unknown",
        volume_unit="unknown",
        amount_unit="unknown",
        corporate_actions=False,
        trade_calendar=False,
        usage_note="Unregistered provider; no promotion claim is permitted.",
    )


def provider_manifest_entry(name: str) -> dict[str, Any]:
    return provider_capability(name).to_dict()


def independent_provider_names(names: list[str]) -> list[str]:
    """Return the first provider from each independent upstream group."""

    selected: list[str] = []
    seen: set[str] = set()
    for name in names:
        capability = provider_capability(name)
        if capability.independent_group in seen:
            continue
        seen.add(capability.independent_group)
        selected.append(capability.name)
    return selected
