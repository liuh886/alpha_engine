"""CLI and paired-run checks with stubbed execution, no market data or fitting."""

import json
import sys
from pathlib import Path

import pytest
import yaml

from scripts import (
    run_cn_feature_quality_validation as cn,
    run_cn130_xgb_optimization as cn_grid,
    run_us_feature_quality_validation as us,
    run_us87_xgb_optimization as us_grid,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("runner,market", [(cn, "cn"), (us, "us")])
def test_market_cli(monkeypatch, capsys, runner, market):
    calls = []

    def execute(root, **kwargs):
        calls.append((root, kwargs))
        return {"status": "fixture"}

    monkeypatch.setattr(runner, "run_feature_quality_validation", execute)
    monkeypatch.setattr(sys, "argv", ["validate", "--root", "repo", "--provider-uri", "provider",
                                      "--spec", "custom.yaml", "--output-dir", "out"])
    runner.main()
    assert json.loads(capsys.readouterr().out) == {"status": "fixture"}
    assert calls == [(Path("repo"), dict(
        market=market, script_name=f"run_{market}_feature_quality_validation",
        spec_path=Path("custom.yaml"), provider_uri=Path("provider"), output_dir=Path("out"),
    ))]
    for flag in ("--first-test-year", "--last-test-year", "--alignment-mode", "--train-start", "--test-end"):
        monkeypatch.setattr(sys, "argv", ["validate", flag, "2025"])
        with pytest.raises(SystemExit) as exc:
            runner.main()
        assert exc.value.code == 2
    assert len(calls) == 1


def simulate(runner, market, output, eligible):
    calls = []

    def validate(root, *, spec_path, output_dir, provider_uri):
        spec = yaml.safe_load((root / spec_path).read_text(encoding="utf-8"))
        assert spec["market"] == market and provider_uri == Path("mock")
        key = spec["experiment_id"]
        calls.append(key)
        run_dir = output_dir / key
        run_dir.mkdir(parents=True)
        if len(calls) == 1:
            assert spec["walk_forward"]["test_end"] == "2025-12-31"
            definition = dict(name="fixture", model_family="xgb", feature_group={"name": "group"},
                              calibration={"name": "fixture", "seed": 42})
            row = dict(candidate="fixture/xgb_rank_ndcg/original", worst_drawdown=-0.25,
                       n_windows=4, mean_icir=0.2, mean_rank_ic=0.03, mean_spread=0.02,
                       positive_excess_ratio=1 if eligible else 0, positive_spread_ratio=1,
                       compounded_relative_excess_return=0.1)
            for name, item in [("candidate_manifest", definition), ("walk_forward_stability", row)]:
                (run_dir / f"{name}.json").write_text(json.dumps({"candidates": [item]}))
        else:
            assert spec["walk_forward"]["test_end"] == "2026-06-30"
            assert spec["candidate_grid"]["factor_baselines"] == []
            assert len(spec["candidate_grid"]["ranker"]["calibrations"]) == 1
            record = dict(candidate_kind="xgb_rank_ndcg", orientation="original",
                          excess_return=0.2 if len(calls) == 2 else 0.1, max_drawdown=-0.1,
                          icir=0.2, rank_ic=0.04, score_direction={"top_minus_bottom_spread": 0.02})
            (run_dir / "windows").mkdir()
            (run_dir / "windows" / f"{key}_2026H1.json").write_text(
                json.dumps({"comparison_report": {"candidates": [record]}})
            )
        return {"status": "fixture"}

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runner, f"run_{market}_validation", validate)
        result = runner.run(ROOT, provider_uri=Path("mock"), output_dir=output)
    assert calls == [f"{market}_10d_xgb_optimization_dev_v1"] + ([
        f"{market}_10d_xgb_optimization_challenge_v1", f"{market}_10d_xgb_baseline_challenge_v1",
    ] if eligible else [])
    assert result == json.loads((output / "optimization_decision.json").read_text())
    assert result["research_only"] and not result["trade_ready"]
    return result


@pytest.mark.parametrize("runner,market", [(cn_grid, "cn"), (us_grid, "us")])
@pytest.mark.parametrize("eligible", [False, True])
def test_frozen_challenge(tmp_path, runner, market, eligible):
    result = simulate(runner, market, tmp_path, eligible)
    if eligible:
        assert result["status"] == "improvement_supported"
        assert result["selected_candidate"]["selection_score"] == pytest.approx(
            0.155 if market == "cn" else 0.083
        )
    else:
        assert result["status"] == "ranking_signal_unstable"
        assert not (tmp_path / "challenge").exists()
