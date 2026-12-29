from __future__ import annotations

import pandas as pd
import pytest

import scripts.data.resolve_formal_provider_cutoff as module
from scripts.data.resolve_formal_provider_cutoff import resolve_formal_provider_cutoff
from src.data.adapters.base import FetchResult
from src.data.router import RouterAttempt, RouterResponse


@pytest.fixture(autouse=True)
def _no_network_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep retry counts and paths intact but never sleep on fake providers."""
    monkeypatch.setattr(module, "PROBE_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(module, "PROBE_RETRY_DELAY_SECONDS", 0.0)


class FakeRouter:
    def __init__(self, frame: pd.DataFrame | None) -> None:
        self.frame = frame
        self.last_request: dict[str, object] | None = None
        self.requests: list[dict[str, object]] = []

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
        self.last_request = {
            "symbol": symbol,
            "market": market,
            "start": start,
            "end": end,
            "validate": validate,
        }
        self.requests.append(dict(self.last_request))
        if self.frame is None:
            return RouterResponse(
                result=None,
                attempts=[
                    RouterAttempt(
                        provider="yfinance",
                        ok=False,
                        provider_symbol=symbol,
                        error="provider unavailable",
                    )
                ],
            )
        frame = self.frame.copy()
        return RouterResponse(
            result=FetchResult(
                provider="yfinance",
                symbol=symbol,
                market=market,
                start=start,
                end=end,
                df=frame,
                provider_symbol=symbol,
            ),
            attempts=[
                RouterAttempt(
                    provider="yfinance",
                    ok=True,
                    provider_symbol=symbol,
                    rows=len(frame),
                    first_date=str(frame["date"].iloc[0]),
                    last_date=str(frame["date"].iloc[-1]),
                )
            ],
        )


def _frame(*dates: str) -> pd.DataFrame:
    return pd.DataFrame({"date": list(dates)})


def test_published_cutoff_short_circuits_without_any_network() -> None:
    router = FakeRouter(None)  # every network fetch would fail
    payload = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-08-28",
        seed_cutoff="2026-08-27",
        published_cutoff="2026-08-28",
        router=router,  # type: ignore[arg-type]
    )

    assert payload["status"] == "current"
    assert payload["effective_cutoff"] == "2026-08-28"
    assert payload["watermark_source"] == "published_catalog"
    assert payload["lagging_symbols"] == []
    assert payload["blocker"] is None
    assert router.requests == []


def test_published_cutoff_ahead_of_request_reuses_without_network() -> None:
    router = FakeRouter(None)
    payload = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-08-26",
        seed_cutoff="2026-08-25",
        published_cutoff="2026-08-28",
        router=router,  # type: ignore[arg-type]
    )

    assert payload["status"] == "delayed"
    assert payload["effective_cutoff"] == "2026-08-26"
    assert payload["blocker"] is None
    assert router.requests == []


def test_transient_probe_failure_is_retried() -> None:
    class FlakyOnceRouter(FakeRouter):
        def __init__(self) -> None:
            super().__init__(_frame("2026-08-27", "2026-08-28"))
            self.calls = 0

        def fetch_daily_bars(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return RouterResponse(
                    result=None,
                    attempts=[
                        RouterAttempt(
                            provider="yfinance",
                            ok=False,
                            provider_symbol=kwargs["symbol"],
                            error="transient vendor failure",
                        )
                    ],
                )
            return super().fetch_daily_bars(**kwargs)

    router = FlakyOnceRouter()
    payload = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-08-28",
        seed_cutoff="2026-08-27",
        router=router,  # type: ignore[arg-type]
    )

    assert payload["blocker"] is None
    assert payload["status"] == "current"
    assert router.calls > 1


def test_resolver_marks_complete_requested_cutoff_current() -> None:
    payload = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-08-28",
        seed_cutoff="2026-08-27",
        router=FakeRouter(_frame("2026-08-27", "2026-08-28")),  # type: ignore[arg-type]
    )

    assert payload["status"] == "current"
    assert payload["effective_cutoff"] == "2026-08-28"
    assert payload["effective_seed_cutoff"] == "2026-08-27"
    assert payload["lagging_symbols"] == []
    assert payload["blocker"] is None


def test_resolver_marks_provider_wide_one_session_lag_delayed() -> None:
    payload = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-08-28",
        seed_cutoff="2026-08-27",
        router=FakeRouter(_frame("2026-08-27")),  # type: ignore[arg-type]
    )

    assert payload["status"] == "delayed"
    assert payload["observed_cutoff"] == "2026-08-27"
    assert payload["effective_cutoff"] == "2026-08-27"
    assert payload["effective_seed_cutoff"] == "2026-08-26"


def test_cn_resolver_uses_benchmark_watermark_before_admitting_cutoff() -> None:
    router = FakeRouter(_frame("2026-08-31"))
    payload = resolve_formal_provider_cutoff(
        market="cn",
        requested_cutoff="2026-09-01",
        seed_cutoff="2026-08-31",
        router=router,  # type: ignore[arg-type]
    )

    assert router.requests[0] == {
        "symbol": "000300",
        "market": "cn",
        "start": "2026-08-31",
        "end": "2026-09-01",
        "validate": True,
    }
    assert payload["benchmark"] == "000300"
    assert payload["status"] == "delayed"
    assert payload["observed_cutoff"] == "2026-08-31"
    assert payload["effective_cutoff"] == "2026-08-31"
    assert payload["effective_seed_cutoff"] == "2026-08-28"


def test_resolver_blocks_provider_failure() -> None:
    payload = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-08-28",
        seed_cutoff="2026-08-27",
        router=FakeRouter(None),  # type: ignore[arg-type]
    )

    assert payload["status"] == "blocked"
    assert payload["effective_cutoff"] is None
    assert payload["blocker"] == "benchmark provider fetch failed"


def test_resolver_blocks_regression_behind_governed_seed() -> None:
    payload = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-08-28",
        seed_cutoff="2026-08-27",
        router=FakeRouter(_frame("2026-08-26")),  # type: ignore[arg-type]
    )

    assert payload["status"] == "blocked"
    assert payload["observed_cutoff"] == "2026-08-26"
    assert payload["blocker"] == (
        "provider complete-session watermark regressed behind governed seed"
    )


def test_future_rows_cannot_advance_a_provider_cutoff() -> None:
    payload = resolve_formal_provider_cutoff(
        market="cn",
        requested_cutoff="2026-10-21",
        seed_cutoff="2026-10-20",
        router=FakeRouter(_frame("2026-10-20", "2026-10-22")),  # type: ignore[arg-type]
    )
    assert payload["observed_cutoff"] == payload["effective_cutoff"] == "2026-10-20"
    assert payload["status"] == "delayed"
    assert set(payload["member_watermarks"].values()) == {"2026-10-20"}


def test_holiday_probe_starts_at_last_sealed_session() -> None:
    router = FakeRouter(_frame("2026-09-30"))
    payload = resolve_formal_provider_cutoff(
        market="cn",
        requested_cutoff="2026-10-02",
        seed_cutoff="2026-10-01",
        published_cutoff="2026-09-24",
        router=router,  # type: ignore[arg-type]
    )

    assert payload["status"] == "delayed"
    assert payload["effective_cutoff"] == "2026-09-30"
    assert payload["probe_start"] == "2026-09-24"
    assert all(row["start"] == "2026-09-24" for row in router.requests)


def test_holiday_probe_still_blocks_regression_behind_sealed_session() -> None:
    payload = resolve_formal_provider_cutoff(
        market="cn",
        requested_cutoff="2026-10-02",
        seed_cutoff="2026-10-01",
        published_cutoff="2026-09-24",
        router=FakeRouter(_frame("2026-09-23")),  # type: ignore[arg-type]
    )

    assert payload["status"] == "blocked"
    assert payload["effective_cutoff"] is None


def test_member_regression_blocks_even_when_benchmark_is_current() -> None:
    class RegressedMemberRouter(FakeRouter):
        def fetch_daily_bars(self, *, symbol: str, **kwargs):
            self.frame = _frame("2026-09-23" if symbol == "002156" else "2026-09-30")
            return super().fetch_daily_bars(symbol=symbol, **kwargs)

    payload = resolve_formal_provider_cutoff(
        market="cn",
        requested_cutoff="2026-10-02",
        seed_cutoff="2026-10-01",
        published_cutoff="2026-09-24",
        router=RegressedMemberRouter(None),  # type: ignore[arg-type]
    )

    assert payload["status"] == "blocked"
    assert "002156" in payload["blocker"]


class LagRouter(FakeRouter):
    """Benchmark is current but one strategy symbol lags (vendor EOD delay)."""

    def fetch_daily_bars(self, *, symbol: str, **kwargs):
        if symbol == "002156":
            frame = _frame("2026-08-27", "2026-08-30")
        else:
            frame = _frame("2026-08-27", "2026-08-31")
        self.frame = frame
        return super().fetch_daily_bars(symbol=symbol, **kwargs)


def test_cn_probe_lowers_cutoff_when_strategy_symbol_lags() -> None:
    router = LagRouter(_frame("2026-08-31"))
    payload = resolve_formal_provider_cutoff(
        market="cn",
        requested_cutoff="2026-09-01",
        seed_cutoff="2026-08-31",
        router=router,  # type: ignore[arg-type]
    )

    assert payload["status"] == "delayed"
    assert payload["observed_cutoff"] == "2026-08-31"
    assert payload["member_watermarks"]["002156"] == "2026-08-30"
    assert payload["effective_cutoff"] == "2026-08-30"
    # Every member below the requested session is named, including the
    # market-wide one-session lag; 002156 is the extra session behind.
    assert {
        "symbol": "002156",
        "watermark": "2026-08-30",
        "requested": "2026-09-01",
    } in payload["lagging_symbols"]
    assert all(row["watermark"] < "2026-09-01" for row in payload["lagging_symbols"])
    assert payload["blocker"] is None


def test_cn_probe_blocks_when_strategy_symbol_unavailable() -> None:
    class DeadRouter(FakeRouter):
        def fetch_daily_bars(self, *, symbol: str, **kwargs):
            if symbol == "002156":
                return RouterResponse(
                    result=None,
                    attempts=[
                        RouterAttempt(
                            provider="yfinance",
                            ok=False,
                            provider_symbol=symbol,
                            error="provider unavailable",
                        )
                    ],
                )
            return super().fetch_daily_bars(symbol=symbol, **kwargs)

    router = DeadRouter(_frame("2026-08-31"))
    payload = resolve_formal_provider_cutoff(
        market="cn",
        requested_cutoff="2026-09-01",
        seed_cutoff="2026-08-31",
        router=router,  # type: ignore[arg-type]
    )

    assert payload["status"] == "blocked"
    assert payload["effective_cutoff"] is None
    assert "002156" in str(payload["blocker"])


def test_us_probe_covers_full_selected_universe() -> None:
    router = FakeRouter(_frame("2026-08-27", "2026-08-28"))
    payload = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-08-28",
        seed_cutoff="2026-08-27",
        router=router,  # type: ignore[arg-type]
    )

    assert payload["effective_cutoff"] == "2026-08-28"
    probed = [request["symbol"] for request in router.requests]
    assert probed[0] == "QQQ"
    # EA is lifecycle-terminal (taken private 2026-08-04): excluded from the
    # watermark gate, named in terminal_excluded_symbols.
    assert "EA" not in probed
    # Every symbol across benchmark, qqq_rotation contract (QQQ/QQQI/SGOV/TQQQ/VIX/^VXN),
    # and the 86 active US87 members is probed at most once (memoized per run).
    assert len(probed) == len(set(probed))
    assert {"QQQ", "QQQI", "SGOV", "TQQQ", "VIX", "^VXN"}.issubset(set(probed))
    assert len(probed) == 1 + 5 + 86
    assert len(payload["member_watermarks"]) == 86
    assert payload["terminal_excluded_symbols"] == ["EA"]
    assert payload["strategy_cutoffs"]["qqq_rotation"]["status"] == "ready"
    assert payload["strategy_cutoffs"]["qqq_rotation"]["effective_cutoff"] == "2026-08-28"
    assert payload["strategy_cutoffs"]["us_x1_3"]["status"] == "ready"
    assert payload["strategy_cutoffs"]["us_x1_3"]["effective_cutoff"] == "2026-08-28"


def test_terminal_symbols_never_block_the_probe() -> None:
    class DeadEaRouter(FakeRouter):
        def fetch_daily_bars(self, *, symbol: str, **kwargs):
            if symbol == "EA":
                return RouterResponse(
                    result=None,
                    attempts=[
                        RouterAttempt(
                            provider="yfinance",
                            ok=False,
                            provider_symbol=symbol,
                            error="delisted",
                        )
                    ],
                )
            return super().fetch_daily_bars(symbol=symbol, **kwargs)

    router = DeadEaRouter(_frame("2026-08-27", "2026-09-09"))
    payload = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-09-09",
        seed_cutoff="2026-09-08",
        router=router,  # type: ignore[arg-type]
    )

    assert payload["status"] == "current"
    assert payload["effective_cutoff"] == "2026-09-09"
    assert payload["blocker"] is None


def test_us_resolver_names_the_lagging_selected_member() -> None:
    """One lagging selected name must be visible, not only lower the cutoff."""

    class SndkLagRouter(FakeRouter):
        def fetch_daily_bars(self, *, symbol: str, **kwargs):
            if symbol == "SNDK":
                self.frame = _frame("2026-11-18", "2026-11-19")
            else:
                self.frame = _frame("2026-11-18", "2026-11-20")
            return super().fetch_daily_bars(symbol=symbol, **kwargs)

    payload = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-11-20",
        seed_cutoff="2026-11-19",
        router=SndkLagRouter(None),  # type: ignore[arg-type]
    )

    assert payload["status"] == "delayed"
    assert payload["effective_cutoff"] == "2026-11-19"
    assert payload["lagging_symbols"] == [
        {"symbol": "SNDK", "watermark": "2026-11-19", "requested": "2026-11-20"}
    ]
    assert payload["blocker"] is None


def test_us_single_lagging_equity_keeps_qqq_rotation_ready_and_blocks_us_x1_3() -> None:
    """One lagging US87 equity (AXON) must NOT drag down qqq_rotation, while us_x1_3 fails closed."""

    class AxonLagRouter(FakeRouter):
        def fetch_daily_bars(self, *, symbol: str, **kwargs):
            if symbol == "AXON":
                self.frame = _frame("2026-11-18", "2026-11-19")
            else:
                self.frame = _frame("2026-11-18", "2026-11-20")
            return super().fetch_daily_bars(symbol=symbol, **kwargs)

    payload = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-11-20",
        seed_cutoff="2026-11-19",
        router=AxonLagRouter(None),  # type: ignore[arg-type]
    )

    qqq_scope = payload["strategy_cutoffs"]["qqq_rotation"]
    us_scope = payload["strategy_cutoffs"]["us_x1_3"]

    assert qqq_scope["status"] == "ready"
    assert qqq_scope["effective_cutoff"] == "2026-11-20"
    assert qqq_scope["lagging_symbols"] == []
    assert qqq_scope["blocker"] is None
    assert set(qqq_scope["required_symbols"]) == {"QQQ", "QQQI", "SGOV", "TQQQ", "VIX", "^VXN"}

    assert us_scope["status"] == "blocked"
    assert us_scope["effective_cutoff"] == "2026-11-19"
    assert us_scope["lagging_symbols"] == ["AXON@2026-11-19"]
    assert "AXON" in us_scope["required_symbols"]
    assert "EA" in us_scope["terminal_excluded_symbols"]


def test_us_single_unavailable_equity_keeps_qqq_rotation_ready() -> None:
    """When one US87 equity (AAOI) fails outright, qqq_rotation still reports ready."""

    class DeadAaoiRouter(FakeRouter):
        def fetch_daily_bars(self, *, symbol: str, **kwargs):
            if symbol == "AAOI":
                return RouterResponse(
                    result=None,
                    attempts=[
                        RouterAttempt(
                            provider="yfinance",
                            ok=False,
                            provider_symbol=symbol,
                            error="empty data",
                        )
                    ],
                )
            self.frame = _frame("2026-11-19", "2026-11-20")
            return super().fetch_daily_bars(symbol=symbol, **kwargs)

    payload = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-11-20",
        seed_cutoff="2026-11-19",
        router=DeadAaoiRouter(None),  # type: ignore[arg-type]
    )

    assert payload["status"] == "blocked"
    assert payload["effective_cutoff"] is None
    assert "AAOI" in str(payload["blocker"])

    qqq_scope = payload["strategy_cutoffs"]["qqq_rotation"]
    us_scope = payload["strategy_cutoffs"]["us_x1_3"]
    assert qqq_scope["status"] == "ready"
    assert qqq_scope["effective_cutoff"] == "2026-11-20"
    assert us_scope["status"] == "blocked"
    assert us_scope["effective_cutoff"] is None
    assert us_scope["lagging_symbols"] == ["AAOI@missing"]
    assert us_scope["failed_symbols"] == ["AAOI"]


def test_us_probe_recovers_via_stooq_fallback_when_yfinance_fails() -> None:
    """Bounded US fallback adapter recovers a single-symbol Yahoo empty response during probing."""

    from src.data.adapters.base import DataFetchError
    from src.data.adapters.stooq_adapter import StooqAdapter
    from src.data.provider_retry import RetryPolicy
    from src.data.router import MarketDataRouter

    def _valid_bars(dates: tuple[str, ...]) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "date": pd.to_datetime(list(dates)),
                "open": [100.0] * len(dates),
                "high": [102.0] * len(dates),
                "low": [99.0] * len(dates),
                "close": [101.0] * len(dates),
                "volume": [1000.0] * len(dates),
                "amount": [101000.0] * len(dates),
                "factor": [1.0] * len(dates),
            }
        )

    class FlakyYahoo:
        name = "yfinance"

        def fetch_daily_bars(self, req):
            if req.symbol == "AXON":
                raise DataFetchError("empty data for AXON")
            return FetchResult(
                provider="yfinance",
                symbol=req.symbol,
                market=req.market,
                start=req.start,
                end=req.end,
                df=_valid_bars(("2026-11-19", "2026-11-20")),
                provider_symbol=req.symbol,
            )

    class StubCboe:
        name = "cboe_public"

        def fetch_daily_bars(self, req):
            return FetchResult(
                provider="cboe_public",
                symbol=req.symbol,
                market=req.market,
                start=req.start,
                end=req.end,
                df=_valid_bars(("2026-11-19", "2026-11-20")),
                provider_symbol="VIX",
            )

    stooq_urls: list[str] = []

    def fake_stooq_fetch(url: str) -> bytes:
        stooq_urls.append(url)
        return (
            b"Date,Open,High,Low,Close,Volume\n"
            b"2026-11-19,100.0,102.0,99.0,101.0,1000\n"
            b"2026-11-20,101.0,103.0,100.0,102.0,1100\n"
        )

    stooq = StooqAdapter(
        fetcher=fake_stooq_fetch,
        min_request_interval_seconds=0.0,
        retry_policy=RetryPolicy(
            max_attempts=1, base_delay_seconds=0.0, max_delay_seconds=0.0, jitter_ratio=0.0
        ),
    )
    router = MarketDataRouter(
        adapters=[FlakyYahoo(), stooq, StubCboe()],  # type: ignore[list-item]
        policy={"us": ["yfinance", "stooq"], "us:VIX": ["cboe_public"]},
        cache_ttl_seconds=300.0,
    )

    payload = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-11-20",
        seed_cutoff="2026-11-19",
        router=router,
    )

    assert payload["status"] == "current"
    assert payload["effective_cutoff"] == "2026-11-20"
    assert payload["member_watermarks"]["AXON"] == "2026-11-20"
    assert payload["strategy_cutoffs"]["qqq_rotation"]["status"] == "ready"
    assert payload["strategy_cutoffs"]["us_x1_3"]["status"] == "ready"
    assert any("s=axon.us" in url for url in stooq_urls)


def test_us_lagging_vxn_blocks_qqq_rotation_without_blocking_us_x1_3() -> None:
    """^VXN is contract-required for qqq_rotation; lagging ^VXN must block qqq_rotation."""

    class LaggingVxnRouter(FakeRouter):
        def fetch_daily_bars(self, *, symbol: str, **kwargs):
            if symbol == "^VXN":
                self.frame = _frame("2026-11-18", "2026-11-19")
            else:
                self.frame = _frame("2026-11-18", "2026-11-20")
            return super().fetch_daily_bars(symbol=symbol, **kwargs)

    payload = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-11-20",
        seed_cutoff="2026-11-19",
        router=LaggingVxnRouter(None),  # type: ignore[arg-type]
    )

    qqq_scope = payload["strategy_cutoffs"]["qqq_rotation"]
    us_scope = payload["strategy_cutoffs"]["us_x1_3"]
    assert qqq_scope["status"] == "blocked"
    assert qqq_scope["effective_cutoff"] == "2026-11-19"
    assert qqq_scope["lagging_symbols"] == ["^VXN@2026-11-19"]
    assert us_scope["status"] == "ready"
    assert us_scope["effective_cutoff"] == "2026-11-20"


def test_us_unavailable_equity_with_published_cutoff_falls_back_delayed_and_exits_zero(
    tmp_path,
    monkeypatch,
) -> None:
    """When 1 US87 equity fails outright but published_cutoff exists and qqq_rotation is ready,
    return delayed at published_cutoff (exit 0) so qqq_rotation can advance while us_x1_3 stays blocked;
    benchmark failure or all-strategies-blocked still fails closed (exit 1).
    """

    import json
    import sys

    class DeadAaoiRouter(FakeRouter):
        def fetch_daily_bars(self, *, symbol: str, **kwargs):
            if symbol == "AAOI":
                return RouterResponse(
                    result=None,
                    attempts=[
                        RouterAttempt(
                            provider="yfinance",
                            ok=False,
                            provider_symbol=symbol,
                            error="empty data",
                        )
                    ],
                )
            self.frame = _frame("2026-11-19", "2026-11-20")
            return super().fetch_daily_bars(symbol=symbol, **kwargs)

    out_json = tmp_path / "readiness.json"
    gh_out = tmp_path / "gh_output.txt"
    monkeypatch.setattr(module, "build_hardened_router", lambda _market: DeadAaoiRouter(None))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "resolve_formal_provider_cutoff.py",
            "--market",
            "us",
            "--requested-cutoff",
            "2026-11-20",
            "--seed-cutoff",
            "2026-11-19",
            "--published-cutoff",
            "2026-11-19",
            "--output",
            str(out_json),
            "--github-output",
            str(gh_out),
        ],
    )
    rc = module.main()
    assert rc == 0

    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["status"] == "delayed"
    assert payload["effective_cutoff"] == "2026-11-19"
    assert payload["published_cutoff"] == "2026-11-19"
    assert payload["failed_symbols"] == ["AAOI"]
    assert "AAOI" in str(payload["blocker"])
    assert payload["strategy_cutoffs"]["qqq_rotation"]["status"] == "ready"
    assert payload["strategy_cutoffs"]["qqq_rotation"]["effective_cutoff"] == "2026-11-20"
    assert payload["strategy_cutoffs"]["us_x1_3"]["status"] == "blocked"
    assert payload["strategy_cutoffs"]["us_x1_3"]["effective_cutoff"] is None
    assert payload["strategy_cutoffs"]["us_x1_3"]["lagging_symbols"] == ["AAOI@missing"]

    gh_text = gh_out.read_text(encoding="utf-8")
    assert "provider_status=delayed\n" in gh_text
    assert "effective_cutoff=2026-11-19\n" in gh_text

    # Benchmark failure STILL exits 1 fail-closed even with published_cutoff set.
    out_bench = tmp_path / "readiness_bench.json"
    monkeypatch.setattr(module, "build_hardened_router", lambda _market: FakeRouter(None))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "resolve_formal_provider_cutoff.py",
            "--market",
            "us",
            "--requested-cutoff",
            "2026-11-20",
            "--seed-cutoff",
            "2026-11-19",
            "--published-cutoff",
            "2026-11-19",
            "--output",
            str(out_bench),
        ],
    )
    assert module.main() == 1
    bench_payload = json.loads(out_bench.read_text(encoding="utf-8"))
    assert bench_payload["status"] == "blocked"
    assert bench_payload["effective_cutoff"] is None

    # All strategies blocked (AAOI + ^VXN both fail) STILL exits 1 fail-closed.
    class DeadBothRouter(FakeRouter):
        def fetch_daily_bars(self, *, symbol: str, **kwargs):
            if symbol in {"AAOI", "^VXN"}:
                return RouterResponse(
                    result=None,
                    attempts=[
                        RouterAttempt(
                            provider="yfinance",
                            ok=False,
                            provider_symbol=symbol,
                            error="empty data",
                        )
                    ],
                )
            self.frame = _frame("2026-11-19", "2026-11-20")
            return super().fetch_daily_bars(symbol=symbol, **kwargs)

    out_both = tmp_path / "readiness_both.json"
    monkeypatch.setattr(module, "build_hardened_router", lambda _market: DeadBothRouter(None))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "resolve_formal_provider_cutoff.py",
            "--market",
            "us",
            "--requested-cutoff",
            "2026-11-20",
            "--seed-cutoff",
            "2026-11-19",
            "--published-cutoff",
            "2026-11-19",
            "--output",
            str(out_both),
        ],
    )
    assert module.main() == 1
    both_payload = json.loads(out_both.read_text(encoding="utf-8"))
    assert both_payload["status"] == "blocked"
    assert both_payload["effective_cutoff"] is None


def test_christmas_reuses_latest_verified_session_without_probing() -> None:
    from datetime import datetime, timezone
    from src.research.market_session_clock import completed_market_date

    now = datetime(2026, 12, 28, 17, 18, tzinfo=timezone.utc)
    cutoff = completed_market_date("us", now.date().isoformat(), now_utc=now)
    router = FakeRouter(None)
    receipt = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff=cutoff,
        seed_cutoff="2026-12-23",
        published_cutoff="2026-12-24",
        router=router,  # type: ignore[arg-type]
    )
    assert receipt["status"] == "current"
    assert receipt["effective_cutoff"] == "2026-12-24"
    assert receipt["effective_seed_cutoff"] == "2026-12-23"
    assert receipt["watermark_source"] == "published_catalog"
    assert not router.requests


def test_us_benchmark_at_sealed_seed_does_not_probe_or_certify_members() -> None:
    router = FakeRouter(_frame("2026-12-24", "2026-12-29"))
    receipt = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-12-28",
        seed_cutoff="2026-12-24",
        published_cutoff="2026-12-24",
        router=router,  # type: ignore[arg-type]
    )
    assert [r["symbol"] for r in router.requests] == ["QQQ"]
    assert receipt["status"] == "delayed"
    assert receipt["effective_cutoff"] == receipt["observed_cutoff"] == "2026-12-24"
    assert receipt["effective_seed_cutoff"] == "2026-12-23"
    assert receipt["member_probes_skipped"] and not receipt["member_watermarks"]
    assert receipt["lagging_symbols"] == [
        {"symbol": "QQQ", "watermark": "2026-12-24", "requested": "2026-12-28"}
    ]
    scopes = receipt["strategy_cutoffs"]
    assert set(scopes) == {"qqq_rotation", "us_x1_3"}
    for row in scopes.values():
        assert row["status"] == "blocked" and row["blocker"]
        assert row["effective_cutoff"] == "2026-12-24"
        assert row["watermarks"] == {"QQQ": "2026-12-24"}
        assert row["lagging_symbols"] == ["QQQ@2026-12-24"]
        assert not row["failed_symbols"] and len(row["required_symbols"]) > 1


@pytest.mark.parametrize("scope_mode", ["other_benchmark", "empty", "no_seal", "older_seed"])
def test_lagging_benchmark_alone_cannot_shortcut_independent_contracts(
    monkeypatch: pytest.MonkeyPatch, scope_mode: str
) -> None:
    if scope_mode in {"other_benchmark", "empty"}:
        specs = {}
        if scope_mode == "other_benchmark":
            specs["other"] = dict(
                strategy_id="other", model_version_id="x", contract="test", symbols=["AAPL"]
            )
        monkeypatch.setattr(module, "_strategy_scope_specs", lambda *args: specs)

    class SeparateWatermarks(FakeRouter):
        def fetch_daily_bars(self, **kwargs) -> RouterResponse:
            self.frame = _frame("2026-12-24" if kwargs["symbol"] == "QQQ" else "2026-12-28")
            return super().fetch_daily_bars(**kwargs)

    router = SeparateWatermarks(None)
    receipt = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-12-28",
        seed_cutoff="2026-12-23" if scope_mode == "older_seed" else "2026-12-24",
        published_cutoff=None if scope_mode == "no_seal" else "2026-12-24",
        router=router,  # type: ignore[arg-type]
    )
    assert len(router.requests) > 80 and not receipt.get("member_probes_skipped")
    assert receipt["effective_cutoff"] == "2026-12-24"
    assert receipt["member_watermarks"]["AAPL"] == "2026-12-28"
    if scope_mode == "other_benchmark":
        assert receipt["strategy_cutoffs"]["other"]["status"] == "ready"


def test_provider_before_last_publication_is_blocked_even_with_an_older_seed() -> None:
    router = FakeRouter(_frame("2026-12-23"))
    receipt = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-12-28",
        seed_cutoff="2026-12-23",
        published_cutoff="2026-12-24",
        router=router,  # type: ignore[arg-type]
    )
    assert receipt["status"] == "blocked" and receipt["effective_cutoff"] is None
    assert all(s["status"] == "blocked" for s in receipt["strategy_cutoffs"].values())
    assert len(router.requests) == 1


def test_benchmark_lag_during_a_multi_session_backfill_still_probes_members() -> None:
    router = FakeRouter(_frame("2026-12-23"))
    receipt = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-12-28",
        seed_cutoff="2026-12-23",
        published_cutoff="2026-12-23",
        router=router,  # type: ignore[arg-type]
    )
    assert len(router.requests) > 80 and not receipt.get("member_probes_skipped")
    assert receipt["status"] == "delayed" and receipt["member_watermarks"]


def test_current_benchmark_does_not_assert_stock_coverage_without_probing() -> None:
    router = FakeRouter(_frame("2026-12-28"))
    receipt = resolve_formal_provider_cutoff(
        market="us",
        requested_cutoff="2026-12-28",
        seed_cutoff="2026-12-24",
        published_cutoff="2026-12-24",
        router=router,  # type: ignore[arg-type]
    )
    assert len(router.requests) > 80 and not receipt.get("member_probes_skipped")
    assert receipt["status"] == "current"
    assert all(s["status"] == "ready" for s in receipt["strategy_cutoffs"].values())


@pytest.mark.parametrize("scenario", ["sealed", "current", "regressed", "backfill", "unsealed"])
def test_cn_member_probe_shortcut_only_retains_a_sealed_prior_session(
    scenario: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    members = ["002156", "002281", "002463", "002594", "515180"]
    monkeypatch.setattr(module, "_strategy_probe_symbols", lambda *_: members)

    class Probe(FakeRouter):
        def fetch_daily_bars(self, *, symbol: str, **kwargs):
            date = "2026-12-29"
            if scenario == "regressed" and symbol == members[0]:
                date = "2026-12-25"
            if scenario != "current" and symbol == members[1]:
                date = "2026-12-28"
            self.frame = _frame(date)
            return super().fetch_daily_bars(symbol=symbol, **kwargs)

    router = Probe(None)
    r = resolve_formal_provider_cutoff(
        market="cn",
        requested_cutoff="2026-12-29",
        seed_cutoff="2026-12-25" if scenario == "backfill" else "2026-12-28",
        published_cutoff=None if scenario == "unsealed" else "2026-12-28",
        router=router,  # type: ignore[arg-type]
    )
    if scenario == "sealed":
        assert [x["symbol"] for x in router.requests] == ["000300", *members[:2]]
        assert r["status"] == "delayed"
        assert r["effective_cutoff"] == r["published_cutoff"] == "2026-12-28"
        assert r["effective_seed_cutoff"] == "2026-12-25"
        assert r["member_probes_skipped"] and r["unprobed_symbols"] == members[2:]
        assert r["member_watermarks"] == {"002156": "2026-12-29", "002281": "2026-12-28"}
        assert r["lagging_symbols"] == [
            {"symbol": "002281", "watermark": "2026-12-28", "requested": "2026-12-29"}
        ]
    else:
        assert len(router.requests) == len(members) + 1
        assert not r.get("member_probes_skipped")
        if scenario == "regressed":
            assert r["status"] == "blocked" and r["effective_cutoff"] is None
        elif scenario == "current":
            assert r["status"] == "current" and r["effective_cutoff"] == "2026-12-29"
        else:
            assert r["status"] == "delayed"
