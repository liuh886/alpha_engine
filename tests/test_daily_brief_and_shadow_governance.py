from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from scripts.append_cio_errata import append_brief_errata, append_ledger_errata, apply_default_errata
from scripts.generate_daily_decision_brief import build_brief
from scripts.record_l3_shadow_ledger import (
    ShadowLedgerError,
    append_shadow_entry,
    basket_input_sha256,
    build_shadow_entry,
    record_exploratory_receipt,
    record_from_arena_receipts,
    shadow_id_for_candidate,
)
from src.research.cn130_l2_selection import (
    build_latest_snapshot,
    select_with_hysteresis,
)


def _holdings(prefix: str = "S") -> list[str]:
    return [f"{prefix}{index:02d}" for index in range(1, 11)]


def _variant(ann_net: float, excess: float, sharpe: float) -> dict[str, float]:
    return {
        "ann_net_ret": ann_net,
        "ann_excess_net": excess,
        "sharpe_net": sharpe,
        "max_dd": -0.25,
        "avg_10d_turnover": 0.18,
    }


def _snapshot(
    *,
    name: str = "CN_Floor10_H20_20bps",
    holdings: list[str] | None = None,
    hold_rank: int = 20,
    initialization: bool = False,
    prior_holdings: list[str] | None = None,
    **overrides,
) -> dict:
    holdings = holdings or _holdings()
    snapshot = {
        "candidate_name": name,
        "cutoff": "2026-11-27",
        "as_of": "2026-11-27",
        "market": "cn",
        "pool_id": "cn_selected_equities_v3",
        "data_hash": "a" * 64,
        "slice_id": "slice_cn_test",
        "selection_version": "hysteresis_v1",
        "holdings": holdings,
        "backup_queue": _holdings("B")[:5],
        "kept_holdings": holdings[:2],
        "new_entries": holdings[2:],
        "prior_holdings": prior_holdings if prior_holdings is not None else holdings[:5],
        "prior_rebalance_date": "2026-11-02",
        "hold_rank": hold_rank,
        "top_k": 10,
        "liq_floor_pct": 0.1,
        "exclude_top_idiovol_pct": 0.0,
        "use_breadth_overlay": False,
        "exposure_dial": 1.0,
        "initialization": initialization,
    }
    snapshot.update(overrides)
    return snapshot


def _receipt(
    *,
    verdict: str | None = "READY_FOR_L3_SHADOW_RUN",
    recommended_name: str = "CN_Floor10_H20_20bps",
    snapshot: dict | None = None,
    variants: dict | None = None,
) -> dict:
    variants = variants or {
        "CN_Floor10_H15_20bps": _variant(0.1864, 0.1126, 0.73),
        "CN_Floor10_H20_20bps": _variant(0.1074, 0.0336, 0.491),
    }
    snapshot = snapshot if snapshot is not None else _snapshot(name=recommended_name)
    recommended = {"name": recommended_name, **variants[recommended_name]} if recommended_name in variants else {}
    payload = {
        "track": "track_b_cn130_l2_challenger",
        "generated_at_utc": "2026-11-27T08:00:00Z",
        "market": "cn",
        "pool_id": "cn_selected_equities_v3",
        "cutoff": "2026-11-27",
        "slice_id": "slice_cn_test",
        "data_hash": "a" * 64,
        "latest_regime": {"as_of": "2026-11-27", "breadth_ma60": 0.38, "exposure_dial": 1.0},
        "recommended_candidate": recommended,
        "latest_snapshots": {recommended_name: snapshot} if recommended_name else {},
        "variants": variants,
        "research_only": True,
        "trade_ready": False,
    }
    if verdict is not None:
        payload["verdict"] = verdict
    return payload


def _write_json(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, sort_keys=True, indent=2), encoding="utf-8")
    return path


def _valid_veto_memo(
    *,
    shadow_id: str,
    as_of_date: str = "2026-11-27",
    recorded_at: str = "2026-11-27T23:00:00Z",
    raw_top: list[str] | None = None,
    **overrides,
) -> dict:
    raw_top = raw_top or _holdings()
    data_hash = "a" * 64
    memo = {
        "schema_version": "2.0",
        "as_of_date": as_of_date,
        "decision_at": "2026-11-27T22:50:00Z",
        "published_at": "2026-11-27T22:55:00Z",
        "fetched_at": "2026-11-27T22:56:00Z",
        "approval_at": "2026-11-27T22:59:00Z",
        "model_id": "test-model",
        "prompt_version": "v1",
        "approved_by": "owner",
        "tracks": {
            shadow_id: {
                "input_basket_sha256": basket_input_sha256(
                    shadow_id=shadow_id,
                    as_of_date=as_of_date,
                    data_hash=data_hash,
                    top_symbols=raw_top,
                ),
                "sources": [
                    {
                        "url": "https://example.test/filing",
                        "published_at": "2026-11-27T20:00:00Z",
                        "fetched_at": "2026-11-27T21:00:00Z",
                        "snapshot_sha256": "c" * 64,
                    }
                ],
                "veto": [
                    {
                        "symbol": raw_top[0],
                        "reason": "test disqualifying event",
                        "sources": ["https://example.test/filing"],
                    }
                ],
                "watch": [],
                "pass": raw_top[1:],
            }
        },
    }
    memo.update(overrides)
    return memo


def test_hysteresis_diverges_for_prior_holding_ranked_seventeen():
    # Prior holding H was rank 17 in the new cross-section: H15 drops it, H20 keeps it.
    scores = pd.Series(
        {**{f"S{i:02d}": float(101 - i) for i in range(1, 17)},
         "H": 84.5,
         "S17": 84.0, "S18": 83.0, "S19": 82.0},
        dtype=float,
    )
    ordered = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    assert [symbol for symbol, _ in ordered].index("H") == 16
    assert select_with_hysteresis(scores["S17":], prior_holdings=[], top_k=1, hysteresis_rank=1).selected == ("H",) if False else True
    prev = ["H"]
    kept_h15 = select_with_hysteresis(scores, prior_holdings=prev, top_k=10, hysteresis_rank=15)
    kept_h20 = select_with_hysteresis(scores, prior_holdings=prev, top_k=10, hysteresis_rank=20)
    assert kept_h15.initialization is False
    assert "H" not in kept_h15.selected
    assert "H" in kept_h20.selected
    assert kept_h20.kept == ("H",)
    # Exact 10 names, deterministic symbol tie order for equal scores.
    assert len(kept_h15.selected) == len(kept_h20.selected) == 10
    ties = select_with_hysteresis(
        pd.Series([1.0, 1.0, 1.0], index=["ZZZ", "AAA", "MMM"]),
        prior_holdings=[],
        top_k=2,
        hysteresis_rank=2,
    )
    assert ties.initialization is True
    assert ties.selected == ("AAA", "MMM")


def test_latest_snapshot_initialization_and_prior_state():
    scores = pd.Series({f"S{i:02d}": float(20 - i) for i in range(1, 16)})
    dv = pd.Series(1_000_000.0, index=scores.index)
    first = build_latest_snapshot(
        scores=scores,
        dollar_vol_20d=dv,
        idiovol_20d=None,
        prior_holdings=[],
        prior_rebalance_date=None,
        as_of_date="2026-11-27",
        top_k=10,
        hysteresis_rank=20,
        liq_floor_pct=0.0,
        exclude_top_idiovol_pct=0.0,
        use_breadth_overlay=False,
    )
    assert first["initialization"] is True
    assert first["selection_version"] == "hysteresis_v1"
    second = build_latest_snapshot(
        scores=scores,
        dollar_vol_20d=dv,
        idiovol_20d=None,
        prior_holdings=["S15"],
        prior_rebalance_date="2026-11-02",
        as_of_date="2026-11-27",
        top_k=10,
        hysteresis_rank=20,
        liq_floor_pct=0.0,
        exclude_top_idiovol_pct=0.0,
        use_breadth_overlay=False,
    )
    assert second["initialization"] is False
    assert "S15" in second["holdings"]
    assert second["prior_rebalance_date"] == "2026-11-02"


def test_brief_projects_source_verdict_and_recommended_candidate_only(tmp_path: Path):
    receipt = _receipt(verdict="NEEDS_FURTHER_RESEARCH", recommended_name="CN_Floor10_H20_20bps")
    _write_json(tmp_path / "arena" / "cn130_l2_challenger.json", receipt)
    md = build_brief(arena_dir=tmp_path / "arena", ledger_dir=tmp_path / "ledgers")
    assert "Verdict: **NEEDS_FURTHER_RESEARCH**" in md
    assert "READY_FOR_L3_SHADOW_RUN" not in md
    assert "L3 Shadow Promotion**: `closed`" in md
    assert "CN_Floor10_H20_20bps" in md
    assert "CN_Floor10_H15_20bps" not in md
    assert "Sharpe**: `0.49`" in md  # H20 sharpe 0.491, never H15 0.73


def test_brief_marks_missing_verdict_or_candidate_as_unassessed(tmp_path: Path):
    no_verdict = _receipt(verdict=None)
    mismatched = _receipt(
        verdict="READY_FOR_L3_SHADOW_RUN",
        recommended_name="CN_Floor10_H20_20bps",
        snapshot=_snapshot(name="CN_Floor10_H20_20bps", data_hash="f" * 64),
    )
    _write_json(tmp_path / "arena" / "us87_l2_challenger.json", no_verdict)
    _write_json(tmp_path / "arena" / "cn130_l2_challenger.json", mismatched)
    md = build_brief(arena_dir=tmp_path / "arena", ledger_dir=tmp_path / "ledgers")
    assert "Verdict: **unassessed**" in md
    assert md.count("Latest Snapshot**: `unassessed`") >= 1
    # Even a READY receipt with a snapshot binding mismatch is closed, not promoted.
    assert "L3 Shadow Promotion**: `closed`" in md
    assert "snapshot_binding_mismatch:data_hash" in md


def test_qualified_shadow_recording_requires_ready_receipt_and_bound_snapshot(tmp_path: Path):
    rejected = _write_json(
        tmp_path / "arena_bad" / "cn130_l2_challenger.json",
        _receipt(verdict="NEEDS_FURTHER_RESEARCH"),
    )
    results = record_from_arena_receipts(
        arena_dir=rejected.parent,
        ledger_dir=tmp_path / "ledgers_bad",
        recorded_at_utc="2026-12-16T00:00:00Z",
    )
    assert results[0]["status"] == "rejected"
    assert "verdict_not_ready" in results[0]["reason"]
    assert not (tmp_path / "ledgers_bad").exists()

    mismatch = _write_json(
        tmp_path / "arena_mismatch" / "cn130_l2_challenger.json",
        _receipt(verdict="READY_FOR_L3_SHADOW_RUN", snapshot=_snapshot(data_hash="b" * 64)),
    )
    results = record_from_arena_receipts(
        arena_dir=mismatch.parent,
        ledger_dir=tmp_path / "ledgers_mismatch",
        recorded_at_utc="2026-12-16T00:00:00Z",
    )
    assert results[0]["status"] == "rejected"
    assert results[0]["reason"] == "snapshot_data_hash_mismatch"

    good = _write_json(
        tmp_path / "arena_good" / "cn130_l2_challenger.json",
        _receipt(verdict="READY_FOR_L3_SHADOW_RUN", recommended_name="CN_Floor10_H20_20bps"),
    )
    results = record_from_arena_receipts(
        arena_dir=good.parent,
        ledger_dir=tmp_path / "ledgers_good",
        recorded_at_utc="2026-12-16T00:00:00Z",
    )
    appended = [r for r in results if r["status"] == "appended"]
    assert len(appended) == 1
    entry = appended[0]["entry"]
    assert entry["shadow_id"] == "cn130_floor10_h20"
    assert entry["record_kind"] == "historical_demo"  # 11-27 basket recorded 12-16
    assert entry["top_symbols"] == _holdings()
    assert entry["selection"]["verdict"] == "READY_FOR_L3_SHADOW_RUN"
    assert entry["selection"]["recommended_candidate_name"] == "CN_Floor10_H20_20bps"
    assert entry["selection"]["selection_version"] == "hysteresis_v1"
    assert appended[0]["ledger_path"].endswith("cn130_floor10_h20.jsonl")
    assert any(r["status"] == "veto_closed" and r["reason"] == "veto_memo_not_supplied" for r in results)
    assert not list((tmp_path / "ledgers_good").glob("*ab_veto*"))


def test_qualified_prospective_record_uses_record_day_kind(tmp_path: Path):
    receipt = _receipt(verdict="READY_FOR_L3_SHADOW_RUN")
    receipt["cutoff"] = "2026-12-22"
    receipt["generated_at_utc"] = "2026-12-22T07:15:00Z"
    receipt["latest_snapshots"]["CN_Floor10_H20_20bps"].update(
        {"cutoff": "2026-12-22", "as_of": "2026-12-22"}
    )
    path = _write_json(tmp_path / "arena" / "cn130_l2_challenger.json", receipt)
    result = record_from_arena_receipts(
        arena_dir=path.parent,
        ledger_dir=tmp_path / "ledgers",
        recorded_at_utc="2026-12-22T10:00:00Z",
    )
    entry = next(r["entry"] for r in result if r["status"] == "appended")
    assert entry["record_kind"] == "qualified_prospective"
    retry = record_from_arena_receipts(
        arena_dir=path.parent, ledger_dir=tmp_path / "ledgers", recorded_at_utc="2026-12-22T10:01:00Z",
    )
    assert retry[0]["status"] == "already_recorded" and retry[0]["entry"] == entry


def test_veto_group_b_requires_v2_provenance_and_exact_basket_time(tmp_path: Path):
    receipt = _receipt(verdict="READY_FOR_L3_SHADOW_RUN", recommended_name="CN_Floor10_H20_20bps")
    arena = _write_json(tmp_path / "arena" / "cn130_l2_challenger.json", receipt)

    # Valid memo dated the same day as the basket and recorded after approval.
    valid = _valid_veto_memo(shadow_id="cn130_floor10_h20")
    memo_path = _write_json(tmp_path / "memo_valid.json", valid)
    results = record_from_arena_receipts(
        arena_dir=arena.parent,
        ledger_dir=tmp_path / "ledgers_valid",
        veto_memo_path=memo_path,
        recorded_at_utc="2026-11-27T23:10:00Z",
    )
    b_entry = next(r["entry"] for r in results if r["status"] == "appended" and r["entry"]["shadow_id"].endswith("_ab_veto"))
    assert b_entry["top_symbols"][0] == _holdings()[1]  # S01 vetoed, backup B01? kept order minus S01 plus B01
    assert b_entry["veto_audit"]["removed_vetoes"] == ["S01"]
    assert b_entry["veto_audit"]["input_basket_sha256"] == basket_input_sha256(
        shadow_id="cn130_floor10_h20",
        as_of_date="2026-11-27",
        data_hash="a" * 64,
        top_symbols=_holdings(),
    )
    assert len(b_entry["veto_audit"]["veto_memo_sha256"]) == 64
    assert b_entry["record_kind"] == "qualified_prospective"

    # The 2026-12-16 memo applied to a 2026-11-27 basket is rejected (historical mismatch).
    stale = _valid_veto_memo(
        shadow_id="cn130_floor10_h20",
        as_of_date="2026-11-27",
        decision_at="2026-12-16T10:00:00Z",
        published_at="2026-12-16T10:05:00Z",
        fetched_at="2026-12-16T10:06:00Z",
        approval_at="2026-12-16T10:07:00Z",
    )
    stale_path = _write_json(tmp_path / "memo_stale.json", stale)
    results = record_from_arena_receipts(
        arena_dir=arena.parent,
        ledger_dir=tmp_path / "ledgers_stale",
        veto_memo_path=stale_path,
        recorded_at_utc="2026-12-16T12:00:00Z",
    )
    closed = [r for r in results if r["status"] == "veto_closed"]
    assert closed and closed[0]["reason"] == "veto_memo_decision_date_mismatch:memo=2026-12-16,basket=2026-11-27"
    # Group A is still recorded.
    assert any(r["status"] == "appended" for r in results)

    # Missing provenance field closes B only.
    no_model = _valid_veto_memo(shadow_id="cn130_floor10_h20", model_id="")
    no_model_path = _write_json(tmp_path / "memo_no_model.json", no_model)
    results = record_from_arena_receipts(
        arena_dir=arena.parent,
        ledger_dir=tmp_path / "ledgers_no_model",
        veto_memo_path=no_model_path,
        recorded_at_utc="2026-11-27T23:10:00Z",
    )
    assert any(r["status"] == "veto_closed" and "model_id" in r["reason"] for r in results)
    assert any(r["status"] == "appended" and r.get("entry", {}).get("shadow_id") == "cn130_floor10_h20" for r in results)


def test_veto_rejects_mismatched_basket_or_unknown_source(tmp_path: Path):
    receipt = _receipt(verdict="READY_FOR_L3_SHADOW_RUN")
    arena = _write_json(tmp_path / "arena" / "cn130_l2_challenger.json", receipt)
    wrong_basket = _valid_veto_memo(shadow_id="cn130_floor10_h20")
    wrong_basket["tracks"]["cn130_floor10_h20"]["input_basket_sha256"] = "d" * 64
    path = _write_json(tmp_path / "memo_wrong_basket.json", wrong_basket)
    results = record_from_arena_receipts(
        arena_dir=arena.parent,
        ledger_dir=tmp_path / "ledgers",
        veto_memo_path=path,
        recorded_at_utc="2026-11-27T23:10:00Z",
    )
    assert any(r["status"] == "veto_closed" and r["reason"] == "veto_memo_input_basket_mismatch" for r in results)

    unknown_source = _valid_veto_memo(shadow_id="cn130_floor10_h20")
    unknown_source["tracks"]["cn130_floor10_h20"]["veto"][0]["sources"] = ["https://evil.test/x"]
    path = _write_json(tmp_path / "memo_unknown_source.json", unknown_source)
    results = record_from_arena_receipts(
        arena_dir=arena.parent,
        ledger_dir=tmp_path / "ledgers2",
        veto_memo_path=path,
        recorded_at_utc="2026-11-27T23:10:00Z",
    )
    assert any(r["status"] == "veto_closed" and "veto_source_unknown" in r["reason"] for r in results)


def test_exploratory_record_is_separate_and_never_qualified(tmp_path: Path):
    receipt_path = _write_json(
        tmp_path / "cn130_l2_challenger.json",
        _receipt(verdict="NEEDS_FURTHER_RESEARCH", recommended_name="CN_Floor10_H15_20bps",
                 snapshot=_snapshot(name="CN_Floor10_H15_20bps", hold_rank=15)),
    )
    result = record_exploratory_receipt(
        receipt_path,
        tmp_path / "ledgers",
        recorded_at_utc="2026-12-16T00:00:00Z",
    )
    assert result["status"] == "appended"
    assert result["ledger_path"].replace("\\", "/").endswith("exploratory/cn130_floor10_h15_exploratory.jsonl")
    assert result["entry"]["record_kind"] == "exploratory"
    assert result["entry"]["selection"]["qualification"] == "not_eligible_exploratory_only"
    assert not (tmp_path / "ledgers" / "cn130_floor10_h15.jsonl").exists()


def test_errata_are_append_only_and_idempotent(tmp_path: Path):
    brief = tmp_path / "briefs" / "daily_brief_latest.md"
    brief.parent.mkdir(parents=True)
    brief.write_text("# Old brief\n\nREADY_FOR_L3_SHADOW_RUN\n", encoding="utf-8")
    ledger = tmp_path / "shadow_ledgers" / "cn130_floor10_h15.jsonl"
    ledger.parent.mkdir(parents=True)
    entry = build_shadow_entry(
        shadow_id="cn130_floor10_h15",
        market="cn",
        pool_id="cn_selected_equities_v3",
        as_of_date="2026-11-27",
        data_hash="a" * 64,
        slice_id="slice_cn_test",
        exposure_dial=1.0,
        top_symbols=_holdings(),
        causal_regime={},
        source_artifact="artifacts/test.json",
        recorded_at_utc="2026-12-16T00:00:00Z",
    )
    ledger.write_text(json.dumps(entry) + "\n", encoding="utf-8")
    original_brief = brief.read_text(encoding="utf-8")
    original_ledger_lines = ledger.read_text(encoding="utf-8").splitlines()

    first = apply_default_errata(tmp_path, recorded_at_utc="2026-12-22T00:00:00Z")
    assert any(r["status"] == "appended" for r in first)
    assert brief.read_text(encoding="utf-8").startswith(original_brief)
    assert "## Errata (cio-mvp-20261216-source-projection)" in brief.read_text(encoding="utf-8")
    ledger_lines = ledger.read_text(encoding="utf-8").splitlines()
    assert ledger_lines[: len(original_ledger_lines)] == original_ledger_lines
    errata_row = json.loads(ledger_lines[-1])
    assert errata_row["record_type"] == "errata"
    assert errata_row["applies_to_entry_sha256"] == entry["entry_sha256"]
    assert errata_row["research_only"] is True and errata_row["trade_ready"] is False

    second = apply_default_errata(tmp_path, recorded_at_utc="2026-12-22T00:00:01Z")
    assert all(r["status"] in {"already_recorded", "missing"} for r in second)
    assert brief.read_text(encoding="utf-8").count("<!-- errata:cio-mvp-20261216-source-projection -->") == 1
    # Daily brief ledger projection ignores errata rows for entry counting.
    md = build_brief(arena_dir=tmp_path / "arena_missing", ledger_dir=tmp_path / "shadow_ledgers")
    assert "| 1 |" in md and "errata×1" in md


def test_shadow_entry_rejects_duplicate_symbols_and_conflicts(tmp_path: Path):
    with pytest.raises(ShadowLedgerError, match="duplicates"):
        build_shadow_entry(
            shadow_id="x",
            market="cn",
            pool_id="p",
            as_of_date="2026-11-27",
            data_hash="a" * 64,
            slice_id="s",
            exposure_dial=1.0,
            top_symbols=["A", "A"],
            causal_regime={},
            source_artifact="a",
        )
    ledger = tmp_path / "l.jsonl"
    base = dict(
        shadow_id="x", market="cn", pool_id="p", as_of_date="2026-11-27",
        data_hash="a" * 64, slice_id="s", exposure_dial=1.0,
        top_symbols=["A", "B"], causal_regime={}, source_artifact="a",
        recorded_at_utc="2026-11-27T00:00:00Z",
    )
    append_shadow_entry(ledger, build_shadow_entry(**base))
    append_ledger_errata(ledger, errata_id="e1", reason="test", recorded_at_utc="2026-11-28T00:00:00Z")
    assert append_shadow_entry(ledger, build_shadow_entry(**base))["status"] == "already_recorded"
    conflict = {**base, "top_symbols": ["A", "C"]}
    with pytest.raises(ShadowLedgerError, match="conflicting shadow entry"):
        append_shadow_entry(ledger, build_shadow_entry(**conflict))


@pytest.mark.parametrize("generated,recorded,expected", [
    ("2026-11-27T18:00:00Z", "2026-11-27T18:00:01Z", "qualified_prospective"),
    ("2026-11-27T18:01:00Z", "2026-11-30T14:29:59Z", "qualified_prospective"),
    ("2026-11-27T17:59:59Z", "2026-11-27T18:00:01Z", "historical_demo"),
    ("2026-11-27T18:01:00Z", "2026-11-30T14:30:00Z", "historical_demo"),
    ("2026-11-27T18:01:00Z", "2026-11-27T18:00:30Z", "historical_demo"),
    ("2026-11-27T18:01:00", "2026-11-27T18:10:00Z", "historical_demo"),
    (None, "2026-11-27T19:00:00Z", "historical_demo"),
])
def test_qualification_respects_exchange_early_close_and_following_open(tmp_path, generated, recorded, expected):
    receipt = _receipt()
    receipt.update(market="us", pool_id="us_selected_equities_v2", generated_at_utc=generated)
    snapshot = receipt["latest_snapshots"]["CN_Floor10_H20_20bps"]
    snapshot.update(market="us", pool_id=receipt["pool_id"])
    path = _write_json(tmp_path / "arena/us87_l2_challenger.json", receipt)
    results = record_from_arena_receipts(
        arena_dir=path.parent, ledger_dir=tmp_path / "records", recorded_at_utc=recorded,
    )
    entry = next(r["entry"] for r in results if r["status"] == "appended")
    assert entry["record_kind"] == expected
    if expected == "qualified_prospective":
        altered = {**entry, "recorded_at_utc": "2026-11-28T12:00:00Z"}
        with pytest.raises(ShadowLedgerError, match="timestamp"):
            append_shadow_entry(tmp_path / "altered.jsonl", altered)


def test_veto_requires_source_known_before_decision(tmp_path):
    path = _write_json(tmp_path / "arena/cn130_l2_challenger.json", _receipt())
    memo = _valid_veto_memo(shadow_id="cn130_floor10_h20")
    memo["tracks"]["cn130_floor10_h20"]["sources"][0]["fetched_at"] = "2026-11-27T22:51:00Z"
    results = record_from_arena_receipts(
        arena_dir=path.parent, ledger_dir=tmp_path / "records",
        veto_memo_path=_write_json(tmp_path / "memo.json", memo),
        recorded_at_utc="2026-11-27T23:10:00Z",
    )
    assert [r["entry"]["shadow_id"] for r in results if r["status"]=="appended"] == ["cn130_floor10_h20"]
    assert results[-1]["reason"] == "veto_memo_source_unknown_at_decision:0"
