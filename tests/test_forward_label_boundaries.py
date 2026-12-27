"""Synthetic label failures must never alter the ranked investment universe."""

import numpy as np
import pandas as pd
import pytest

from src.research.factor_validation import (
    complete_forward_returns,
    evaluate_factor_validation,
    matured_training_dates,
)
from scripts.run_cn130_l2_arena import _run_sim
from scripts.run_us87_l2_arena import _run_variant
from scripts.run_dual_track_alpha_screen import (
    _directional_l1,
    _evaluate_single_factor,
    _run_walk_forward_oos_models,
)


def test_purge_uses_trading_sessions_and_rejects_unknown_days():
    calendar = pd.to_datetime(
        ["2023-12-27", "2023-12-28", "2023-12-29", "2024-01-02", "2024-01-03", "2024-01-04"]
    )
    assert matured_training_dates(calendar, calendar[:3], calendar[4], 1).equals(calendar[:2])
    with pytest.raises(ValueError):
        matured_training_dates(calendar, pd.to_datetime(["2024-01-01"]), calendar[4], 1)


def test_fold_purges_unsettled_labels_even_with_too_little_training_history():
    days = pd.bdate_range("2023-10-02", periods=125)
    frame = pd.DataFrame(0.0, index=days, columns=["a", "b"])
    signals = days[::10]
    out = _run_walk_forward_oos_models(
        {"constant": frame}, frame, signals, 1, 10.0, (2024,), horizon=10
    )
    assert out["purged_signals"]["2024"] == [signals[6].strftime("%Y-%m-%d")]


@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf])
def test_complete_labels_reindex_all_members_and_do_not_replace_missing(bad):
    day = pd.Timestamp("2025-01-01")
    rows = pd.DataFrame({"A": [bad], "B": [0.2], "C": [0.1]}, index=[day])
    missing = {}
    assert complete_forward_returns(rows, day, pd.Index(["A", "B", "D"]), missing) is None
    assert missing == {"2025-01-01": ["A", "D"]}
    assert complete_forward_returns(rows, day, pd.Index(["C", "B"])).tolist() == [0.1, 0.2]
    with pytest.raises(ValueError):
        complete_forward_returns(rows, day, pd.Index(["C", "C"]))


def test_generic_validator_does_not_rerank_an_incomplete_window():
    factors = {str(i): float(i) for i in range(10)}
    returns = {k: v / 100 for k, v in factors.items()}
    bad = dict(returns)
    del bad["9"]
    report = evaluate_factor_validation(
        factor_id="test.a",
        factor_values={"d1": factors, "d2": factors},
        forward_returns={"d1": bad, "d2": returns},
        bootstrap_iterations=5,
    )
    assert report["coverage"]["unscored_dates"] == ["d1"]
    assert report["portfolio"]["gross"]["mean"] == pytest.approx(0.085)


def test_both_arenas_record_missing_winner_and_do_not_select_runner_up():
    days = pd.bdate_range("2025-01-02", periods=7)
    symbols = [f"S{i}" for i in range(30)]
    scores = pd.DataFrame([range(30)] * 7, index=days, columns=symbols, dtype=float)
    forward = scores / 10000
    forward.loc[days[2], "S29"] = np.nan
    missing = {str(days[2].date()): ["S29"]}
    us, trace = _run_variant(
        scores,
        forward,
        days,
        pd.DataFrame({"exp_none": 1.0}, index=days),
        overlay="none",
        hysteresis_rank=10,
        cost_bps_one_way=10.0,
    )
    assert us["incomplete_labels"] == missing and days[2] not in trace.index
    single = _evaluate_single_factor(scores, forward, days, top_k=10, cost_bps_one_way=10.0)
    assert single["incomplete_labels"] == missing and single["n_periods"] == 6
    cn, _ = _run_sim(
        score_mat=scores,
        dollar_vol_20d=scores + 1,
        idiovol_20d=scores + 1,
        breadth_ma60=pd.Series(0.5, index=days),
        fwd_open_ret=forward,
        rebal_dates=days,
    )
    assert cn["incomplete_labels"] == missing and cn["n_periods"] == 6



@pytest.mark.parametrize("overrides", [
    {"ic_ir": -0.25, "mean_rank_ic": -0.04, "q5_minus_q1_ann": -0.26,
     "quintile_mono": -1.0, "top_k_ann_excess_net": -0.18},
    {"ic_ir": -0.25}, {"mean_rank_ic": -0.01}, {"consistent_folds": 2},
    {"top_k_ann_excess_net": 0.0}, {"top_k_ann_excess_net": np.nan},
    {"quintile_mono": -1.0}, {"q5_minus_q1_ann": -0.1},
    {"valid": False},
])
def test_l1_retains_signed_diagnostics_but_never_promotes_reversed_or_unprofitable_results(overrides):
    good = dict(valid=True, ic_ir=0.20, mean_rank_ic=0.03, consistent_folds=4, total_folds=5,
                top_k_ann_excess_net=0.05, quintile_mono=0.8, q5_minus_q1_ann=0.03)
    other = dict(good, **overrides)
    rows = _directional_l1({"example": good, "blocked": other, "incomplete": {"valid": True}})
    assert rows["l1_survivors"] == [{"factor": "example", **good}]
    assert rows["l1_survivor_count"] == 1
    assert rows["l1_direction"] == "high_score_long"
    assert rows["l1_rejections"]["incomplete"]
    assert rows["l1_rejections"]["blocked"]
    if other["valid"]:
        assert next(row for row in rows["top_15_by_abs_icir"] if row["factor"] == "blocked")["ic_ir"] == other["ic_ir"]
    assert "factor" not in other
