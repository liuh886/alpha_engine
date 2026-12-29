import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml

import scripts.data.refresh_selected_pool_prices as module
from src.data.adapters.base import FetchResult
from src.data.router import MarketDataRouter, RouterAttempt, RouterResponse


def _frame(
    multiplier: float = 1.0,
    dates: tuple[str, ...] = ("2021-01-04", "2021-01-05"),
) -> pd.DataFrame:
    size = len(dates)
    opens = [10.0 + index for index in range(size)]
    return pd.DataFrame(
        {
            "date": list(dates),
            "open": opens,
            "high": [value + 1.0 for value in opens],
            "low": [value - 1.0 for value in opens],
            "close": [value + 0.5 for value in opens],
            "volume": [100.0 + 20.0 * index for index in range(size)],
            "amount": [1000.0 + 320.0 * index for index in range(size)],
            "factor": [multiplier] * size,
        }
    )


def _write_csv(path: Path, frame: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(path, index=False, lineterminator="\n")


class FakeRouter:
    def __init__(self, frames: dict[str, pd.DataFrame]) -> None:
        self.frames = frames
        self.calls: list[tuple[str, str, str | None]] = []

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
        del validate, prefer_complete_end
        self.calls.append((symbol, start, end))
        frame = self.frames.get(symbol)
        if frame is None:
            return RouterResponse(
                result=None,
                attempts=[
                    RouterAttempt(
                        provider="fake",
                        ok=False,
                        provider_symbol=symbol,
                        error="missing fixture",
                    )
                ],
            )
        return RouterResponse(
            result=FetchResult(
                provider="fake",
                symbol=symbol,
                market=market,
                start=start,
                end=end,
                df=frame.copy(),
                provider_symbol=symbol,
            ),
            attempts=[
                RouterAttempt(
                    provider="fake",
                    ok=True,
                    provider_symbol=symbol,
                    rows=len(frame),
                    first_date=str(frame["date"].iloc[0]),
                    last_date=str(frame["date"].iloc[-1]),
                )
            ],
        )


class SequenceRouter:
    def __init__(self, frames: list[pd.DataFrame], provider: str = "fake") -> None:
        self.frames = list(frames)
        self.provider = provider
        self.calls = 0
        self.requests: list[tuple[str, str, str | None]] = []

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
        del validate, prefer_complete_end
        frame = self.frames[min(self.calls, len(self.frames) - 1)].copy()
        self.calls += 1
        self.requests.append((symbol, start, end))
        return RouterResponse(
            result=FetchResult(
                provider=self.provider,
                symbol=symbol,
                market=market,
                start=start,
                end=end,
                df=frame,
                provider_symbol=symbol,
            ),
            attempts=[
                RouterAttempt(
                    provider="fake",
                    ok=True,
                    provider_symbol=symbol,
                    rows=len(frame),
                    first_date=str(frame["date"].iloc[0]),
                    last_date=str(frame["date"].iloc[-1]),
                )
            ],
        )


def _prepare_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    pool = tmp_path / "pool.yaml"
    pool.write_text(
        yaml.safe_dump(
            {
                "market": "cn",
                "candidate_count": 2,
                "symbols": ["000001", "000002"],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        module,
        "resolve_selected_pool",
        lambda *args, **kwargs: SimpleNamespace(
            pool_id="test_cn_pool",
            pool_spec=pool,
        ),
    )
    monkeypatch.setattr(
        module,
        "build_market_provider",
        lambda **kwargs: {"provider_identity_sha256": "c" * 64},
    )
    monkeypatch.setattr(module, "_terminal_listing_contracts", lambda *args: {})
    return pool


def test_normalize_frame_converts_intraday_timestamps_to_session_dates() -> None:
    frame = _frame(
        dates=("2021-01-04 09:30:00+08:00", "2021-01-05 15:00:00+08:00")
    )

    normalized = module._normalize_frame(frame, symbol="000300")

    assert normalized["date"].tolist() == [
        pd.Timestamp("2021-01-04"),
        pd.Timestamp("2021-01-05"),
    ]


def test_copy_requested_window_fails_closed_when_window_is_empty(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.csv"
    output = tmp_path / "output.csv"
    _write_csv(source, _frame(dates=("2020-12-30", "2020-12-31")))

    with pytest.raises(ValueError, match="has no governed history"):
        module._copy_requested_window(
            source_path=source,
            output_path=output,
            symbol="000300",
            start="2021-01-01",
            cutoff="2021-01-05",
        )

    assert not output.exists()


def test_refresh_rejects_inverted_window_before_loading_contract(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="requested date window is invalid"):
        module.refresh_selected_pool_prices(
            root=tmp_path,
            market="cn",
            source_csv_dir=tmp_path / "source",
            output_root=tmp_path / "output",
            start="2021-01-06",
            cutoff="2021-01-05",
            router=FakeRouter({}),  # type: ignore[arg-type]
            max_rounds=1,
        )


def test_successful_but_incomplete_response_retries_until_cutoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    router = SequenceRouter(
        [
            _frame(dates=("2026-08-20",)),
            _frame(dates=("2026-08-20", "2026-08-21")),
        ]
    )
    delays: list[float] = []
    monkeypatch.setattr(module.time, "sleep", delays.append)

    response, attempts = module._fetch_with_retries(
        router,  # type: ignore[arg-type]
        symbol="FN",
        market="us",
        start="2026-08-20",
        cutoff="2026-08-21",
        max_rounds=3,
    )

    assert response.ok is True
    assert router.calls == 2
    assert delays == [module.INCOMPLETE_CUTOFF_RETRY_SECONDS]
    assert attempts[0]["ok"] is False
    assert attempts[0]["cutoff_complete"] is False
    assert attempts[0]["observed_last_date"] == "2026-08-20"
    assert attempts[0]["error"] == (
        "provider response ended before requested cutoff"
    )
    assert attempts[1]["ok"] is True
    assert attempts[1]["cutoff_complete"] is True
    assert attempts[1]["observed_last_date"] == "2026-08-21"


def test_future_rows_cannot_satisfy_a_missing_cutoff() -> None:
    response, attempts = module._fetch_with_retries(
        SequenceRouter([_frame(dates=("2026-10-20", "2026-10-22"))]),  # type: ignore[arg-type]
        symbol="FN", market="us", start="2026-10-20", cutoff="2026-10-21", max_rounds=1,
    )
    assert response.result is not None
    assert attempts[0]["cutoff_complete"] is False
    assert attempts[0]["observed_last_date"] == "2026-10-20"


def test_incomplete_response_remains_fail_closed_after_bounded_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    router = SequenceRouter([_frame(dates=("2026-08-20",))])
    delays: list[float] = []
    monkeypatch.setattr(module.time, "sleep", delays.append)

    response, attempts = module._fetch_with_retries(
        router,  # type: ignore[arg-type]
        symbol="FN",
        market="us",
        start="2026-08-20",
        cutoff="2026-08-21",
        max_rounds=3,
    )

    assert response.ok is True
    assert router.calls == 3
    assert delays == [
        module.INCOMPLETE_CUTOFF_RETRY_SECONDS,
        module.INCOMPLETE_CUTOFF_RETRY_SECONDS * 2,
    ]
    assert [attempt["ok"] for attempt in attempts] == [False, False, False]
    assert {attempt["observed_last_date"] for attempt in attempts} == {
        "2026-08-20"
    }


def test_timezone_aware_response_is_normalized_before_cutoff_comparison() -> None:
    router = FakeRouter(
        {
            "000300": _frame(
                dates=(
                    "2021-01-04 09:30:00+08:00",
                    "2021-01-05 15:00:00+08:00",
                )
            )
        }
    )

    response, attempts = module._fetch_with_retries(
        router,  # type: ignore[arg-type]
        symbol="000300",
        market="cn",
        start="2021-01-01",
        cutoff="2021-01-05",
        max_rounds=1,
    )

    assert response.ok is True
    assert attempts[0]["ok"] is True
    assert attempts[0]["observed_last_date"] == "2021-01-05"
    assert attempts[0]["cutoff_complete"] is True


def test_terminal_history_is_retained_without_refetching(tmp_path: Path) -> None:
    source = tmp_path / "EA.csv"
    frame = _frame(
        dates=("2002-01-04", "2021-01-04", "2026-08-04", "2026-08-10")
    )
    _write_csv(source, frame)

    retained = module._retained_terminal_history(
        source,
        symbol="EA",
        start="2021-01-01",
        contract={"terminal_date": "2026-08-04"},
    )

    assert retained["date"].min() == pd.Timestamp("2021-01-04")
    assert retained["date"].max() == pd.Timestamp("2026-08-04")
    assert "2026-08-10" not in retained["date"].dt.strftime("%Y-%m-%d").tolist()


def test_full_refresh_routes_around_governed_terminal_listing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = tmp_path / "pool.yaml"
    pool.write_text(
        yaml.safe_dump({"market": "us", "candidate_count": 1, "symbols": ["EA"]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        module,
        "resolve_selected_pool",
        lambda *args, **kwargs: SimpleNamespace(pool_id="test_us_pool", pool_spec=pool),
    )
    monkeypatch.setattr(
        module,
        "_terminal_listing_contracts",
        lambda *args: {
            "EA": {
                "market": "us",
                "terminal_date": "2026-08-04",
                "active_universe_after_terminal_date_allowed": False,
                "historical_rows_retained": True,
            }
        },
    )
    monkeypatch.setattr(
        module,
        "build_market_provider",
        lambda **kwargs: {"provider_identity_sha256": "c" * 64},
    )
    source = tmp_path / "source"
    _write_csv(
        source / "EA.csv",
        _frame(dates=("2021-01-04", "2026-08-04", "2026-08-10")),
    )
    _write_csv(source / "QQQ.csv", _frame(dates=("2021-01-04", "2026-08-14")))
    router = FakeRouter({"QQQ": _frame(2.0, dates=("2026-08-14",))})

    payload = module.refresh_selected_pool_prices(
        root=tmp_path,
        market="us",
        source_csv_dir=source,
        output_root=tmp_path / "output",
        start="2021-01-01",
        cutoff="2026-08-14",
        router=router,  # type: ignore[arg-type]
        max_rounds=1,
        full_refresh=True,
    )

    assert [call[0] for call in router.calls] == ["QQQ"]
    ea_record = next(row for row in payload["records"] if row["symbol"] == "EA")
    assert ea_record["action"] == "retained_governed_terminal_history"
    assert ea_record["last_date"] == "2026-08-04"


def test_incremental_refresh_fetches_only_invalid_or_outdated_sources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_contract(tmp_path, monkeypatch)
    source = tmp_path / "source"
    current = _frame(
        dates=("2002-01-04", "2021-01-04", "2021-01-05", "2021-01-06")
    )
    _write_csv(source / "000001.csv", current)
    _write_csv(source / "000002.csv", _frame().assign(high=[1.0, 1.0]))
    _write_csv(source / "000300.csv", current)
    replacement = _frame(2.0, dates=("2021-01-04", "2021-01-05", "2021-01-06"))
    router = FakeRouter({"000002": replacement})
    output = tmp_path / "output"

    payload = module.refresh_selected_pool_prices(
        root=tmp_path,
        market="cn",
        source_csv_dir=source,
        output_root=output,
        start="2021-01-01",
        cutoff="2021-01-06",
        router=router,  # type: ignore[arg-type]
        max_rounds=1,
    )

    assert payload["refresh_mode"] == "repair_only"
    assert payload["targets"] == ["000002"]
    assert [call[0] for call in router.calls] == ["000002"]
    assert payload["status"] == "selected_pool_price_refresh_ready"
    assert payload["stale_symbols"] == []
    assert payload["all_sources_current"] is True
    assert {row["first_date"] for row in payload["records"]} == {"2021-01-04"}


def test_incremental_refresh_extends_governed_history_to_cutoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_contract(tmp_path, monkeypatch)
    source = tmp_path / "source"
    governed = _frame()
    for symbol in ("000001", "000002", "000300"):
        _write_csv(source / f"{symbol}.csv", governed)
    update = _frame(
        2.0,
        dates=("2021-01-05", "2021-01-06"),
    )
    router = FakeRouter({symbol: update for symbol in ("000001", "000002", "000300")})
    output = tmp_path / "output"

    payload = module.refresh_selected_pool_prices(
        root=tmp_path,
        market="cn",
        source_csv_dir=source,
        output_root=output,
        start="2021-01-01",
        cutoff="2021-01-06",
        router=router,  # type: ignore[arg-type]
        max_rounds=1,
    )

    assert payload["targets"] == ["000001", "000002", "000300"]
    assert all(call[1] == "2021-01-05" for call in router.calls)
    assert {row["action"] for row in payload["records"]} == {
        "fetched_incremental_update"
    }
    merged = pd.read_csv(output / "data" / "csv_source" / "000001.csv")
    assert merged["date"].tolist() == ["2021-01-04", "2021-01-05", "2021-01-06"]
    assert float(merged.loc[merged["date"] == "2021-01-05", "factor"].iloc[0]) == 2.0
    assert payload["stale_symbols"] == []
    assert payload["all_sources_current"] is True


def _prepare_us_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, symbols: tuple[str, ...] = ("CRWD",)
) -> Path:
    pool = tmp_path / "pool.yaml"
    pool.write_text(
        yaml.safe_dump(
            {
                "market": "us",
                "candidate_count": len(symbols),
                "symbols": list(symbols),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        module,
        "resolve_selected_pool",
        lambda *args, **kwargs: SimpleNamespace(
            pool_id="test_us_pool",
            pool_spec=pool,
        ),
    )
    monkeypatch.setattr(
        module,
        "build_market_provider",
        lambda **kwargs: {"provider_identity_sha256": "c" * 64},
    )
    monkeypatch.setattr(module, "_terminal_listing_contracts", lambda *args: {})
    return pool


def _rescale(frame: pd.DataFrame, factor: float) -> pd.DataFrame:
    scaled = frame.copy()
    for column in ("open", "high", "low", "close", "amount"):
        scaled[column] = scaled[column] * factor
    return scaled


@pytest.mark.parametrize("scale", [0.25, 0.99, 0.9982579, 1.001])
def test_adjustment_basis_compares_the_full_requested_overlap(scale: float) -> None:
    seed = _frame()
    dividend = pd.concat([_rescale(seed.head(1), scale), seed.tail(1)])
    assert module._adjustment_basis_changed(seed, dividend) is True
    assert module._adjustment_basis_changed(seed, seed.tail(1)) is True
    assert module._adjustment_basis_changed(seed, _rescale(seed, 1.0000001)) is False


def test_incremental_refresh_rebuilds_full_history_after_split_rebase(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A split after the seed snapshot must refetch the vendor's full history."""

    _prepare_us_contract(tmp_path, monkeypatch)
    source = tmp_path / "source"
    old_full = _frame(dates=("2021-01-04", "2021-01-05", "2021-01-06"))
    seed = old_full.iloc[:2].reset_index(drop=True)
    _write_csv(source / "CRWD.csv", seed)
    _write_csv(source / "QQQ.csv", old_full)
    repaired_full = _rescale(old_full, 0.25)
    incremental_tail = repaired_full.iloc[1:].reset_index(drop=True)
    router = SequenceRouter(
        [incremental_tail, repaired_full], provider="yfinance"
    )
    output = tmp_path / "output"

    payload = module.refresh_selected_pool_prices(
        root=tmp_path,
        market="us",
        source_csv_dir=source,
        output_root=output,
        start="2021-01-01",
        cutoff="2021-01-06",
        router=router,  # type: ignore[arg-type]
        max_rounds=1,
    )

    # First the incremental tail is detected as a new adjustment basis; the
    # rebuild then fetches the full history from the same vendor.
    assert router.requests == [
        ("CRWD", "2021-01-04", "2021-01-06"),
        ("CRWD", "2021-01-01", "2021-01-06"),
    ]
    record = next(row for row in payload["records"] if row["symbol"] == "CRWD")
    assert record["action"] == "fetched_full_refresh"
    assert record["adjustment_basis_repair"] is True
    assert record["first_date"] == "2021-01-04"
    assert record["last_date"] == "2021-01-06"
    assert payload["status"] == "selected_pool_price_refresh_ready"
    assert payload["stale_symbols"] == []

    merged = pd.read_csv(output / "data" / "csv_source" / "CRWD.csv")
    assert merged["date"].tolist() == ["2021-01-04", "2021-01-05", "2021-01-06"]
    # The seed must be replaced by the vendor's consistent post-split basis,
    # never spliced: 10.5 * 0.25 and 11.5 * 0.25, not the old 11.5 seed close.
    assert merged["close"].tolist() == [2.625, 2.875, 3.125]


def test_dividend_rebases_history_when_last_overlap_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_us_contract(tmp_path, monkeypatch)
    source = tmp_path / "source"
    days = tuple(pd.bdate_range("2026-11-16", periods=27).strftime("%Y-%m-%d"))
    full = _frame(dates=days)
    seed = full.iloc[:-1]
    _write_csv(source / "CRWD.csv", seed)
    _write_csv(source / "QQQ.csv", full)
    digest = module._sha256(source / "CRWD.csv")
    adjusted = pd.concat([_rescale(full.iloc[:-5], 0.9982579), full.tail(5)])
    router = SequenceRouter([adjusted.tail(22), adjusted], provider="yfinance")
    output = tmp_path / "output"
    payload = module.refresh_selected_pool_prices(
        root=tmp_path, market="us", source_csv_dir=source, output_root=output,
        start=days[0], cutoff=days[-1], router=router, max_rounds=1,  # type: ignore[arg-type]
    )
    assert router.requests == [
        ("CRWD", days[-22], days[-1]),
        ("CRWD", days[0], days[-1]),
    ]
    row = next(r for r in payload["records"] if r["symbol"] == "CRWD")
    assert row["action"] == "fetched_full_refresh" and row["adjustment_basis_repair"]
    merged = pd.read_csv(output / "data" / "csv_source" / "CRWD.csv")
    assert merged["open"].tolist() == pytest.approx(adjusted["open"].tolist())
    assert module._sha256(source / "CRWD.csv") == digest


def test_same_basis_widens_one_request_without_rewriting_older_quotes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_us_contract(tmp_path, monkeypatch)
    source = tmp_path / "source"
    full = _frame(dates=("2021-01-04", "2021-01-05", "2021-01-06"))
    _write_csv(source / "CRWD.csv", full.iloc[:2])
    _write_csv(source / "QQQ.csv", full)
    tail = _rescale(full, 1.0000001)
    router = SequenceRouter([tail], provider="yfinance")
    output = tmp_path / "output"
    result = module.refresh_selected_pool_prices(
        root=tmp_path, market="us", source_csv_dir=source, output_root=output,
        start="2021-01-01", cutoff="2021-01-06", router=router, max_rounds=1,  # type: ignore[arg-type]
    )
    assert router.requests == [("CRWD", "2021-01-04", "2021-01-06")]
    row = next(r for r in result["records"] if r["symbol"] == "CRWD")
    assert row["action"] == "fetched_incremental_update"
    assert "adjustment_basis_repair" not in row
    assert pd.read_csv(output / "data" / "csv_source" / "CRWD.csv")["open"].iloc[0] == 10


@pytest.mark.parametrize("problem", ["dropped_seed", "tail_disagreement", "changed_provider"])
def test_adjustment_repair_requires_consistent_full_history_from_same_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: str,
) -> None:
    _prepare_us_contract(tmp_path, monkeypatch)
    source, output = tmp_path / "source", tmp_path / "output"
    full = _frame(dates=("2021-01-04", "2021-01-05", "2021-01-06", "2021-01-07"))
    _write_csv(source / "CRWD.csv", full.iloc[:3])
    _write_csv(source / "QQQ.csv", full)
    original = (source / "CRWD.csv").read_bytes()
    revised = _rescale(full, 0.9982579)
    candidate = revised.copy()
    if problem == "dropped_seed":
        candidate = candidate.iloc[1:].copy()
    elif problem == "tail_disagreement":
        candidate.loc[1, "open"] *= 0.99

    class RepairRouter(SequenceRouter):
        def fetch_daily_bars(self, **kwargs):
            if self.calls and problem == "changed_provider":
                self.provider = "other"
            return super().fetch_daily_bars(**kwargs)

    router = RepairRouter([revised.iloc[1:], candidate], provider="yfinance")
    with pytest.raises(RuntimeError, match="refresh failed.*CRWD"):
        module.refresh_selected_pool_prices(
            root=tmp_path, market="us", source_csv_dir=source, output_root=output,
            start="2021-01-01", cutoff="2021-01-07", router=router, max_rounds=1,  # type: ignore[arg-type]
        )
    assert len(router.requests) == 2
    assert not (output / "data" / "csv_source" / "CRWD.csv").exists()
    assert (source / "CRWD.csv").read_bytes() == original


@pytest.mark.parametrize("mismatch", [None, "price", "factor", "volume", "missing_overlap", "early_history", "same_source_retry", "all_lag", "all_before_seed"])
def test_cutoff_fallback_cannot_restate_incremental_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mismatch: str | None,
) -> None:
    _prepare_contract(tmp_path, monkeypatch)
    source, output = tmp_path / "source", tmp_path / "output"
    governed = _frame()
    for symbol in ("000001", "000002", "000300"):
        _write_csv(source / f"{symbol}.csv", governed)
    original = (source / "000001.csv").read_bytes()
    current = pd.concat([governed.tail(1), _frame(dates=("2021-01-06",))], ignore_index=True)
    changed = current.copy()
    if mismatch == "price":
        changed[["open", "high", "low", "close"]] *= 0.5
    if mismatch in {"factor", "volume"}:
        changed[mismatch] *= 2
    if mismatch == "missing_overlap":
        changed = changed.tail(1)
    if mismatch == "early_history":
        earlier = governed.head(1).copy()
        earlier[["open", "high", "low", "close"]] *= 0.5
        changed = pd.concat([earlier, current], ignore_index=True)
    if mismatch in {"same_source_retry", "all_lag", "all_before_seed"}:
        changed["factor"] *= 2
    calls: dict[str, int] = {}
    monkeypatch.setattr(module.time, "sleep", lambda _: None)

    def fetch(provider, frame):
        def run(req):
            selected = changed if provider == "akshare_sina" and req.symbol == "000001" else frame
            if mismatch == "same_source_retry":
                if provider == "tencent_qfq_history":
                    calls[req.symbol] = calls.get(req.symbol, 0) + 1
                    selected = changed if calls[req.symbol] > 1 else frame
                else:
                    selected = governed.tail(1)
            if mismatch == "all_lag":
                selected = governed.head(1) if provider == "tencent_qfq_history" else changed.head(1)
            if mismatch == "all_before_seed":
                selected = governed.head(1)
            bars = selected.copy()
            bars["date"] = pd.to_datetime(bars["date"])
            return FetchResult(provider, req.symbol, req.market, req.start, req.end, bars, req.symbol)
        return SimpleNamespace(name=provider, fetch_daily_bars=run)

    router = MarketDataRouter(
        adapters=[fetch("tencent_qfq_history", governed.tail(1)), fetch("akshare_sina", current)],
        policy={"cn": ["tencent_qfq_history", "akshare_sina"]},
    )

    def refresh():
        return module.refresh_selected_pool_prices(
            root=tmp_path, market="cn", source_csv_dir=source, output_root=output,
            start="2021-01-01", cutoff="2021-01-06", router=router,
            max_rounds=2 if mismatch == "same_source_retry" else 1,
        )

    if mismatch in {None, "early_history", "same_source_retry"}:
        payload = refresh()
        assert payload["status"] == "selected_pool_price_refresh_ready"
        assert payload["all_sources_current"] is True
        expected = "tencent_qfq_history" if mismatch == "same_source_retry" else "akshare_sina"
        assert {row["provider"] for row in payload["records"]} == {expected}
        merged = pd.read_csv(output / "data/csv_source/000001.csv")
        assert merged.iloc[0]["open"] == governed.iloc[0]["open"]
    elif mismatch in {"all_lag", "all_before_seed"}:
        payload = refresh()
        assert payload["all_sources_current"] is False
        assert {row["stale_reason"] for row in payload["records"]} == {"provider_cutoff_incomplete"}
        assert (output / "data/csv_source/000001.csv").read_bytes() == original
    else:
        with pytest.raises(RuntimeError, match="refresh failed for symbols"):
            refresh()
        manifest = json.loads((output / "artifacts/selected_pool_price_refresh_manifest.json").read_text())
        assert manifest["status"] == "selected_pool_price_refresh_blocked"
        error = manifest["failures"][0]["error"]
        assert "cutoff fallback differs from governed overlap" in error
        assert "provider=akshare_sina; overlap=2021-01-05;" in error
        if mismatch == "missing_overlap":
            assert "governed_rows=1, fetched_rows=0" in error
        else:
            expected_fields = "open,high,low,close" if mismatch == "price" else mismatch
            assert f"mismatched_fields={expected_fields}" in error
        assert not (output / "data/csv_source/000001.csv").exists()
    assert (source / "000001.csv").read_bytes() == original


def test_cutoff_fallback_preserves_historical_overlap_volume_and_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Historical overlap records must NEVER be overwritten by fallback vendor; unit differences standardize forward."""
    import math
    from types import SimpleNamespace
    from src.data.adapters.base import FetchResult
    from src.data.router import MarketDataRouter

    _prepare_contract(tmp_path, monkeypatch)
    source = tmp_path / "source"
    governed = _frame(dates=("2021-01-04", "2021-01-05"))
    for symbol in ("000001", "000002", "000300"):
        _write_csv(source / f"{symbol}.csv", governed)

    original_bytes = (source / "000001.csv").read_bytes()
    original_overlap_vol = float(governed.loc[governed["date"] == "2021-01-05", "volume"].iloc[0])

    # Fallback provider reports volume in shares (100x lots) for both overlap and extension
    current = pd.concat([governed.tail(1), _frame(dates=("2021-01-06",))], ignore_index=True)
    fallback_bars = current.copy()
    fallback_bars["volume"] *= 100.0  # e.g. 100x scale difference (shares vs lots)

    monkeypatch.setattr(module.time, "sleep", lambda _: None)

    def fetch(provider, frame):
        def run(req):
            bars = frame.copy()
            bars["date"] = pd.to_datetime(bars["date"])
            return FetchResult(provider, req.symbol, req.market, req.start, req.end, bars, req.symbol)
        return SimpleNamespace(name=provider, fetch_daily_bars=run)

    router = MarketDataRouter(
        adapters=[fetch("tencent_qfq_history", governed.tail(1)), fetch("akshare_sina", fallback_bars)],
        policy={"cn": ["tencent_qfq_history", "akshare_sina"]},
    )

    output = tmp_path / "output"
    payload = module.refresh_selected_pool_prices(
        root=tmp_path, market="cn", source_csv_dir=source, output_root=output,
        start="2021-01-01", cutoff="2021-01-06", router=router,
        max_rounds=1,
    )

    assert payload["status"] == "selected_pool_price_refresh_ready"
    assert payload["all_sources_current"] is True

    # Check merged output file
    merged = pd.read_csv(output / "data/csv_source/000001.csv")

    # 1. Historical overlap volume on 2021-01-05 MUST remain exactly equal to governed (NOT overwritten by 100x)
    merged_overlap_vol = float(merged.loc[merged["date"] == "2021-01-05", "volume"].iloc[0])
    assert merged_overlap_vol == original_overlap_vol, (
        f"Historical overlap volume was modified! Expected {original_overlap_vol}, got {merged_overlap_vol}"
    )

    # 2. All historical rows up to governed max must match governed values exactly
    for col in ("open", "high", "low", "close", "factor", "volume"):
        gov_series = governed[col].reset_index(drop=True)
        merged_hist_series = merged.loc[merged["date"].isin(governed["date"]), col].reset_index(drop=True)
        pd.testing.assert_series_equal(gov_series, merged_hist_series, check_exact=True)

    # 3. Extension session on 2021-01-06 must be standardized into governed units (divided by 100)
    expected_extension_vol = float(current.loc[current["date"] == "2021-01-06", "volume"].iloc[0])
    merged_extension_vol = float(merged.loc[merged["date"] == "2021-01-06", "volume"].iloc[0])
    assert math.isclose(merged_extension_vol, expected_extension_vol, rel_tol=1e-5), (
        f"Extension volume not standardized! Expected {expected_extension_vol}, got {merged_extension_vol}"
    )

    # 4. Governed source file must remain completely untouched in place
    assert (source / "000001.csv").read_bytes() == original_bytes


def test_cutoff_fallback_accepts_sina_fund_lot_normalized_overlap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A normalized Sina fund tail reproduces governed lots at 100:1 and appends."""

    _prepare_contract(tmp_path, monkeypatch)
    source = tmp_path / "source"
    governed = _frame(dates=("2021-01-04", "2021-01-05"))
    for symbol in ("000001", "000002", "000300"):
        _write_csv(source / f"{symbol}.csv", governed)

    # The Sina adapter already divided reported shares by 100, so the overlap
    # volume equals the governed lot volume.
    current = pd.concat([governed.tail(1), _frame(dates=("2021-01-06",))], ignore_index=True)
    monkeypatch.setattr(module.time, "sleep", lambda _: None)

    def fetch(provider, frame):
        def run(req):
            bars = frame.copy()
            bars["date"] = pd.to_datetime(bars["date"])
            return FetchResult(provider, req.symbol, req.market, req.start, req.end, bars, req.symbol)
        return SimpleNamespace(name=provider, fetch_daily_bars=run)

    router = MarketDataRouter(
        adapters=[
            fetch("tencent_qfq_history", governed.tail(1)),
            fetch("akshare_sina_fund", current),
        ],
        policy={"cn": ["tencent_qfq_history", "akshare_sina_fund"]},
    )

    output = tmp_path / "output"
    payload = module.refresh_selected_pool_prices(
        root=tmp_path, market="cn", source_csv_dir=source, output_root=output,
        start="2021-01-01", cutoff="2021-01-06", router=router,
        max_rounds=1,
    )

    assert payload["status"] == "selected_pool_price_refresh_ready"
    merged = pd.read_csv(output / "data/csv_source/000001.csv")
    assert merged["date"].tolist() == ["2021-01-04", "2021-01-05", "2021-01-06"]
    assert merged["volume"].tolist() == [100.0, 120.0, 100.0]


def test_cutoff_fallback_rejects_sina_fund_unnormalized_share_overlap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Raw Sina shares (100x governed lots) must fail closed, not be absorbed."""

    _prepare_contract(tmp_path, monkeypatch)
    source = tmp_path / "source"
    governed = _frame(dates=("2021-01-04", "2021-01-05"))
    for symbol in ("000001", "000002", "000300"):
        _write_csv(source / f"{symbol}.csv", governed)

    current = pd.concat([governed.tail(1), _frame(dates=("2021-01-06",))], ignore_index=True)
    # An unnormalized payload still reports shares: governed lots x 100.
    current["volume"] *= 100.0
    monkeypatch.setattr(module.time, "sleep", lambda _: None)

    def fetch(provider, frame):
        def run(req):
            bars = frame.copy()
            bars["date"] = pd.to_datetime(bars["date"])
            return FetchResult(provider, req.symbol, req.market, req.start, req.end, bars, req.symbol)
        return SimpleNamespace(name=provider, fetch_daily_bars=run)

    router = MarketDataRouter(
        adapters=[
            fetch("tencent_qfq_history", governed.tail(1)),
            fetch("akshare_sina_fund", current),
        ],
        policy={"cn": ["tencent_qfq_history", "akshare_sina_fund"]},
    )

    output = tmp_path / "output"
    with pytest.raises(RuntimeError, match="refresh failed for symbols"):
        module.refresh_selected_pool_prices(
            root=tmp_path, market="cn", source_csv_dir=source, output_root=output,
            start="2021-01-01", cutoff="2021-01-06", router=router,
            max_rounds=1,
        )
    manifest = json.loads(
        (output / "artifacts/selected_pool_price_refresh_manifest.json").read_text()
    )
    error = manifest["failures"][0]["error"]
    assert "mismatched_fields=volume" in error
    assert "100:1" in error
    assert not (output / "data/csv_source/000001.csv").exists()



def test_incremental_refresh_clips_repository_bootstrap_to_declared_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_contract(tmp_path, monkeypatch)
    source = tmp_path / "source"
    governed = _frame(dates=("2002-01-04", "2021-01-04", "2021-01-05"))
    for symbol in ("000001", "000002", "000300"):
        _write_csv(source / f"{symbol}.csv", governed)
    update = _frame(2.0, dates=("2021-01-05", "2021-01-06"))
    router = FakeRouter({symbol: update for symbol in ("000001", "000002", "000300")})
    output = tmp_path / "output"

    payload = module.refresh_selected_pool_prices(
        root=tmp_path,
        market="cn",
        source_csv_dir=source,
        output_root=output,
        start="2021-01-01",
        cutoff="2021-01-06",
        router=router,  # type: ignore[arg-type]
        max_rounds=1,
    )

    assert {record["first_date"] for record in payload["records"]} == {
        "2021-01-04"
    }
    for symbol in ("000001", "000002", "000300"):
        frame = pd.read_csv(output / "data" / "csv_source" / f"{symbol}.csv")
        assert frame["date"].tolist() == [
            "2021-01-04",
            "2021-01-05",
            "2021-01-06",
        ]


def test_full_refresh_fetches_every_candidate_and_benchmark(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_contract(tmp_path, monkeypatch)
    source = tmp_path / "source"
    for symbol in ("000001", "000002", "000300"):
        _write_csv(source / f"{symbol}.csv", _frame())
    refreshed = _frame(2.0, dates=("2002-01-04", "2021-01-04", "2021-01-05"))
    router = FakeRouter(
        {symbol: refreshed for symbol in ("000001", "000002", "000300")}
    )
    output = tmp_path / "output"

    payload = module.refresh_selected_pool_prices(
        root=tmp_path,
        market="cn",
        source_csv_dir=source,
        output_root=output,
        start="2021-01-01",
        cutoff="2021-01-05",
        router=router,  # type: ignore[arg-type]
        max_rounds=1,
        full_refresh=True,
    )

    assert payload["refresh_mode"] == "full"
    assert payload["targets"] == ["000001", "000002", "000300"]
    assert {row["action"] for row in payload["records"]} == {
        "fetched_full_refresh"
    }
    assert payload["stale_symbols"] == []
    assert payload["all_sources_current"] is True
    assert {row["first_date"] for row in payload["records"]} == {"2021-01-04"}


def test_full_refresh_retains_validated_source_when_fetch_is_transiently_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_contract(tmp_path, monkeypatch)
    source = tmp_path / "source"
    governed = _frame(dates=("2002-01-04", "2021-01-04", "2021-01-05"))
    for symbol in ("000001", "000002", "000300"):
        _write_csv(source / f"{symbol}.csv", governed)
    router = FakeRouter({"000001": _frame(2.0), "000300": _frame(2.0)})
    output = tmp_path / "output"

    payload = module.refresh_selected_pool_prices(
        root=tmp_path,
        market="cn",
        source_csv_dir=source,
        output_root=output,
        start="2021-01-01",
        cutoff="2021-01-05",
        router=router,  # type: ignore[arg-type]
        max_rounds=1,
        full_refresh=True,
    )

    assert payload["status"] == "selected_pool_price_refresh_ready"
    assert payload["failed_symbols"] == []
    assert payload["stale_symbols"] == []
    assert payload["all_sources_ready"] is True
    assert payload["all_sources_current"] is True
    retained = next(row for row in payload["records"] if row["symbol"] == "000002")
    assert retained["action"] == "retained_stale_source"
    retained_frame = pd.read_csv(output / "data" / "csv_source" / "000002.csv")
    assert retained_frame["date"].tolist() == ["2021-01-04", "2021-01-05"]


def test_incremental_refresh_marks_retained_old_source_stale(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_contract(tmp_path, monkeypatch)
    source = tmp_path / "source"
    for symbol in ("000001", "000002", "000300"):
        _write_csv(source / f"{symbol}.csv", _frame())
    update = _frame(dates=("2021-01-05", "2021-01-06"))
    router = FakeRouter({"000001": update, "000300": update})
    output = tmp_path / "output"

    payload = module.refresh_selected_pool_prices(
        root=tmp_path,
        market="cn",
        source_csv_dir=source,
        output_root=output,
        start="2021-01-01",
        cutoff="2021-01-06",
        router=router,  # type: ignore[arg-type]
        max_rounds=1,
    )

    assert payload["status"] == "selected_pool_price_refresh_ready"
    assert payload["stale_symbols"] == ["000002"]
    assert payload["all_sources_current"] is False
    retained = pd.read_csv(output / "data" / "csv_source" / "000002.csv")
    assert retained["date"].max() == "2021-01-05"
    assert payload["before"]["000002"]["last_date"] == "2021-01-05"
    assert payload["after"]["000002"]["last_date"] == "2021-01-05"


def test_auxiliary_symbols_share_provider_without_entering_candidate_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_contract(tmp_path, monkeypatch)
    source = tmp_path / "source"
    for symbol in ("000001", "000002", "000300"):
        _write_csv(source / f"{symbol}.csv", _frame())
    router = FakeRouter({"515180": _frame(3.0)})
    output = tmp_path / "output"

    payload = module.refresh_selected_pool_prices(
        root=tmp_path,
        market="cn",
        source_csv_dir=source,
        output_root=output,
        start="2021-01-01",
        cutoff="2021-01-05",
        router=router,  # type: ignore[arg-type]
        max_rounds=1,
        auxiliary_symbols=["515180"],
    )

    assert payload["candidate_count"] == 2
    assert payload["candidate_symbols"] == ["000001", "000002"]
    assert payload["benchmark"] == "000300"
    assert payload["auxiliary_symbols"] == ["515180"]
    assert payload["targets"] == ["515180"]
    assert [call[0] for call in router.calls] == ["515180"]
    assert (output / "data" / "csv_source" / "515180.csv").is_file()


def test_refresh_publishes_diagnostics_without_partial_data(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_contract(tmp_path, monkeypatch)
    source = tmp_path / "source"
    _write_csv(source / "000001.csv", _frame())
    _write_csv(source / "000300.csv", _frame())
    output = tmp_path / "output"

    with pytest.raises(RuntimeError, match="refresh failed for symbols"):
        module.refresh_selected_pool_prices(
            root=tmp_path,
            market="cn",
            source_csv_dir=source,
            output_root=output,
            start="2021-01-01",
            cutoff="2021-01-05",
            router=FakeRouter({}),  # type: ignore[arg-type]
            max_rounds=1,
        )

    manifest_path = output / "artifacts/selected_pool_price_refresh_manifest.json"
    assert manifest_path.is_file()
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert payload["status"] == "selected_pool_price_refresh_blocked"
    assert payload["failed_symbols"] == ["000002"]
    assert payload["failure_count"] == 1
    assert payload["all_sources_ready"] is False
    assert payload["all_sources_current"] is False
    assert not (output / "data").exists()


def test_refresh_refuses_nonempty_destination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare_contract(tmp_path, monkeypatch)
    output = tmp_path / "output"
    output.mkdir()
    (output / "existing.txt").write_text("do not overwrite", encoding="utf-8")

    with pytest.raises(FileExistsError, match="not empty"):
        module.refresh_selected_pool_prices(
            root=tmp_path,
            market="cn",
            source_csv_dir=tmp_path / "source",
            output_root=output,
            start="2021-01-01",
            cutoff="2021-01-05",
            router=FakeRouter({}),  # type: ignore[arg-type]
            max_rounds=1,
        )


def test_default_cn_router_quarantines_yfinance_last() -> None:
    router = module._default_router("cn")
    assert router.providers_for_market("cn") == [
        "efinance",
        "akshare",
        "baostock",
        "yfinance",
    ]


def test_tigo_identity_contract_rejects_tygo() -> None:
    contract = module._validate_provider_identity(
        market="us", symbol="TIGO", provider_symbol="TIGO"
    )
    assert contract is not None
    assert contract["expected_issuer"] == "Millicom International Cellular S.A."
    with pytest.raises(ValueError, match="forbidden identity substitution"):
        module._validate_provider_identity(
            market="us", symbol="TIGO", provider_symbol="TYGO"
        )


def test_stale_diagnostics_prints_one_line_per_stale_symbol(capsys) -> None:
    records = [
        {
            "symbol": "515180",
            "action": "retained_stale_source",
            "attempts": [
                {"round": 1, "provider": "efinance", "ok": False, "error": "boom-a"},
                {"round": 2, "provider": "efinance", "ok": False, "error": "boom-a"},
                {"round": 3, "provider": "efinance", "ok": False, "error": "boom-b"},
            ],
        },
        {"symbol": "600900", "action": "fetched_incremental_update", "attempts": []},
        {
            "symbol": "600000",
            "action": "fetch_failed",
            "attempts": "not-a-list",
        },
    ]
    audits = {"515180": {"last_date": "2026-09-04"}, "600000": {"last_date": "2026-09-01"}}

    module._log_stale_diagnostics(
        records=records, cutoff="2026-09-05", audits=audits
    )

    out = capsys.readouterr().out
    assert "[stale-diagnostic] symbol=515180 action=retained_stale_source" in out
    assert "seed_last_date=2026-09-04 requested_cutoff=2026-09-05" in out
    assert "providers_tried=efinance rounds=1,2,3" in out
    assert "600900" not in out
    assert "symbol=600000 action=fetch_failed" in out


def test_us_stooq_fallback_appends_only_beyond_cutoff_and_preserves_overlap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Primary yfinance fails on a US symbol -> Stooq fallback appends strictly t > T_cutoff."""

    from src.data.adapters.base import DataFetchError
    from src.data.adapters.stooq_adapter import StooqAdapter
    from src.data.provider_retry import RetryPolicy
    from src.data.router import MarketDataRouter

    _prepare_us_contract(tmp_path, monkeypatch, symbols=("AAPL", "MSFT"))
    source = tmp_path / "source"
    governed = _frame(dates=("2021-01-04", "2021-01-05"))
    for symbol in ("AAPL", "MSFT", "QQQ"):
        _write_csv(source / f"{symbol}.csv", governed)
    original_bytes = (source / "AAPL.csv").read_bytes()
    monkeypatch.setattr(module.time, "sleep", lambda _: None)

    class YahooFailAapl:
        name = "yfinance"

        def fetch_daily_bars(self, req):
            if req.symbol == "AAPL":
                raise DataFetchError("empty data for AAPL")
            bars = pd.concat([governed, _frame(dates=("2021-01-06",))], ignore_index=True)
            bars["date"] = pd.to_datetime(bars["date"])
            return FetchResult("yfinance", req.symbol, req.market, req.start, req.end, bars, req.symbol)

    # Overlap row (2021-01-05) matches governed OHLC & volume exactly; 2021-01-06 is new.
    overlap_row = governed.loc[governed["date"] == "2021-01-05"].iloc[0]
    stooq_csv = (
        "Date,Open,High,Low,Close,Volume\n"
        f"2021-01-05,{overlap_row['open']},{overlap_row['high']},{overlap_row['low']},{overlap_row['close']},{overlap_row['volume']}\n"
        "2021-01-06,12.0,13.0,11.5,12.5,150.0\n"
    ).encode("utf-8")

    stooq = StooqAdapter(
        fetcher=lambda _url: stooq_csv,
        min_request_interval_seconds=0.0,
        retry_policy=RetryPolicy(max_attempts=1, base_delay_seconds=0.0, max_delay_seconds=0.0, jitter_ratio=0.0),
    )
    router = MarketDataRouter(
        adapters=[YahooFailAapl(), stooq],  # type: ignore[list-item]
        policy={"us": ["yfinance", "stooq"]},
    )

    output = tmp_path / "output"
    payload = module.refresh_selected_pool_prices(
        root=tmp_path,
        market="us",
        source_csv_dir=source,
        output_root=output,
        start="2021-01-01",
        cutoff="2021-01-06",
        router=router,
        max_rounds=1,
    )

    assert payload["status"] == "selected_pool_price_refresh_ready"
    assert payload["all_sources_current"] is True
    aapl_record = next(rec for rec in payload["records"] if rec["symbol"] == "AAPL")
    assert aapl_record["provider"] == "stooq"
    assert aapl_record["provider_symbol"] == "aapl.us"
    assert aapl_record["source_provenance"]["amount_is_reported"] is False

    merged = pd.read_csv(output / "data/csv_source/AAPL.csv")
    assert merged["date"].tolist() == ["2021-01-04", "2021-01-05", "2021-01-06"]
    # Historical overlap rows (t <= 2021-01-05) stay untouched, including governed amount!
    for col in ("open", "high", "low", "close", "volume", "amount", "factor"):
        pd.testing.assert_series_equal(
            governed[col].reset_index(drop=True),
            merged.iloc[:2][col].reset_index(drop=True),
            check_exact=True,
        )
    # Appended Stooq row never fabricates amount.
    assert pd.isna(merged.iloc[2]["amount"])
    assert float(merged.iloc[2]["close"]) == 12.5
    assert (source / "AAPL.csv").read_bytes() == original_bytes


def test_us_stooq_fallback_rejects_mismatched_overlap_price_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fallback with mismatched overlap price (> rel_tol=1e-6) must fail closed."""

    from src.data.adapters.base import DataFetchError
    from src.data.adapters.stooq_adapter import StooqAdapter
    from src.data.provider_retry import RetryPolicy
    from src.data.router import MarketDataRouter

    _prepare_us_contract(tmp_path, monkeypatch, symbols=("AAPL", "MSFT"))
    source = tmp_path / "source"
    governed = _frame(dates=("2021-01-04", "2021-01-05"))
    for symbol in ("AAPL", "MSFT", "QQQ"):
        _write_csv(source / f"{symbol}.csv", governed)
    monkeypatch.setattr(module.time, "sleep", lambda _: None)

    class YahooFailAapl:
        name = "yfinance"

        def fetch_daily_bars(self, req):
            if req.symbol == "AAPL":
                raise DataFetchError("empty data for AAPL")
            bars = pd.concat([governed.tail(1), _frame(dates=("2021-01-06",))], ignore_index=True)
            bars["date"] = pd.to_datetime(bars["date"])
            return FetchResult("yfinance", req.symbol, req.market, req.start, req.end, bars, req.symbol)

    # Deliberate price mismatch on overlap date 2021-01-05 (different adjustment basis).
    overlap_row = governed.loc[governed["date"] == "2021-01-05"].iloc[0]
    mismatched_csv = (
        "Date,Open,High,Low,Close,Volume\n"
        f"2021-01-05,{overlap_row['open'] * 0.9},{overlap_row['high'] * 0.9},{overlap_row['low'] * 0.9},{overlap_row['close'] * 0.9},{overlap_row['volume']}\n"
        "2021-01-06,12.0,13.0,11.5,12.5,150.0\n"
    ).encode("utf-8")

    stooq = StooqAdapter(
        fetcher=lambda _url: mismatched_csv,
        min_request_interval_seconds=0.0,
        retry_policy=RetryPolicy(max_attempts=1, base_delay_seconds=0.0, max_delay_seconds=0.0, jitter_ratio=0.0),
    )
    router = MarketDataRouter(
        adapters=[YahooFailAapl(), stooq],  # type: ignore[list-item]
        policy={"us": ["yfinance", "stooq"]},
    )

    output = tmp_path / "output"
    with pytest.raises(RuntimeError, match="refresh failed for symbols: AAPL"):
        module.refresh_selected_pool_prices(
            root=tmp_path,
            market="us",
            source_csv_dir=source,
            output_root=output,
            start="2021-01-01",
            cutoff="2021-01-06",
            router=router,
            max_rounds=1,
        )
    manifest = json.loads(
        (output / "artifacts/selected_pool_price_refresh_manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["status"] == "selected_pool_price_refresh_blocked"
    error = manifest["failures"][0]["error"]
    assert "cutoff fallback differs from governed overlap" in error
    assert "provider=stooq; overlap=2021-01-05;" in error
    assert "mismatched_fields=open,high,low,close" in error
    assert not (output / "data/csv_source/AAPL.csv").exists()


@pytest.mark.parametrize("full_refresh", [True, False])
def test_us_stooq_fallback_fails_closed_without_incremental_seed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    full_refresh: bool,
) -> None:
    """Stooq is incremental tail-only: --full-refresh or missing seed must fail closed."""

    from src.data.adapters.base import DataFetchError
    from src.data.adapters.stooq_adapter import StooqAdapter
    from src.data.provider_retry import RetryPolicy
    from src.data.router import MarketDataRouter

    _prepare_us_contract(tmp_path, monkeypatch, symbols=("AAPL", "MSFT"))
    source = tmp_path / "source"
    governed = _frame(dates=("2021-01-04", "2021-01-05"))
    # For full_refresh=False, AAPL has NO governed seed on disk (missing seed).
    # For full_refresh=True, AAPL has a seed but --full-refresh attempts full history replacement.
    if full_refresh:
        _write_csv(source / "AAPL.csv", governed)
    _write_csv(source / "MSFT.csv", governed)
    _write_csv(source / "QQQ.csv", governed)
    monkeypatch.setattr(module.time, "sleep", lambda _: None)

    class YahooFailAapl:
        name = "yfinance"

        def fetch_daily_bars(self, req):
            if req.symbol == "AAPL":
                raise DataFetchError("empty data for AAPL")
            bars = _frame(dates=("2021-01-04", "2021-01-05", "2021-01-06"))
            bars["date"] = pd.to_datetime(bars["date"])
            return FetchResult("yfinance", req.symbol, req.market, req.start, req.end, bars, req.symbol)

    stooq_csv = (
        b"Date,Open,High,Low,Close,Volume\n"
        b"2021-01-04,10.0,11.0,9.0,10.5,100.0\n"
        b"2021-01-05,11.0,12.0,10.0,11.5,120.0\n"
        b"2021-01-06,12.0,13.0,11.0,12.5,140.0\n"
    )
    stooq = StooqAdapter(
        fetcher=lambda _url: stooq_csv,
        min_request_interval_seconds=0.0,
        retry_policy=RetryPolicy(
            max_attempts=1, base_delay_seconds=0.0, max_delay_seconds=0.0, jitter_ratio=0.0
        ),
    )
    router = MarketDataRouter(
        adapters=[YahooFailAapl(), stooq],  # type: ignore[list-item]
        policy={"us": ["yfinance", "stooq"]},
    )

    output = tmp_path / "output"
    with pytest.raises(RuntimeError, match="refresh failed for symbols: AAPL"):
        module.refresh_selected_pool_prices(
            root=tmp_path,
            market="us",
            source_csv_dir=source,
            output_root=output,
            start="2021-01-01",
            cutoff="2021-01-06",
            router=router,
            max_rounds=1,
            full_refresh=full_refresh,
        )
    manifest = json.loads(
        (output / "artifacts/selected_pool_price_refresh_manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["status"] == "selected_pool_price_refresh_blocked"
    error = manifest["failures"][0]["error"]
    assert "stooq is an incremental tail-only fallback" in error
    assert not (output / "data/csv_source/AAPL.csv").exists()
