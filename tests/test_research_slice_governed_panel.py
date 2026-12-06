"""Tests for lifecycle-aware research data slice (`governed_panel` mode, Slice S1.3).

Verifies:
- `strict` mode remains 100% backward-compatible (exact columns, hashes, blocking).
- `governed_panel` mode retains valid in-life bars across multi-year US87 and CN130
  windows without fabricating pre-IPO or post-delisting bars.
- Every requested symbol appears explicitly in `receipt["symbol_lifecycle_ledger"]`
  with exact dates, status, and SHA256 binding to `symbol_identity_and_lifecycle_v1.yaml`.
- Returned DataFrame includes explicit boolean `is_eligible` and `ineligible_reason`
  columns masking pre-independent-listing, post-terminal, and PIT-action-blocked rows.
- Corporate action PIT checks work across `cn27/price-basis-v1.json`, governed
  `events.jsonl`, and explicit `corporate_action_store_path` (JSON and JSONL).
- Unexplained missing files, missing required columns, corrupted JSON, lookahead
  (`end_date > as_of_cutoff`), zero eligible symbols, and unknown modes fail closed.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest
import yaml

from src.cli.main import main as cli_main
from src.data.research_slice import (
    PIT_QUALIFICATION_BLOCKED,
    PIT_QUALIFICATION_OBSERVATION_ONLY,
    DataSliceRequest,
    ResearchDataSliceError,
    get_research_data_slice,
)

ROOT = Path(__file__).resolve().parents[1]
LIFECYCLE_PATH = ROOT / "configs/data_quality/symbol_identity_and_lifecycle_v1.yaml"


def _expected_lifecycle_sha256(root: Path = ROOT) -> str:
    return hashlib.sha256(
        (root / "configs/data_quality/symbol_identity_and_lifecycle_v1.yaml").read_bytes()
    ).hexdigest()


def _build_fixture_root(
    tmp_path: Path,
    *,
    market: str,
    pool_id: str,
    pool_symbols: list[str],
    bars_by_symbol: dict[str, list[dict[str, object]]],
) -> Path:
    root = tmp_path / f"fixture_{market}"
    for rel in (
        "configs/pools/selected_pool_registry_v1.yaml",
        "configs/pools/reference_instrument_registry_v1.yaml",
        "configs/data_quality/symbol_identity_and_lifecycle_v1.yaml",
    ):
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, dst)

    pool_spec_path = root / f"configs/research_universes/{pool_id}.yaml"
    pool_spec_path.parent.mkdir(parents=True, exist_ok=True)
    pool_spec_path.write_text(
        yaml.safe_dump({"pool_id": pool_id, "market": market, "symbols": pool_symbols}),
        encoding="utf-8",
    )

    sym_dir = root / "data/research/market_evidence" / market / "symbols"
    sym_dir.mkdir(parents=True, exist_ok=True)
    for sym, bars in bars_by_symbol.items():
        (sym_dir / f"{sym}.json").write_text(
            json.dumps({"symbol": sym, "market": market, "bars": bars}),
            encoding="utf-8",
        )
    return root


def _make_bars(dates: list[str], close: float = 100.0) -> list[dict[str, object]]:
    return [
        {
            "time": d,
            "open": close - 1.0,
            "high": close + 1.0,
            "low": close - 2.0,
            "close": close,
            "volume": 1000.0,
        }
        for d in dates
    ]


def test_strict_mode_default_backward_compatibility() -> None:
    """Default mode is strict, with identical columns, request_hash, and data_hash."""
    req = DataSliceRequest(
        market="cn",
        pool_id="cn_selected_equities_v3",
        symbols=("000001", "000338", "600519", "688008"),
        start_date="2024-01-01",
        end_date="2026-09-04",
        as_of_cutoff="2026-09-04",
    )
    assert req.lifecycle_mask_mode == "strict"
    assert "lifecycle_mask_mode" not in req.to_dict()

    res = get_research_data_slice(req, root=ROOT)
    assert res.is_ready
    assert res.data is not None
    assert list(res.data.columns) == ["symbol", "time", "open", "high", "low", "close", "volume"]
    assert res.receipt["lifecycle_mask_mode"] == "strict"
    assert res.receipt["data_hash"] == "5c112d4a11fb6b2b8ef671bd7f482c573b7fc9ae6808e790f80c9fc54c929a64"
    assert "symbol_lifecycle_ledger" not in res.receipt


def test_us_governed_panel_real_mixed_lifecycle_and_full_us87() -> None:
    """Real US mix: AAPL (active) + EA (terminated 2026-08-04) + CRCL (late IPO 2025-06-05)
    + TYGO (independent start 2023-05-24) + SNDK (independent start 2025-02-24).
    """
    req = DataSliceRequest(
        market="us",
        pool_id="us_selected_equities_v2",
        symbols=("AAPL", "EA", "CRCL", "TYGO", "SNDK"),
        start_date="2022-01-03",
        end_date="2026-09-04",
        as_of_cutoff="2026-09-04",
        lifecycle_mask_mode="governed_panel",
    )
    res1 = get_research_data_slice(req, root=ROOT)
    res2 = get_research_data_slice(req, root=ROOT)

    assert res1.is_ready
    assert res1.data is not None
    df = res1.data
    receipt = res1.receipt

    # Deterministic across repeated runs
    assert receipt["data_hash"] == res2.receipt["data_hash"]
    assert receipt["request_hash"] == res2.receipt["request_hash"]
    assert receipt["slice_id"] == res2.receipt["slice_id"]

    # Non-negotiable governance invariants
    assert receipt["lifecycle_mask_mode"] == "governed_panel"
    assert receipt["pit_certified"] is False
    assert receipt["pit_qualification"] == PIT_QUALIFICATION_OBSERVATION_ONLY
    assert receipt["research_only"] is True
    assert receipt["trade_ready"] is False
    expected_sha = _expected_lifecycle_sha256(ROOT)
    assert receipt["lifecycle_registry_id"] == "symbol_identity_and_lifecycle_v1"
    assert receipt["lifecycle_registry_sha256"] == expected_sha
    assert receipt["source_manifest_hashes"]["lifecycle.symbol_identity_and_lifecycle_v1"] == expected_sha

    # Explicit mask columns in DataFrame
    assert list(df.columns) == [
        "symbol",
        "time",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "is_eligible",
        "ineligible_reason",
    ]
    assert df["is_eligible"].dtype == bool

    ledger = receipt["symbol_lifecycle_ledger"]
    assert set(ledger.keys()) == {"AAPL", "EA", "CRCL", "TYGO", "SNDK"}

    # AAPL: fully active
    assert ledger["AAPL"]["lifecycle_status"] == "active"
    assert ledger["AAPL"]["is_eligible"] is True
    assert ledger["AAPL"]["ineligible_rows"] == 0

    # EA: terminated on 2026-08-04, valid in-life rows retained, zero fabricated post-delisting bars
    assert ledger["EA"]["lifecycle_status"] == "terminated_before_end"
    assert ledger["EA"]["terminal_date"] == "2026-08-04"
    assert ledger["EA"]["last_eligible_date"] == "2026-08-04"
    assert ledger["EA"]["is_eligible"] is True
    ea_rows = df[df["symbol"] == "EA"]
    assert ea_rows["time"].max() == "2026-08-04"
    assert bool(ea_rows["is_eligible"].all()) is True

    # CRCL: late IPO 2025-06-05, zero fabricated pre-IPO bars
    assert ledger["CRCL"]["lifecycle_status"] == "partial_window_late_ipo"
    assert ledger["CRCL"]["first_eligible_date"] == "2025-06-05"
    assert ledger["CRCL"]["observed_first_bar_date"] == "2025-06-05"
    assert ledger["CRCL"]["is_eligible"] is True
    crcl_rows = df[df["symbol"] == "CRCL"]
    assert crcl_rows["time"].min() == "2025-06-05"
    assert bool(crcl_rows["is_eligible"].all()) is True

    # TYGO: pre-SPAC bars before 2023-05-24 explicitly masked is_eligible=False
    assert ledger["TYGO"]["lifecycle_status"] == "partial_window_late_ipo"
    assert ledger["TYGO"]["listing_start_date"] == "2023-05-24"
    assert ledger["TYGO"]["first_eligible_date"] >= "2023-05-24"
    assert ledger["TYGO"]["ineligible_rows"] > 0
    tygo_rows = df[df["symbol"] == "TYGO"]
    assert bool((tygo_rows[tygo_rows["time"] < "2023-05-24"]["is_eligible"] == False).all())  # noqa: E712
    assert set(tygo_rows[tygo_rows["time"] < "2023-05-24"]["ineligible_reason"]) == {"before_listing_start"}
    assert bool((tygo_rows[tygo_rows["time"] >= "2023-05-24"]["is_eligible"] == True).all())  # noqa: E712

    # SNDK: when-issued bars before 2025-02-24 explicitly masked is_eligible=False
    assert ledger["SNDK"]["lifecycle_status"] == "partial_window_late_ipo"
    assert ledger["SNDK"]["listing_start_date"] == "2025-02-24"
    assert ledger["SNDK"]["first_eligible_date"] == "2025-02-24"
    assert ledger["SNDK"]["ineligible_rows"] > 0
    sndk_rows = df[df["symbol"] == "SNDK"]
    assert bool((sndk_rows[sndk_rows["time"] < "2025-02-24"]["is_eligible"] == False).all())  # noqa: E712
    assert bool((sndk_rows[sndk_rows["time"] >= "2025-02-24"]["is_eligible"] == True).all())  # noqa: E712

    # Verify full 87-symbol US pool succeeds end-to-end in governed_panel mode
    us87_symbols = tuple(
        yaml.safe_load((ROOT / "configs/research_universes/us_selected_equities_v2.yaml").read_text(encoding="utf-8"))[
            "symbols"
        ]
    )
    full_req = DataSliceRequest(
        market="us",
        pool_id="us_selected_equities_v2",
        symbols=us87_symbols,
        start_date="2024-01-01",
        end_date="2026-09-04",
        as_of_cutoff="2026-09-04",
        lifecycle_mask_mode="governed_panel",
    )
    full_res = get_research_data_slice(full_req, root=ROOT)
    assert full_res.is_ready
    assert full_res.data is not None
    assert len(full_res.receipt["symbol_lifecycle_ledger"]) == 87
    assert full_res.receipt["eligible_symbol_count"] == 87


def test_cn_governed_panel_real_mix_with_late_ipo_and_pit_dividend_mask() -> None:
    """Real CN mix: 000001 (active) + 301666 (late IPO 2026-04-16) + 688676 (PIT dividend 2026-09-23 > 2026-09-04).

    In strict mode, 688676 blocks the entire slice. In governed_panel mode, 688676 is
    explicitly masked `pit_action_blocked` (`is_eligible=False`) while clean symbols remain eligible.
    """
    strict_res = get_research_data_slice(
        DataSliceRequest(
            market="cn",
            pool_id="cn_selected_equities_v3",
            symbols=("000001", "301666", "688676"),
            start_date="2024-01-01",
            end_date="2026-09-04",
            as_of_cutoff="2026-09-04",
            price_mode="anchored_adjusted",
            lifecycle_mask_mode="strict",
        ),
        root=ROOT,
    )
    assert strict_res.is_blocked
    assert strict_res.data is None
    assert any(
        b["code"] == "PIT_VIOLATION_FUTURE_EVENT_ANNOUNCEMENT" and b["symbol"] == "688676"
        for b in strict_res.receipt["blocked_reasons"]
    )

    panel_res = get_research_data_slice(
        DataSliceRequest(
            market="cn",
            pool_id="cn_selected_equities_v3",
            symbols=("000001", "301666", "688676"),
            start_date="2024-01-01",
            end_date="2026-09-04",
            as_of_cutoff="2026-09-04",
            price_mode="anchored_adjusted",
            lifecycle_mask_mode="governed_panel",
        ),
        root=ROOT,
    )
    assert panel_res.is_ready
    assert panel_res.data is not None
    df = panel_res.data
    ledger = panel_res.receipt["symbol_lifecycle_ledger"]

    assert ledger["000001"]["lifecycle_status"] == "active"
    assert ledger["000001"]["is_eligible"] is True

    assert ledger["301666"]["lifecycle_status"] == "partial_window_late_ipo"
    assert ledger["301666"]["first_eligible_date"] == "2026-04-16"
    assert ledger["301666"]["is_eligible"] is True
    assert df[df["symbol"] == "301666"]["time"].min() == "2026-04-16"

    # 688676: masked pit_action_blocked with is_eligible=False
    assert ledger["688676"]["lifecycle_status"] == "pit_action_blocked"
    assert ledger["688676"]["is_eligible"] is False
    assert ledger["688676"]["eligible_rows"] == 0
    assert ledger["688676"]["ineligible_rows"] > 0
    assert any(ev["announced_date"] == "2026-09-23" for ev in ledger["688676"]["pit_blocked_events"])

    jinpan_rows = df[df["symbol"] == "688676"]
    assert len(jinpan_rows) > 0
    assert bool((jinpan_rows["is_eligible"] == False).all())  # noqa: E712
    assert set(jinpan_rows["ineligible_reason"]) == {"pit_action_blocked"}

    # Clean CN symbols remain is_eligible=True
    clean_rows = df[df["symbol"].isin(["000001", "301666"])]
    assert bool((clean_rows["is_eligible"] == True).all())  # noqa: E712

    # Verify full 130-symbol CN pool succeeds end-to-end in governed_panel mode
    cn130_symbols = tuple(
        yaml.safe_load((ROOT / "configs/research_universes/cn_selected_equities_v3.yaml").read_text(encoding="utf-8"))[
            "symbols"
        ]
    )
    full_cn_res = get_research_data_slice(
        DataSliceRequest(
            market="cn",
            pool_id="cn_selected_equities_v3",
            symbols=cn130_symbols,
            start_date="2024-01-01",
            end_date="2026-09-04",
            as_of_cutoff="2026-09-04",
            price_mode="anchored_adjusted",
            lifecycle_mask_mode="governed_panel",
        ),
        root=ROOT,
    )
    assert full_cn_res.is_ready
    assert full_cn_res.data is not None
    full_cn_ledger = full_cn_res.receipt["symbol_lifecycle_ledger"]
    assert len(full_cn_ledger) == 130
    assert full_cn_ledger["301666"]["lifecycle_status"] == "partial_window_late_ipo"
    for pit_sym in ("688676", "600938"):
        assert full_cn_ledger[pit_sym]["lifecycle_status"] == "pit_action_blocked"
        assert full_cn_ledger[pit_sym]["is_eligible"] is False
    assert full_cn_res.receipt["eligible_symbol_count"] == 128


def test_cn_governed_panel_with_terminated_600837_and_pre_ipo_301666(tmp_path: Path) -> None:
    """CN fixture combining 000001 (active), 600837 (terminated 2025-03-04), 301666 (IPO 2026-04-16),
    and 688676 (PIT dividend 2026-09-23 > cutoff 2026-09-04).
    """
    root = _build_fixture_root(
        tmp_path,
        market="cn",
        pool_id="cn_selected_equities_v3",
        pool_symbols=["000001", "600837", "301666", "688676"],
        bars_by_symbol={
            "000001": _make_bars(["2024-01-02", "2025-03-04", "2026-04-16", "2026-09-04"]),
            # Include a stray post-terminal bar 2025-03-10 to prove it is masked is_eligible=False
            "600837": _make_bars(["2024-01-02", "2025-03-03", "2025-03-04", "2025-03-10"]),
            "301666": _make_bars(["2026-04-16", "2026-09-04"]),
            "688676": _make_bars(["2024-01-02", "2026-09-04"]),
        },
    )
    bridge_dst = root / "data/research/source_reconciliations/cn27/price-basis-v1.json"
    bridge_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "data/research/source_reconciliations/cn27/price-basis-v1.json", bridge_dst)

    # Window 1: 2024-01-01 .. 2026-09-04 (spans 600837 termination & 301666 IPO)
    res_span = get_research_data_slice(
        DataSliceRequest(
            market="cn",
            pool_id="cn_selected_equities_v3",
            symbols=("000001", "600837", "301666", "688676"),
            start_date="2024-01-01",
            end_date="2026-09-04",
            as_of_cutoff="2026-09-04",
            lifecycle_mask_mode="governed_panel",
        ),
        root=root,
    )
    assert res_span.is_ready
    assert res_span.data is not None
    ledger = res_span.receipt["symbol_lifecycle_ledger"]

    assert ledger["000001"]["lifecycle_status"] == "active"
    assert ledger["301666"]["lifecycle_status"] == "partial_window_late_ipo"
    assert ledger["688676"]["lifecycle_status"] == "pit_action_blocked"
    assert ledger["600837"]["lifecycle_status"] == "terminated_before_end"
    assert ledger["600837"]["terminal_date"] == "2025-03-04"
    assert ledger["600837"]["last_eligible_date"] == "2025-03-04"
    assert ledger["600837"]["eligible_rows"] == 3
    assert ledger["600837"]["ineligible_rows"] == 1
    post_term = res_span.data[
        (res_span.data["symbol"] == "600837") & (res_span.data["time"] == "2025-03-10")
    ]
    assert len(post_term) == 1
    assert bool(post_term.iloc[0]["is_eligible"]) is False
    assert post_term.iloc[0]["ineligible_reason"] == "after_terminal_date"

    # Window 2: 2025-04-01 .. 2026-04-01 (after 600837 terminated, before 301666 IPO)
    res_mid = get_research_data_slice(
        DataSliceRequest(
            market="cn",
            pool_id="cn_selected_equities_v3",
            symbols=("000001", "600837", "301666"),
            start_date="2025-04-01",
            end_date="2026-04-01",
            as_of_cutoff="2026-09-04",
            lifecycle_mask_mode="governed_panel",
        ),
        root=root,
    )
    # 000001 has no bars strictly inside 2025-04-01..2026-04-01 in this minimal fixture unless we add one,
    # so let's verify with a bar inside that window
    (root / "data/research/market_evidence/cn/symbols/000001.json").write_text(
        json.dumps(
            {
                "symbol": "000001",
                "market": "cn",
                "bars": _make_bars(["2024-01-02", "2025-06-02", "2026-04-16", "2026-09-04"]),
            }
        ),
        encoding="utf-8",
    )
    res_mid = get_research_data_slice(
        DataSliceRequest(
            market="cn",
            pool_id="cn_selected_equities_v3",
            symbols=("000001", "600837", "301666"),
            start_date="2025-04-01",
            end_date="2026-04-01",
            as_of_cutoff="2026-09-04",
            lifecycle_mask_mode="governed_panel",
        ),
        root=root,
    )
    assert res_mid.is_ready
    assert res_mid.data is not None
    mid_ledger = res_mid.receipt["symbol_lifecycle_ledger"]
    assert mid_ledger["000001"]["lifecycle_status"] == "active"
    assert mid_ledger["600837"]["lifecycle_status"] == "terminated_after_date"
    assert mid_ledger["600837"]["is_eligible"] is False
    assert mid_ledger["301666"]["lifecycle_status"] == "not_yet_listed"
    assert mid_ledger["301666"]["is_eligible"] is False


def test_us_corporate_action_jsonl_pit_check_strict_and_governed_panel(tmp_path: Path) -> None:
    """Explicit corporate_action_store_path (JSONL) covers US87 PIT checks in both modes.

    - Event announced ON cutoff (`2026-09-04T18:00:00+00:00`) is clean (NOT blocked).
    - Event announced AFTER cutoff (`2026-09-10T00:00:00+00:00`) blocks in `strict` mode
      and masks ONLY the affected symbol (`pit_action_blocked`) in `governed_panel` mode.
    """
    root = _build_fixture_root(
        tmp_path,
        market="us",
        pool_id="us_selected_equities_v2",
        pool_symbols=["AAPL", "MSFT", "NVDA"],
        bars_by_symbol={
            "AAPL": _make_bars(["2026-08-03", "2026-09-02", "2026-09-04"]),
            "MSFT": _make_bars(["2026-08-03", "2026-09-02", "2026-09-04"]),
            "NVDA": _make_bars(["2026-08-03", "2026-09-02", "2026-09-04"]),
        },
    )
    ca_jsonl = root / "custom_us_actions.jsonl"
    ca_records = [
        # On cutoff date -> CLEAN
        {
            "market": "us",
            "symbol": "AAPL",
            "event_type": "cash_dividend",
            "announced_at": "2026-09-04T18:00:00+00:00",
            "ex_date": "2026-09-04",
        },
        # After cutoff date with ex_date inside window -> PIT VIOLATION
        {
            "market": "us",
            "symbol": "NVDA",
            "event_type": "cash_dividend",
            "announced_at": "2026-09-10T00:00:00+00:00",
            "ex_date": "2026-09-02",
        },
    ]
    ca_jsonl.write_text("\n".join(json.dumps(r) for r in ca_records) + "\n", encoding="utf-8")

    # 1. Strict mode blocks entire slice
    strict_res = get_research_data_slice(
        DataSliceRequest(
            market="us",
            pool_id="us_selected_equities_v2",
            symbols=("AAPL", "MSFT", "NVDA"),
            start_date="2026-08-01",
            end_date="2026-09-04",
            as_of_cutoff="2026-09-04",
            price_mode="raw",
            lifecycle_mask_mode="strict",
            corporate_action_store_path="custom_us_actions.jsonl",
        ),
        root=root,
    )
    assert strict_res.is_blocked
    assert any(
        b["code"] == "PIT_VIOLATION_FUTURE_EVENT_ANNOUNCEMENT" and b["symbol"] == "NVDA"
        for b in strict_res.receipt["blocked_reasons"]
    )

    # 2. governed_panel masks ONLY NVDA while AAPL (on-cutoff) & MSFT stay eligible
    panel_res = get_research_data_slice(
        DataSliceRequest(
            market="us",
            pool_id="us_selected_equities_v2",
            symbols=("AAPL", "MSFT", "NVDA"),
            start_date="2026-08-01",
            end_date="2026-09-04",
            as_of_cutoff="2026-09-04",
            price_mode="raw",
            lifecycle_mask_mode="governed_panel",
            corporate_action_store_path="custom_us_actions.jsonl",
        ),
        root=root,
    )
    assert panel_res.is_ready
    assert panel_res.data is not None
    ledger = panel_res.receipt["symbol_lifecycle_ledger"]
    assert ledger["AAPL"]["lifecycle_status"] == "active"
    assert ledger["MSFT"]["lifecycle_status"] == "active"
    assert ledger["NVDA"]["lifecycle_status"] == "pit_action_blocked"
    assert ledger["NVDA"]["is_eligible"] is False
    assert "corporate_actions.explicit_store" in panel_res.receipt["source_manifest_hashes"]

    # 3. Governed bundle events.jsonl is auto-discovered without corporate_action_store_path
    governed_jsonl = (
        root / "data/research/model_data_bundle_v1/sources/us_events/corporate_actions/events.jsonl"
    )
    governed_jsonl.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ca_jsonl, governed_jsonl)
    auto_res = get_research_data_slice(
        DataSliceRequest(
            market="us",
            pool_id="us_selected_equities_v2",
            symbols=("AAPL", "MSFT", "NVDA"),
            start_date="2026-08-01",
            end_date="2026-09-04",
            as_of_cutoff="2026-09-04",
            price_mode="raw",
            lifecycle_mask_mode="governed_panel",
        ),
        root=root,
    )
    assert auto_res.is_ready
    assert auto_res.receipt["symbol_lifecycle_ledger"]["NVDA"]["lifecycle_status"] == "pit_action_blocked"
    assert auto_res.receipt["symbol_lifecycle_ledger"]["AAPL"]["lifecycle_status"] == "active"
    assert (
        "corporate_actions.us_selected_equities_v2.events_jsonl"
        in auto_res.receipt["source_manifest_hashes"]
    )


def test_unexplained_missing_file_and_missing_column_honest_data_missing(tmp_path: Path) -> None:
    """Unexplained missing file or missing required field is reported as `data_missing`,
    never disguised as a normal late IPO; corrupted JSON raises fail-closed.
    """
    root = _build_fixture_root(
        tmp_path,
        market="us",
        pool_id="us_selected_equities_v2",
        pool_symbols=["AAPL", "MSFT", "NVDA"],
        bars_by_symbol={
            "AAPL": _make_bars(["2026-08-03", "2026-08-04"]),
            # MSFT missing required column `volume`
            "MSFT": [{"time": "2026-08-03", "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5}],
            # NVDA file intentionally omitted -> unexplained missing file
        },
    )

    res = get_research_data_slice(
        DataSliceRequest(
            market="us",
            pool_id="us_selected_equities_v2",
            symbols=("AAPL", "MSFT", "NVDA"),
            start_date="2026-08-01",
            end_date="2026-08-05",
            as_of_cutoff="2026-08-05",
            lifecycle_mask_mode="governed_panel",
        ),
        root=root,
    )
    assert res.is_ready
    assert res.data is not None
    ledger = res.receipt["symbol_lifecycle_ledger"]
    assert ledger["AAPL"]["lifecycle_status"] == "active"
    assert ledger["MSFT"]["lifecycle_status"] == "data_missing"
    assert ledger["MSFT"]["is_eligible"] is False
    assert "volume" in ledger["MSFT"]["reason"]
    assert ledger["NVDA"]["lifecycle_status"] == "data_missing"
    assert ledger["NVDA"]["is_eligible"] is False
    assert set(res.data["symbol"].unique()) == {"AAPL"}

    # Corrupted JSON file must raise fail-closed
    (root / "data/research/market_evidence/us/symbols/NVDA.json").write_text("{corrupt json", encoding="utf-8")
    with pytest.raises(ResearchDataSliceError, match="Corrupted symbol evidence file"):
        get_research_data_slice(
            DataSliceRequest(
                market="us",
                pool_id="us_selected_equities_v2",
                symbols=("AAPL", "NVDA"),
                start_date="2026-08-01",
                end_date="2026-08-05",
                as_of_cutoff="2026-08-05",
                lifecycle_mask_mode="governed_panel",
            ),
            root=root,
        )


def test_hard_global_fail_closed_invariants_in_governed_panel(tmp_path: Path) -> None:
    """Hard global blocks stay enforced in governed_panel mode:
    1. end_date > as_of_cutoff -> blocked (PIT_VIOLATION_LOOKAHEAD_CUTOFF), data=None
    2. zero eligible symbols remaining -> blocked (NO_ELIGIBLE_SYMBOLS), data=None
    3. unknown lifecycle_mask_mode -> raises ResearchDataSliceError
    4. missing explicit corporate_action_store_path -> raises ResearchDataSliceError
    """
    # 1. Temporal lookahead ALWAYS blocks globally
    lookahead_res = get_research_data_slice(
        DataSliceRequest(
            market="us",
            pool_id="us_selected_equities_v2",
            symbols=("AAPL", "EA"),
            start_date="2024-01-01",
            end_date="2026-09-10",
            as_of_cutoff="2026-09-04",
            lifecycle_mask_mode="governed_panel",
        ),
        root=ROOT,
    )
    assert lookahead_res.is_blocked
    assert lookahead_res.data is None
    assert lookahead_res.receipt["pit_qualification"] == PIT_QUALIFICATION_BLOCKED
    assert any(b["code"] == "PIT_VIOLATION_LOOKAHEAD_CUTOFF" for b in lookahead_res.receipt["blocked_reasons"])

    # 2. Zero eligible symbols remaining -> blocked with full ledger retained
    zero_elig_res = get_research_data_slice(
        DataSliceRequest(
            market="cn",
            pool_id="cn_selected_equities_v3",
            symbols=("301666", "688676"),
            start_date="2024-01-01",
            end_date="2025-01-01",
            as_of_cutoff="2026-09-04",
            price_mode="anchored_adjusted",
            lifecycle_mask_mode="governed_panel",
        ),
        root=ROOT,
    )
    assert zero_elig_res.is_blocked
    assert zero_elig_res.data is None
    assert zero_elig_res.receipt["total_rows"] == 0
    assert any(b["code"] == "NO_ELIGIBLE_SYMBOLS" for b in zero_elig_res.receipt["blocked_reasons"])
    assert zero_elig_res.receipt["symbol_lifecycle_ledger"]["301666"]["lifecycle_status"] == "not_yet_listed"
    assert zero_elig_res.receipt["symbol_lifecycle_ledger"]["688676"]["lifecycle_status"] == "pit_action_blocked"

    # 3. Unknown lifecycle_mask_mode fails closed
    with pytest.raises(ResearchDataSliceError, match="Unsupported lifecycle_mask_mode"):
        DataSliceRequest(
            market="us",
            pool_id="us_selected_equities_v2",
            symbols=("AAPL",),
            start_date="2024-01-01",
            end_date="2024-06-01",
            as_of_cutoff="2024-06-01",
            lifecycle_mask_mode="permissive",  # type: ignore[arg-type]
        )

    with pytest.raises(ResearchDataSliceError, match="Unsupported lifecycle_mask_mode"):
        DataSliceRequest.from_dict(
            {
                "market": "us",
                "pool_id": "us_selected_equities_v2",
                "symbols": ["AAPL"],
                "start_date": "2024-01-01",
                "end_date": "2024-06-01",
                "as_of_cutoff": "2024-06-01",
                "lifecycle_mask_mode": "unknown_mode",
            }
        )

    # 4. Missing explicit corporate action store fails closed
    with pytest.raises(ResearchDataSliceError, match="Corporate action store missing"):
        get_research_data_slice(
            DataSliceRequest(
                market="us",
                pool_id="us_selected_equities_v2",
                symbols=("AAPL",),
                start_date="2024-01-01",
                end_date="2024-06-01",
                as_of_cutoff="2024-06-01",
                lifecycle_mask_mode="governed_panel",
                corporate_action_store_path=str(tmp_path / "does_not_exist.jsonl"),
            ),
            root=ROOT,
        )


def test_cli_data_slice_governed_panel_flag(tmp_path: Path) -> None:
    """CLI supports --lifecycle-mask-mode governed_panel and emits full ledger."""
    out_file = tmp_path / "governed_panel_receipt.json"
    exit_code = cli_main(
        [
            "--root",
            str(ROOT),
            "data",
            "slice",
            "--market",
            "us",
            "--pool",
            "us_selected_equities_v2",
            "--symbols",
            "AAPL,EA,CRCL",
            "--start",
            "2024-01-01",
            "--end",
            "2026-09-04",
            "--cutoff",
            "2026-09-04",
            "--lifecycle-mask-mode",
            "governed_panel",
            "--output",
            str(out_file),
        ]
    )
    assert exit_code == 0
    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert payload["status"] == "ready"
    assert payload["lifecycle_mask_mode"] == "governed_panel"
    assert set(payload["symbol_lifecycle_ledger"].keys()) == {"AAPL", "EA", "CRCL"}
    assert payload["symbol_lifecycle_ledger"]["EA"]["lifecycle_status"] == "terminated_before_end"
    assert payload["symbol_lifecycle_ledger"]["CRCL"]["lifecycle_status"] == "partial_window_late_ipo"


def test_pit_timezone_aware_cn_utc_rollover_blocked(tmp_path: Path) -> None:
    """CN event with 2026-09-04T18:00:00+00:00 (= 2026-09-05 02:00 CST) is post-cutoff for 2026-09-04."""
    root = _build_fixture_root(
        tmp_path,
        market="cn",
        pool_id="cn_selected_equities_v3",
        pool_symbols=["000001", "600519"],
        bars_by_symbol={
            "000001": _make_bars(["2026-08-03", "2026-09-04"]),
            "600519": _make_bars(["2026-08-03", "2026-09-04"]),
        },
    )
    ca_path = root / "cn_tz_actions.jsonl"
    ca_path.write_text(
        json.dumps(
            {
                "market": "cn",
                "symbol": "600519",
                "event_type": "cash_dividend",
                "announced_at": "2026-09-04T18:00:00+00:00",  # 2026-09-05 02:00 CST > 2026-09-04
                "ex_date": "2026-09-04",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    strict_res = get_research_data_slice(
        DataSliceRequest(
            market="cn",
            pool_id="cn_selected_equities_v3",
            symbols=("000001", "600519"),
            start_date="2026-08-01",
            end_date="2026-09-04",
            as_of_cutoff="2026-09-04",
            price_mode="anchored_adjusted",
            lifecycle_mask_mode="strict",
            corporate_action_store_path="cn_tz_actions.jsonl",
        ),
        root=root,
    )
    assert strict_res.is_blocked
    assert any(
        b["code"] == "PIT_VIOLATION_FUTURE_EVENT_ANNOUNCEMENT" and b["symbol"] == "600519"
        for b in strict_res.receipt["blocked_reasons"]
    )

    panel_res = get_research_data_slice(
        DataSliceRequest(
            market="cn",
            pool_id="cn_selected_equities_v3",
            symbols=("000001", "600519"),
            start_date="2026-08-01",
            end_date="2026-09-04",
            as_of_cutoff="2026-09-04",
            price_mode="anchored_adjusted",
            lifecycle_mask_mode="governed_panel",
            corporate_action_store_path="cn_tz_actions.jsonl",
        ),
        root=root,
    )
    assert panel_res.is_ready
    ledger = panel_res.receipt["symbol_lifecycle_ledger"]
    assert ledger["000001"]["lifecycle_status"] == "active"
    assert ledger["600519"]["lifecycle_status"] == "pit_action_blocked"
    assert ledger["600519"]["is_eligible"] is False
    assert ledger["600519"]["pit_blocked_events"][0]["announced_date"] == "2026-09-05"


def test_pit_us_market_close_boundary_pre_vs_post_close(tmp_path: Path) -> None:
    """US event at 2026-09-04T21:00:00+00:00 (= 17:00 EDT, post-close) is blocked,
    whereas 2026-09-04T18:00:00+00:00 (= 14:00 EDT, pre-close) is accepted.
    """
    root = _build_fixture_root(
        tmp_path,
        market="us",
        pool_id="us_selected_equities_v2",
        pool_symbols=["AAPL", "MSFT"],
        bars_by_symbol={
            "AAPL": _make_bars(["2026-08-03", "2026-09-04"]),
            "MSFT": _make_bars(["2026-08-03", "2026-09-04"]),
        },
    )
    ca_path = root / "us_close_actions.jsonl"
    ca_records = [
        # 14:00 EDT on cutoff -> pre-close -> ACCEPTED
        {
            "market": "us",
            "symbol": "AAPL",
            "event_type": "cash_dividend",
            "announced_at": "2026-09-04T18:00:00+00:00",
            "ex_date": "2026-09-04",
        },
        # 17:00 EDT on cutoff -> post-close (> 16:00 EDT) -> BLOCKED
        {
            "market": "us",
            "symbol": "MSFT",
            "event_type": "cash_dividend",
            "announced_at": "2026-09-04T21:00:00+00:00",
            "ex_date": "2026-09-04",
        },
    ]
    ca_path.write_text("\n".join(json.dumps(r) for r in ca_records) + "\n", encoding="utf-8")

    panel_res = get_research_data_slice(
        DataSliceRequest(
            market="us",
            pool_id="us_selected_equities_v2",
            symbols=("AAPL", "MSFT"),
            start_date="2026-08-01",
            end_date="2026-09-04",
            as_of_cutoff="2026-09-04",
            price_mode="raw",
            lifecycle_mask_mode="governed_panel",
            corporate_action_store_path="us_close_actions.jsonl",
        ),
        root=root,
    )
    assert panel_res.is_ready
    ledger = panel_res.receipt["symbol_lifecycle_ledger"]
    assert ledger["AAPL"]["lifecycle_status"] == "active"
    assert ledger["AAPL"]["is_eligible"] is True
    assert ledger["MSFT"]["lifecycle_status"] == "pit_action_blocked"
    assert ledger["MSFT"]["is_eligible"] is False
    assert ledger["MSFT"]["pit_blocked_events"][0]["trigger_field"] == "announced_at"
    assert ledger["MSFT"]["pit_blocked_events"][0]["trigger_timestamp"] == "2026-09-04T21:00:00+00:00"


def test_pit_checks_available_at_and_empty_announced_at_fallback(tmp_path: Path) -> None:
    """ADR-0005 §2.3 & fail-closed empty announced_at:
    - announced_at='2026-09-04' + available_at='2026-09-05T00:00:00+00:00' -> PIT violation on available_at.
    - announced_at='' + ex_date='2026-09-10' (> cutoff '2026-09-04') -> fail-closed PIT violation on ex_date.
    - Also verifies unsorted bars compute min/max observed and eligible dates accurately.
    """
    root = _build_fixture_root(
        tmp_path,
        market="us",
        pool_id="us_selected_equities_v2",
        pool_symbols=["AAPL", "MSFT", "NVDA"],
        bars_by_symbol={
            # Unsorted bar order to test min/max hardening
            "AAPL": _make_bars(["2026-09-04", "2026-08-03", "2026-08-15"]),
            "MSFT": _make_bars(["2026-08-03", "2026-09-04"]),
            "NVDA": _make_bars(["2026-08-03", "2026-09-04"]),
        },
    )
    ca_path = root / "us_adr0005_actions.jsonl"
    ca_records = [
        # announced_at on cutoff, but available_at is next day -> MUST BLOCK on available_at
        {
            "market": "us",
            "symbol": "MSFT",
            "event_type": "cash_dividend",
            "announced_at": "2026-09-04",
            "available_at": "2026-09-05T00:00:00+00:00",
            "ex_date": "2026-09-04",
        },
        # empty announced_at -> MUST fail closed on ex_date > cutoff
        {
            "market": "us",
            "symbol": "NVDA",
            "event_type": "cash_dividend",
            "announced_at": "",
            "ex_date": "2026-09-10",
        },
    ]
    ca_path.write_text("\n".join(json.dumps(r) for r in ca_records) + "\n", encoding="utf-8")

    # Strict mode blocks both MSFT and NVDA
    strict_res = get_research_data_slice(
        DataSliceRequest(
            market="us",
            pool_id="us_selected_equities_v2",
            symbols=("AAPL", "MSFT", "NVDA"),
            start_date="2026-08-01",
            end_date="2026-09-04",
            as_of_cutoff="2026-09-04",
            price_mode="anchored_adjusted",
            lifecycle_mask_mode="strict",
            corporate_action_store_path="us_adr0005_actions.jsonl",
        ),
        root=root,
    )
    assert strict_res.is_blocked
    blocked_syms = {
        b["symbol"]
        for b in strict_res.receipt["blocked_reasons"]
        if b["code"] == "PIT_VIOLATION_FUTURE_EVENT_ANNOUNCEMENT"
    }
    assert blocked_syms == {"MSFT", "NVDA"}

    # governed_panel masks MSFT & NVDA while keeping AAPL eligible with exact min/max dates
    panel_res = get_research_data_slice(
        DataSliceRequest(
            market="us",
            pool_id="us_selected_equities_v2",
            symbols=("AAPL", "MSFT", "NVDA"),
            start_date="2026-08-01",
            end_date="2026-09-04",
            as_of_cutoff="2026-09-04",
            price_mode="anchored_adjusted",
            lifecycle_mask_mode="governed_panel",
            corporate_action_store_path="us_adr0005_actions.jsonl",
        ),
        root=root,
    )
    assert panel_res.is_ready
    ledger = panel_res.receipt["symbol_lifecycle_ledger"]

    assert ledger["AAPL"]["lifecycle_status"] == "active"
    assert ledger["AAPL"]["observed_first_bar_date"] == "2026-08-03"
    assert ledger["AAPL"]["observed_last_bar_date"] == "2026-09-04"
    assert ledger["AAPL"]["first_eligible_date"] == "2026-08-03"
    assert ledger["AAPL"]["last_eligible_date"] == "2026-09-04"

    assert ledger["MSFT"]["lifecycle_status"] == "pit_action_blocked"
    assert ledger["MSFT"]["pit_blocked_events"][0]["trigger_field"] == "available_at"
    assert ledger["MSFT"]["pit_blocked_events"][0]["trigger_timestamp"] == "2026-09-05T00:00:00+00:00"

    assert ledger["NVDA"]["lifecycle_status"] == "pit_action_blocked"
    assert ledger["NVDA"]["pit_blocked_events"][0]["trigger_field"] == "ex_date"
    assert ledger["NVDA"]["pit_blocked_events"][0]["trigger_timestamp"] == "2026-09-10"

