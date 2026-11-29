from __future__ import annotations

import pandas as pd

from scripts.data.resolve_formal_provider_cutoff import resolve_formal_provider_cutoff
from src.data.adapters.base import FetchResult
from src.data.router import RouterAttempt, RouterResponse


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


def test_published_cutoff_short_circuits_without_any_network(monkeypatch) -> None:
    import scripts.data.resolve_formal_provider_cutoff as module

    monkeypatch.setattr(module, "PROBE_DELAY_SECONDS", 0.0)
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


def test_published_cutoff_ahead_of_request_reuses_without_network(monkeypatch) -> None:
    import scripts.data.resolve_formal_provider_cutoff as module

    monkeypatch.setattr(module, "PROBE_DELAY_SECONDS", 0.0)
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


def test_transient_probe_failure_is_retried(monkeypatch) -> None:
    import scripts.data.resolve_formal_provider_cutoff as module

    monkeypatch.setattr(module, "PROBE_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(module, "PROBE_RETRY_DELAY_SECONDS", 0.0)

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


def test_resolver_marks_complete_requested_cutoff_current(monkeypatch) -> None:
    import scripts.data.resolve_formal_provider_cutoff as module

    monkeypatch.setattr(module, "PROBE_DELAY_SECONDS", 0.0)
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


def test_resolver_marks_provider_wide_one_session_lag_delayed(monkeypatch) -> None:
    import scripts.data.resolve_formal_provider_cutoff as module

    monkeypatch.setattr(module, "PROBE_DELAY_SECONDS", 0.0)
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


def test_cn_resolver_uses_benchmark_watermark_before_admitting_cutoff(
    monkeypatch,
) -> None:
    import scripts.data.resolve_formal_provider_cutoff as module

    monkeypatch.setattr(module, "PROBE_DELAY_SECONDS", 0.0)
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


def test_future_rows_cannot_advance_a_provider_cutoff(monkeypatch) -> None:
    import scripts.data.resolve_formal_provider_cutoff as module

    monkeypatch.setattr(module, "PROBE_DELAY_SECONDS", 0.0)
    payload = resolve_formal_provider_cutoff(
        market="cn", requested_cutoff="2026-10-21", seed_cutoff="2026-10-20",
        router=FakeRouter(_frame("2026-10-20", "2026-10-22")),  # type: ignore[arg-type]
    )
    assert payload["observed_cutoff"] == payload["effective_cutoff"] == "2026-10-20"
    assert payload["status"] == "delayed"
    assert set(payload["member_watermarks"].values()) == {"2026-10-20"}


def test_holiday_probe_starts_at_last_sealed_session(monkeypatch) -> None:
    import scripts.data.resolve_formal_provider_cutoff as module

    monkeypatch.setattr(module, "PROBE_DELAY_SECONDS", 0.0)
    router = FakeRouter(_frame("2026-09-30"))
    payload = resolve_formal_provider_cutoff(
        market="cn", requested_cutoff="2026-10-02", seed_cutoff="2026-10-01",
        published_cutoff="2026-09-24", router=router,  # type: ignore[arg-type]
    )

    assert payload["status"] == "delayed"
    assert payload["effective_cutoff"] == "2026-09-30"
    assert payload["probe_start"] == "2026-09-24"
    assert all(row["start"] == "2026-09-24" for row in router.requests)


def test_holiday_probe_still_blocks_regression_behind_sealed_session(monkeypatch) -> None:
    import scripts.data.resolve_formal_provider_cutoff as module

    monkeypatch.setattr(module, "PROBE_DELAY_SECONDS", 0.0)
    payload = resolve_formal_provider_cutoff(
        market="cn", requested_cutoff="2026-10-02", seed_cutoff="2026-10-01",
        published_cutoff="2026-09-24",
        router=FakeRouter(_frame("2026-09-23")),  # type: ignore[arg-type]
    )

    assert payload["status"] == "blocked"
    assert payload["effective_cutoff"] is None


def test_member_regression_blocks_even_when_benchmark_is_current(monkeypatch) -> None:
    import scripts.data.resolve_formal_provider_cutoff as module

    monkeypatch.setattr(module, "PROBE_DELAY_SECONDS", 0.0)

    class RegressedMemberRouter(FakeRouter):
        def fetch_daily_bars(self, *, symbol: str, **kwargs):
            self.frame = _frame("2026-09-23" if symbol == "002156" else "2026-09-30")
            return super().fetch_daily_bars(symbol=symbol, **kwargs)

    payload = resolve_formal_provider_cutoff(
        market="cn", requested_cutoff="2026-10-02", seed_cutoff="2026-10-01",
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


def test_cn_probe_lowers_cutoff_when_strategy_symbol_lags(
    monkeypatch,
) -> None:
    import scripts.data.resolve_formal_provider_cutoff as module

    monkeypatch.setattr(module, "PROBE_DELAY_SECONDS", 0.0)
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


def test_cn_probe_blocks_when_strategy_symbol_unavailable(
    monkeypatch,
) -> None:
    import scripts.data.resolve_formal_provider_cutoff as module

    monkeypatch.setattr(module, "PROBE_DELAY_SECONDS", 0.0)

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


def test_us_probe_covers_full_selected_universe(monkeypatch) -> None:
    import scripts.data.resolve_formal_provider_cutoff as module

    monkeypatch.setattr(module, "PROBE_DELAY_SECONDS", 0.0)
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
    assert len(probed) == 1 + 86
    assert len(payload["member_watermarks"]) == 86
    assert payload["terminal_excluded_symbols"] == ["EA"]


def test_terminal_symbols_never_block_the_probe(monkeypatch) -> None:
    import scripts.data.resolve_formal_provider_cutoff as module

    monkeypatch.setattr(module, "PROBE_DELAY_SECONDS", 0.0)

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


def test_us_resolver_names_the_lagging_selected_member(monkeypatch) -> None:
    """One lagging selected name must be visible, not only lower the cutoff."""

    import scripts.data.resolve_formal_provider_cutoff as module

    monkeypatch.setattr(module, "PROBE_DELAY_SECONDS", 0.0)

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
