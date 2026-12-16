"""Unit tests for L3 Shadow Ledger and Personal AI CIO Daily Decision Brief."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.generate_daily_decision_brief import build_brief
from scripts.record_l3_shadow_ledger import (
    ShadowLedgerError,
    append_shadow_entry,
    apply_ai_risk_veto,
    build_shadow_entry,
)


def test_shadow_ledger_append_idempotent_and_conflict_rejection(tmp_path: Path):
    ledger = tmp_path / "us87_a2_h20_ma100.jsonl"
    entry = build_shadow_entry(
        shadow_id="us87_a2_h20_ma100",
        market="us",
        pool_id="us_selected_equities_v2",
        as_of_date="2026-11-19",
        data_hash="a" * 64,
        slice_id="slice_us_test",
        exposure_dial=0.30,
        top_symbols=["MSFT", "COST", "WMT"],
        causal_regime={"ew_above_ma100": False},
        source_artifact="artifacts/test.json",
    )
    assert entry["research_only"] is True
    assert entry["trade_ready"] is False
    assert abs(sum(entry["target_weights"].values()) - 1.0) < 1e-5
    assert entry["target_weights"]["CASH"] == pytest.approx(0.70, abs=1e-5)

    first = append_shadow_entry(ledger, entry)
    assert first["status"] == "appended"

    # Re-recording identical entry is idempotent
    second = append_shadow_entry(ledger, entry)
    assert second["status"] == "already_recorded"
    assert len(ledger.read_text(encoding="utf-8").splitlines()) == 1

    # Conflicting entry on same as_of_date is refused fail-closed
    conflict = build_shadow_entry(
        shadow_id="us87_a2_h20_ma100",
        market="us",
        pool_id="us_selected_equities_v2",
        as_of_date="2026-11-19",
        data_hash="a" * 64,
        slice_id="slice_us_test",
        exposure_dial=1.0,
        top_symbols=["MSFT", "COST", "WMT"],
        causal_regime={"ew_above_ma100": True},
        source_artifact="artifacts/test.json",
    )
    with pytest.raises(ShadowLedgerError, match="conflicting shadow entry"):
        append_shadow_entry(ledger, conflict)


def test_shadow_ledger_rejects_trade_ready_violation(tmp_path: Path):
    ledger = tmp_path / "bad.jsonl"
    bad = {"as_of_date": "2026-11-19", "research_only": True, "trade_ready": True, "entry_sha256": "0" * 64}
    with pytest.raises(ShadowLedgerError, match="boundary"):
        append_shadow_entry(ledger, bad)


def test_apply_ai_risk_veto_mechanical_substitution():
    raw = ["PDD", "APP", "MSFT", "WMT", "COST"]
    backups = ["ORCL", "NVDA", "META"]
    final, removed, promoted = apply_ai_risk_veto(raw, backups, {"PDD", "ORCL"})
    assert removed == ["PDD"]
    assert promoted == ["NVDA"]
    assert final == ["APP", "MSFT", "WMT", "COST", "NVDA"]


def test_shadow_ledger_allows_zero_exposure_cash_for_event_models():
    entry = build_shadow_entry(
        shadow_id="us87_vcp_asymmetric_v1",
        market="us",
        pool_id="us_selected_equities_v2",
        as_of_date="2026-11-19",
        data_hash="b" * 64,
        slice_id="slice_us_test",
        exposure_dial=0.0,
        top_symbols=[],
        causal_regime={"style": "asymmetric_event"},
        source_artifact="artifacts/test.json",
        event_positions={"active_positions": [], "fresh_triggers_today": []},
    )
    assert entry["target_weights"] == {"CASH": 1.0}
    assert entry["event_positions"]["active_positions"] == []


def test_daily_decision_brief_renders_research_only_markdown():
    md = build_brief()
    assert "# Personal AI CIO — Daily Decision Brief" in md
    assert "`research_only=true`, `trade_ready=false`" in md
    assert "Active Champion Fleet" in md
    assert "Champion-vs-Challenger Arena" in md
