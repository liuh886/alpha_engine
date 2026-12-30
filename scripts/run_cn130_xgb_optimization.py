"""Run bounded CN130 XGBoost development and one frozen 2026H1 challenge.

Candidate selection uses only complete 2024H1--2025H2 windows and prioritizes
ranking-signal consistency before portfolio return. The selected candidate and
the immutable baseline are then evaluated once on 2026H1.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scripts.xgb_optimization_common import challenge_cli, run_challenge
from scripts.run_cn_feature_quality_validation import run as run_cn_validation

DEV_SPEC = Path("configs/research_paradigms/cn_10d_xgb_optimization_dev_v1.yaml")
BASELINE_SPEC = Path("configs/research_paradigms/cn_10d_selected_pool_ranker_retest_v1.yaml")
BASELINE_NAME = (
    "xgb:daily_ranker:cn_balanced_ohlcv:"
    "gain5_round100_leaves31_leaf10_lr0.05"
)
DEFAULT_OUTPUT = Path("artifacts/evidence/cn130_xgb_optimization_v1")


def _score(row: dict[str, Any]) -> None:
    drawdown_penalty = max(0.0, -float(row["worst_drawdown"]) - 0.15)
    row["selection_score"] = (
        0.45 * float(row["mean_icir"])
        + 2.00 * float(row["mean_rank_ic"])
        + 1.00 * float(row["mean_spread"])
        + 0.35 * float(row["compounded_relative_excess_return"])
        + 0.10 * float(row["positive_spread_ratio"])
        - 1.50 * drawdown_penalty
    )
    row["eligible"] = bool(
        int(row["n_windows"]) >= 4
        and float(row["mean_icir"]) > 0.0
        and float(row["mean_rank_ic"]) > 0.0
        and float(row["mean_spread"]) > 0.0
        and float(row["positive_spread_ratio"]) >= 0.75
        and float(row["positive_excess_ratio"]) >= 0.50
    )


def _decision(selected: dict[str, Any], baseline: dict[str, Any]) -> str:
    selected_excess = float(selected["excess_return"])
    baseline_excess = float(baseline["excess_return"])
    selected_dd = float(selected["max_drawdown"])
    baseline_dd = float(baseline["max_drawdown"])
    selected_rank_ic = float(selected["rank_ic"])
    baseline_rank_ic = float(baseline["rank_ic"])
    signal_ok = (
        float(selected["icir"]) > 0.0
        and selected_rank_ic > 0.0
        and float(selected["score_direction"]["top_minus_bottom_spread"]) > 0.0
    )
    rank_improved = selected_rank_ic >= baseline_rank_ic + 0.01
    return_improved = selected_excess >= baseline_excess + 0.02
    risk_not_worse = selected_dd >= baseline_dd - 0.02
    if signal_ok and risk_not_worse and (rank_improved or return_improved):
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
        validate=run_cn_validation,
        score=_score,
        decide=_decision,
        decision_rules={
            "minimum_rank_ic_improvement": 0.01,
            "minimum_excess_improvement": 0.02,
            "maximum_drawdown_deterioration": 0.02,
            "positive_challenge_icir_rank_ic_and_spread_required": True,
        },
    )


def main() -> None:
    challenge_cli(run, DEFAULT_OUTPUT, __doc__)


if __name__ == "__main__":
    main()
