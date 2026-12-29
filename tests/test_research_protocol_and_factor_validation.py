from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from src.factor_api.contracts import load_allowlist
from src.factor_api.freshness import MarketSchedule
from src.factor_api.publication import publish_snapshot
from src.factor_api.store import FactorSnapshotStore, FileSystemBackend
from src.factors.ohlcv_results import build_synthetic_factor_result
from src.research.colab_experiment_batch import ExchangeError, plan as plan_batch
from src.research.factor_validation import (
    benjamini_hochberg,
    cpcv_plan,
    deflated_sharpe_ratio,
    evaluate_factor_validation,
    pbo_cscv,
    probabilistic_sharpe_ratio,
)
from src.research.research_protocol import (
    PROTOCOL_SCHEMA,
    ResearchProtocolError,
    protocol_sha256,
    validate_research_protocol,
)
from src.research.study_workspace import (
    ResearchStudyError,
    initialize_study,
    load_study_spec,
    run_study,
)
from src.research.trial_registry import (
    list_trial_attempts,
    record_trial_attempt,
    summarize_trial_attempts,
)
from src.research.us_x1_3_execution_reconciliation import paired_execution_reconciliation

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_BATCH = ROOT / "docs/product/examples/p2_e2_colab_us87_xgb_validation_batch.example.json"


def _protocol(**overrides) -> dict:
    base = {
        "schema_version": PROTOCOL_SCHEMA,
        "hypothesis": "units matter for one pre-registered factor family",
        "direction": "positive",
        "label": {"definition": "next_10_session_return", "horizon_sessions": 10},
        "tradable_time": "next_open",
        "costs": {"base_cost_bps": 20.0, "stress_multipliers": [1.0, 2.0, 3.0]},
        "sample": {
            "market": "us",
            "pool_id": "us_selected_equities_v2",
            "start": "2024-01-01",
            "end": "2026-11-19",
            "as_of_cutoff": "2026-11-19",
            "classification": "retrospective",
            "data_seen_before": True,
        },
        "baselines": ["equal_weight_pool", "simple_momentum", "QQQ"],
        "trial_family": "unit_family_v1",
        "holding_period_sessions": 10,
        "primary_metric": "mean_rank_ic",
        "elimination_rule": "eliminate if mean rank IC <= 0 or coverage < 0.9",
        "maximum_trials": 12,
        "screened_variants": [{"variant": "v0", "reason": "screened_before_run"}],
        "preregistered_at_utc": "2026-12-22T00:00:00Z",
    }
    base.update(overrides)
    return base


def test_research_protocol_validation_requires_freeze_fields_and_classification():
    normalized = validate_research_protocol(_protocol())
    assert normalized["schema_version"] == PROTOCOL_SCHEMA
    assert normalized["costs"]["stress_multipliers"] == [1.0, 2.0, 3.0]
    assert protocol_sha256(normalized) == protocol_sha256(_protocol())
    assert len(protocol_sha256(normalized)) == 64
    for field in ("hypothesis", "direction", "label", "tradable_time", "costs", "sample",
                  "baselines", "trial_family", "holding_period_sessions", "primary_metric",
                  "elimination_rule", "maximum_trials"):
        broken = _protocol()
        broken.pop(field)
        with pytest.raises(ResearchProtocolError, match="missing fields"):
            validate_research_protocol(broken)
    with pytest.raises(ResearchProtocolError, match="data_seen_before=true"):
        validate_research_protocol(
            _protocol(sample={"market": "us", "pool_id": "p", "start": "2024-01-01",
                              "end": "2025-01-01", "as_of_cutoff": "2025-01-01",
                              "classification": "untouched_holdout", "data_seen_before": True})
        )
    untouched = validate_research_protocol(
        _protocol(sample={"market": "us", "pool_id": "p", "start": "2024-01-01",
                          "end": "2025-12-31", "as_of_cutoff": "2025-12-31",
                          "classification": "untouched_holdout", "data_seen_before": False,
                          "holdout": {"start": "2025-07-01", "end": "2025-12-31"}})
    )
    assert untouched["sample"]["holdout"]["start"] == "2025-07-01"
    with pytest.raises(ResearchProtocolError, match="baselines"):
        validate_research_protocol(_protocol(baselines=[]))
    with pytest.raises(ResearchProtocolError, match="direction"):
        validate_research_protocol(_protocol(direction="sideways"))


def test_study_spec_accepts_optional_frozen_protocol_and_trial_registry_records_reuse(tmp_path: Path):
    spec_path = tmp_path / "study.json"
    initialize_study(spec_path, research_protocol=_protocol())
    cfg = load_study_spec(spec_path)
    assert cfg.research_protocol["trial_family"] == "unit_family_v1"
    assert "research_protocol" in cfg.to_dict()

    payload = {
        "status": "ready",
        "study_id": cfg.study_id,
        "study_hash": "a" * 64,
        "research_only": True,
        "trade_ready": False,
        "blocked_reasons": [],
        "overall_oos_net_return": 0.01,
        "overall_benchmark_cumulative_return": 0.005,
    }
    receipt_path = tmp_path / "out.json"
    fake_result = SimpleNamespace(to_dict=lambda: payload)
    root = tmp_path / "root"
    root.mkdir()
    with patch("src.research.walkforward.pipeline.run_walkforward_study", return_value=fake_result) as mock:
        first = run_study(spec_path, root, output=receipt_path)
        second = run_study(spec_path, root, output=receipt_path)
    assert mock.call_count == 2
    assert first["status"] == second["status"] == "ready"
    attempts = list_trial_attempts(root, "unit_family_v1")
    assert len(attempts) == 2
    assert [row["receipt_reused"] for row in attempts] == [False, True]
    assert all(row["retrospective"] is True for row in attempts)
    assert all(row["protocol_sha256"] == protocol_sha256(cfg.research_protocol) for row in attempts)
    summary = summarize_trial_attempts(attempts)
    assert summary["attempt_count"] == 2 and summary["reused_receipt_attempts"] == 1

    broken = json.loads(spec_path.read_text(encoding="utf-8"))
    broken["research_protocol"]["primary_metric"] = ""
    bad_path = tmp_path / "bad_study.json"
    bad_path.write_text(json.dumps(broken), encoding="utf-8")
    with pytest.raises(ResearchProtocolError):
        load_study_spec(bad_path)


def test_trial_registry_records_success_blocked_screened_and_reused(tmp_path: Path):
    for status, reused in (("ready", False), ("blocked", False), ("screened_out", False), ("reused", True)):
        record_trial_attempt(
            tmp_path,
            {
                "trial_family": "fam",
                "study_id": "s1",
                "status": status,
                "spec_sha256": "b" * 64,
                "receipt_reused": reused,
                "blocked_reasons": ["x"] if status == "blocked" else [],
            },
        )
    attempts = list_trial_attempts(tmp_path, "fam")
    assert [row["status"] for row in attempts] == ["ready", "blocked", "screened_out", "reused"]
    assert all(len(row["attempt_sha256"]) == 64 for row in attempts)
    assert summarize_trial_attempts(attempts)["status_counts"]["ready"] == 1
    assert summarize_trial_attempts(attempts)["reused_receipt_attempts"] == 1
    with pytest.raises(Exception):
        record_trial_attempt(tmp_path, {"trial_family": "../escape", "study_id": "s", "status": "ready", "spec_sha256": "b" * 64})


def test_colab_batch_requires_and_freezes_protocol_and_rejects_holdout_overlap():
    example = json.loads(EXAMPLE_BATCH.read_text(encoding="utf-8"))
    example["runner_git_sha"] = "1" * 40
    example["v5_bundle_manifest_sha256"] = "a" * 64
    example["history_archive_sha256"] = "b" * 64
    frozen = plan_batch(example)
    assert frozen["research_protocol"]["trial_family"] == "p2_e2_xgb_validation_v1"
    assert frozen["protocol_sha256"] == protocol_sha256(frozen["research_protocol"])
    assert frozen["trial_count"] <= example["max_trials"]

    missing = dict(example)
    missing.pop("research_protocol")
    with pytest.raises(ExchangeError, match="research_protocol is required"):
        plan_batch(missing)

    invalid = json.loads(json.dumps(example))
    invalid["research_protocol"]["direction"] = "sideways"
    with pytest.raises(ExchangeError, match="invalid research_protocol"):
        plan_batch(invalid)

    too_many = json.loads(json.dumps(example))
    too_many["research_protocol"]["maximum_trials"] = 1
    with pytest.raises(ExchangeError, match="maximum_trials"):
        plan_batch(too_many)

    overlap = json.loads(json.dumps(example))
    overlap["research_protocol"]["sample"] = {
        **overlap["research_protocol"]["sample"],
        "classification": "untouched_holdout",
        "data_seen_before": False,
        "holdout": {"start": "2026-01-02", "end": "2026-06-30"},
    }
    with pytest.raises(ExchangeError, match="holdout"):
        plan_batch(overlap)


def test_factor_validation_report_covers_required_diagnostics_and_uncertainty():
    rng = np.random.default_rng(42)
    dates = [f"2025-{month:02d}" for month in range(1, 10)]
    # Expand to 30 dates via simple labels.
    dates = [f"2025-{index:02d}" for index in range(1, 31)]
    symbols = [f"S{i:02d}" for i in range(10)]
    factor_values, forward_returns, momentum_values, caps = {}, {}, {}, {}
    sectors = {symbol: ("Tech" if index < 5 else "Fin") for index, symbol in enumerate(symbols)}
    for s_index, symbol in enumerate(symbols):
        caps[symbol] = 100.0 * (s_index + 1)
    for day in dates:
        latent = rng.normal(0, 1, len(symbols))
        returns = {symbol: float(0.01 * latent[index] + rng.normal(0, 0.005)) for index, symbol in enumerate(symbols)}
        factors = {symbol: float(latent[index] + rng.normal(0, 0.2)) for index, symbol in enumerate(symbols)}
        momentum = {symbol: float(rng.normal(0, 1)) for symbol in symbols}
        factor_values[day] = factors
        forward_returns[day] = returns
        momentum_values[day] = momentum
    report = evaluate_factor_validation(
        factor_id="synthetic.test.factor",
        factor_values=factor_values,
        forward_returns=forward_returns,
        momentum_values=momentum_values,
        sectors=sectors,
        market_caps=caps,
        cost_bps=20.0,
        stress_multipliers=(1.0, 2.0, 3.0),
        bootstrap_iterations=60,
        bootstrap_block_size=5,
        raw_trial_count=40,
        effective_independent_trials=12,
        trial_returns={
            "good": [0.01, 0.012, 0.009, 0.011] * 8,
            "mid": [0.004, 0.003, 0.005, 0.002] * 8,
            "bad": [-0.002, 0.001, -0.003, 0.0] * 8,
        },
        family_p_values=[0.001, 0.04],
        minimum_ic_periods=24,
    )
    assert report["status"] == "descriptive_complete"
    assert report["auto_promotion_allowed"] is False
    assert report["promotion_status"] == "requires_preregistered_independent_evidence"
    assert report["rank_ic"]["summary"]["mean"] > 0.5
    assert report["rank_ic"]["summary"]["icir"] is not None
    assert [phase["phase"] for phase in report["rank_ic"]["phases"]["phases"]] == [1, 2, 3]
    assert "2025" in report["rank_ic"]["by_year"]
    assert report["quantile_spread"]["spread_summary"]["mean"] > 0
    assert report["quantile_spread"]["monotonicity_spearman"] > 0.8
    assert report["turnover"]["mean_turnover_per_period"] is not None
    assert report["coverage"]["mean_finite_ratio"] == 1.0
    assert report["exposures"]["status"] == "ok"
    assert "sector_exposure" in report["exposures"]
    assert "mean_rank_corr_with_log_market_cap" in report["exposures"]["size_exposure"]
    assert "mean_rank_corr_with_momentum" in report["exposures"]["momentum_exposure"]
    assert report["portfolio"]["net_increment_vs_ew_pool"]["mean_per_period"] > 0
    assert "mean_per_period" in report["portfolio"]["net_increment_vs_simple_momentum"]
    stress = report["portfolio"]["cost_stress"]
    assert [row["multiplier"] for row in stress] == [1.0, 2.0, 3.0]
    assert stress[0]["mean_net_increment_vs_ew_pool"] > stress[2]["mean_net_increment_vs_ew_pool"]
    assert report["uncertainty"]["block_bootstrap"]["mean_rank_ic"]["ci_low"] > 0
    stats = report["statistics"]
    assert stats["dsr"]["raw_trial_count"] == 40
    assert stats["dsr"]["effective_independent_trials"] == 12
    assert 0.0 <= stats["dsr"]["dsr"] <= 1.0
    assert stats["pbo"]["status"] == "ok" and 0.0 <= stats["pbo"]["pbo"] <= 1.0
    assert stats["cpcv"]["status"] == "ok" and stats["cpcv"]["n_combinations"] == 15
    assert stats["cpcv"]["n_backtest_paths"] == 5
    assert stats["fdr"]["method"] == "benjamini_hochberg"
    json.dumps(report, allow_nan=False)  # strict serialization: no NaN/Infinity

    insufficient = evaluate_factor_validation(
        factor_id="synthetic.small", factor_values=factor_values, forward_returns=forward_returns,
        momentum_values=momentum_values, bootstrap_iterations=20, minimum_ic_periods=100,
    )
    assert insufficient["status"] == "insufficient_sample"
    assert insufficient["sample"]["uncertainty_recorded"] is True
    assert insufficient["auto_promotion_allowed"] is False
    assert insufficient["promotion_status"] == "insufficient_sample_not_promotable"
    with pytest.raises(ValueError, match="data_seen_before"):
        evaluate_factor_validation(
            factor_id="x", factor_values=factor_values, forward_returns=forward_returns,
            sample_classification="untouched_holdout", data_seen_before=True,
        )


def test_statistical_helpers_fdr_dsr_pbo_and_cpcv():
    bh = benjamini_hochberg([0.01, 0.04, 0.03, 0.002])
    assert [round(v, 6) for v in bh["q_values"]] == [0.02, 0.04, 0.04, 0.008]
    with pytest.raises(ValueError):
        benjamini_hochberg([0.1, 1.2])
    positive = [0.01, -0.004, 0.012, 0.006, -0.002, 0.009, 0.011, 0.003] * 4
    psr = probabilistic_sharpe_ratio(positive)
    assert psr["status"] == "ok" and 0.5 < psr["psr"] < 1.0
    dsr_1 = deflated_sharpe_ratio(positive, raw_trial_count=1)
    dsr_many = deflated_sharpe_ratio(positive, raw_trial_count=500, effective_independent_trials=20)
    assert dsr_1["dsr"] > dsr_many["dsr"]
    assert dsr_many["trial_count_rule"].startswith("effective_independent_trials supplied")
    assert probabilistic_sharpe_ratio([0.01])["status"] == "insufficient_sample"
    pbo_good = pbo_cscv(
        {
            "good": [0.01, 0.012, 0.009, 0.011] * 8,
            "mid": [0.004, 0.003, 0.005, 0.002] * 8,
            "bad": [-0.002, 0.001, -0.003, 0.0] * 8,
        }
    )
    assert pbo_good["status"] == "ok" and pbo_good["pbo"] == 0.0
    assert pbo_cscv({"only": [0.1] * 20})["status"] == "not_applicable"
    assert cpcv_plan(12)["status"] == "not_applicable"
    cpcv = cpcv_plan(60, n_groups=6, n_test_groups=2)
    assert cpcv["status"] == "ok" and cpcv["n_combinations"] == 15 and cpcv["n_backtest_paths"] == 5


def test_paired_execution_reconciliation_uses_same_weights_cost_and_skips_missing_prices():
    periods = [
        {
            "signal_date": "2026-01-05", "holding_end_date": "2026-01-20",
            "next_open_entry_date": "2026-01-06", "next_open_exit_date": "2026-01-21",
            "target_weights": {"AAA": 0.5, "BBB": 0.5}, "turnover": 1.0,
            "close_entry_prices": {"AAA": 100.0, "BBB": 200.0},
            "close_exit_prices": {"AAA": 110.0, "BBB": 190.0},
            "open_entry_prices": {"AAA": 101.0, "BBB": 201.0},
            "open_exit_prices": {"AAA": 111.0, "BBB": 191.0},
        },
        {
            "signal_date": "2026-02-02", "holding_end_date": "2026-02-17",
            "next_open_entry_date": "2026-02-03", "next_open_exit_date": "2026-02-18",
            "target_weights": {"AAA": 1.0}, "turnover": 0.5,
            "close_entry_prices": {"AAA": 100.0}, "close_exit_prices": {"AAA": 0.0},  # invalid -> skip
            "open_entry_prices": {"AAA": 100.0}, "open_exit_prices": {"AAA": 105.0},
        },
        {
            "signal_date": "2026-03-02", "holding_end_date": "2026-03-17",
            "next_open_entry_date": "2026-03-03", "next_open_exit_date": "2026-03-18",
            "target_weights": {"AAA": 0.5, "BBB": 0.5}, "turnover": 0.0,
            "close_entry_prices": {"AAA": 100.0, "BBB": 100.0},
            "close_exit_prices": {"AAA": 102.0, "BBB": 98.0},
            "open_entry_prices": {"AAA": 100.0, "BBB": 100.0},
            "open_exit_prices": {"AAA": 101.0, "BBB": 99.0},
        },
    ]
    report = paired_execution_reconciliation(periods=periods, cost_bps=20.0, holding_sessions=10)
    assert report["status"] == "paired_reconciliation_partial"
    assert report["scheduled_periods"] == 3
    assert report["usable_periods"] == 2
    assert report["skipped_periods"] == [{"signal_date": "2026-02-02", "reason": "missing_or_invalid_price"}]
    first = report["periods"][0]
    # close arm: mean(0.10, -0.05)=0.025 - 1.0*0.002 = 0.023
    assert first["close_arm_net_return"] == pytest.approx(0.023, abs=1e-10)
    # open arm: ((111/101-1)+(191/201-1))/2 = (0.0990099-0.0497512)/2 = 0.02462935... - 0.002
    expected_open = ((111 / 101 - 1) + (191 / 201 - 1)) / 2 - 0.002
    assert first["next_open_arm_net_return"] == pytest.approx(expected_open, abs=1e-9)
    assert first["paired_difference_next_open_minus_close"] == pytest.approx(expected_open - 0.023, abs=1e-9)
    assert report["research_only"] is True and report["trade_ready"] is False
    assert report["auto_promotion_allowed"] is False
    assert "2026" in report["by_year"]
    assert any("survivorship" in caveat.lower() for caveat in report["caveats"])
    assert any("cannot retroactively certify historical PIT" in caveat for caveat in report["caveats"])
    empty = paired_execution_reconciliation(periods=[], cost_bps=20.0)
    assert empty["status"] == "blocked_no_usable_periods"


def test_committed_research_protocols_pass_schema_and_safety_boundaries():
    protocol_dir = ROOT / "configs/research_protocols"
    protocol_files = sorted(protocol_dir.glob("*.json"))
    assert protocol_files, "expected at least one committed research protocol JSON"
    for path in protocol_files:
        raw = json.loads(path.read_text(encoding="utf-8"))
        assert raw.get("research_only") is True, path.name
        assert raw.get("trade_ready") is False, path.name
        normalized = validate_research_protocol(raw)
        assert normalized["schema_version"] == PROTOCOL_SCHEMA
        assert len(protocol_sha256(normalized)) == 64


def test_identical_momentum_has_zero_relative_spread_at_every_cost():
    panel = {
        f"2024-01-{i+1:02d}": {str(j): float((j+i) % 8) for j in range(8)}
        for i in range(12)
    }
    report = evaluate_factor_validation(
        factor_id="identical", factor_values=panel, momentum_values=panel,
        forward_returns={day: {s: x / 100 for s, x in row.items()} for day, row in panel.items()},
    )
    stress = report["portfolio"]["cost_stress"]
    assert stress[0]["mean_net_per_period"] > stress[-1]["mean_net_per_period"]
    assert [row["mean_net_increment_vs_simple_momentum"] for row in stress] == [0, 0, 0]


def test_us87_nonoverlapping_windows_respect_exit_and_holdout():
    from scripts.us87_diagnostic_worker import windows

    assert list(windows(range(41))) == []
    assert list(windows(range(42))) == [(20, 21, 41)]
    observations = list(windows(range(725)))
    assert len(observations) == 35
    assert all(entry == t + 1 and end == t + 21 and end < 725 for t, entry, end in observations)
    assert all(a[2] == b[1] for a, b in zip(observations, observations[1:]))


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("complete", None),
        ("no_signal", "missing_signal"),
        ("missing_reference", "missing_signal_reference_price"),
        ("wrong_size", "invalid_target_basket"),
        ("no_turnover", "invalid_turnover"),
        ("unsettled", "next_open_after_cutoff"),
        ("wrong_end", "invalid_holding_window"),
        ("missing_target", "incomplete_target_evidence"),
    ],
)
def test_frozen_reconciliation_preserves_denominator(tmp_path, monkeypatch, case, reason):
    import json

    from scripts import run_us_x1_3_execution_reconciliation as runner

    days = runner.exchange_sessions("us", "2024-01-02", "2024-02-01")
    names = [f"S{i}" for i in range(15)]
    targets = [{"instrument": n, "reference_price": 10} for n in names]
    weights = dict.fromkeys(names, 1 / 15)
    row = {"date": days[0], "holding_end_date": days[10], "turnover": 0.5}
    if case == "wrong_size":
        weights.pop(names[-1])
    if case == "missing_reference":
        targets[0]["reference_price"] = None
    if case == "no_turnover":
        row.pop("turnover")
    if case == "wrong_end":
        row["holding_end_date"] = days[9]
    if case == "missing_target":
        targets.pop()
    signal = {"signal_date": days[0], "target_weights": weights, "ranked_targets": targets}
    monkeypatch.setattr(runner, "_usx13_bundle", lambda _, **kwargs: (
        {"evidence_cutoff": days[11]}, {"signals": [] if case == "no_signal" else [signal]},
        {"report": [row]},
    ))
    for n in names:
        (tmp_path / f"{n}.json").write_text(json.dumps({
            "bars": [{"time": d, "close": 10, "open": 10} for d in days],
        }))
    periods, _ = runner.build_periods(
        formal_root=tmp_path, evidence_root=tmp_path, cutoff=days[10 if case == "unsettled" else 11],
    )
    result = paired_execution_reconciliation(periods=periods)
    assert result["scheduled_periods"] == 1
    if reason:
        assert result["status"] == "blocked_no_usable_periods"
        assert result["skipped_periods"] == [{"signal_date": days[0], "reason": reason}]
    else:
        assert result["status"] == "paired_reconciliation_complete"
        assert periods[0]["next_open_exit_date"] == days[11]
        assert result["usable_periods"] == 1
    with pytest.raises(ValueError, match="beyond formal"):
        runner.build_periods(formal_root=tmp_path, evidence_root=tmp_path, cutoff=days[12])


def test_reconciliation_rejects_newer_catalog_before_loading_portfolio(tmp_path):
    import json

    from scripts.run_us_x1_3_execution_reconciliation import build_periods

    (tmp_path / "catalog.json").write_text(json.dumps({"records": [{
        "model_version_id": "us_x1_3", "manifest_path": "newer/manifest.json",
    }]}))
    with pytest.raises(ValueError, match="requires archive"):
        build_periods(formal_root=tmp_path, evidence_root=tmp_path, expected_bundle="frozen")
