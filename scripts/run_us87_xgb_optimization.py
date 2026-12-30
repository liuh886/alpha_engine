"""Run bounded US87 XGBoost development and one frozen 2026H1 challenge.

Candidate selection uses only complete 2024H1--2025H2 windows. The selected
candidate and the immutable baseline are then evaluated once on 2026H1.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scripts.xgb_optimization_common import challenge_cli, run_challenge
from scripts.run_us_feature_quality_validation import run as run_us_validation

DEV_SPEC = Path("configs/research_paradigms/us_10d_xgb_optimization_dev_v1.yaml")
BASELINE_SPEC = Path("configs/research_paradigms/us_10d_selected_pool_ranker_retest_v1.yaml")
BASELINE_NAME = (
    "xgb:daily_ranker:momentum_volatility_volume:"
    "gain5_round100_leaves31_leaf10_lr0.05"
)
DEFAULT_OUTPUT = Path("artifacts/evidence/us87_xgb_optimization_v1")


def _score(row: dict[str, Any]) -> None:
    drawdown_penalty = max(0.0, -float(row["worst_drawdown"]) - 0.20)
    row["selection_score"] = (
        float(row["compounded_relative_excess_return"])
        - 2.0 * drawdown_penalty
        + 0.15 * float(row["mean_icir"])
        + 0.10 * float(row["mean_rank_ic"])
        + 0.05 * float(row["positive_excess_ratio"])
    )
    row["eligible"] = bool(
        int(row["n_windows"]) >= 4
        and float(row["positive_excess_ratio"]) >= 0.75
        and float(row["mean_spread"]) > 0.0
        and float(row["mean_rank_ic"]) > 0.0
    )


def _decision(selected: dict[str, Any], baseline: dict[str, Any]) -> str:
    selected_excess = float(selected["excess_return"])
    baseline_excess = float(baseline["excess_return"])
    selected_dd = float(selected["max_drawdown"])
    baseline_dd = float(baseline["max_drawdown"])
    signal_ok = float(selected["icir"]) > 0.0 and float(selected["rank_ic"]) > 0.0
    return_improved = selected_excess >= baseline_excess + 0.02
    risk_improved = selected_dd >= baseline_dd + 0.05 and selected_excess >= baseline_excess - 0.02
    if signal_ok and (return_improved or risk_improved):
        return "improvement_supported"
    return "baseline_only"


def run(
    root: Path,
    *,
    provider_uri: Path,
    output_dir: Path = DEFAULT_OUTPUT,
) -> dict[str, Any]:
    return run_challenge(
        root,
        provider_uri=provider_uri,
        output_dir=output_dir,
        dev_spec=DEV_SPEC,
        baseline_spec=BASELINE_SPEC,
        baseline_name=BASELINE_NAME,
        validate=run_us_validation,
        score=_score,
        decide=_decision,
        decision_rules={
            "minimum_excess_improvement": 0.02,
            "minimum_drawdown_improvement": 0.05,
            "maximum_excess_sacrifice_for_risk_improvement": 0.02,
            "positive_challenge_icir_and_rank_ic_required": True,
        },
    )


def main() -> None:
    challenge_cli(run, DEFAULT_OUTPUT, __doc__)


if __name__ == "__main__":
    main()
