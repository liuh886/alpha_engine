"""Synthetic checks for matched expanding ridge and economic increment."""

import json

import numpy as np
import pandas as pd
import pytest

from scripts import delay_transfer as dt
from scripts.annual_cash import joint_features, paired_increment
from scripts.residual_study_worker import paired_studies


def contract():
    study = paired_studies()["joint_cash"]
    return study.validate(study.path.read_bytes())


def test_frozen_pair_and_supplement_required(tmp_path):
    cfg = contract()
    assert cfg["maximum_trials"] == cfg["prior_trial_count"] + 4 == 125
    assert cfg["sample"]["end"] < "2026-11-20"
    assert cfg["candidate_factors"] == ["joint.price_ridge", cfg["primary_model"]]
    with pytest.raises(ValueError, match="Protocol mismatch"):
        paired_studies()["joint_cash"].transfer(cfg, {"us": None}, tmp_path / "out")
    with pytest.raises(ValueError, match="Protocol mismatch"):
        paired_studies()["annual_cash"].transfer(cfg, {"us": None, "cash": None}, tmp_path / "out")
    with pytest.raises(ValueError, match="Protocol mismatch"):
        paired_studies()["joint_cash"].transfer(
            dict(cfg, primary_model=cfg["candidate_factors"][0]),
            {"us": None, "cash": None},
            tmp_path / "out",
        )


def test_joint_interactions_use_average_tied_ranks_without_changing_control():
    rng = np.random.default_rng(1)
    prices = pd.DataFrame(rng.lognormal(size=(21, 5)))
    rows = pd.DataFrame({"cash": [0, 2, 2, 2, 5], "roa": [1, 4, 3, 5, 6]})
    result = joint_features(prices, rows)
    assert list(result) == ["r5", "r20", "risk", "roa", "cash", "roa_risk", "cash_risk"]
    assert (result.cash_risk.iloc[1:4] == 0).all()
    np.testing.assert_allclose(
        result.cash_risk, (result.risk.rank() - 3) * np.array([-2, 0, 0, 0, 2]) / 25
    )
    alt = joint_features(prices, rows * 10)
    pd.testing.assert_frame_equal(result.iloc[:, :3], alt.iloc[:, :3])
    with pytest.raises(ValueError, match="Misaligned"):
        joint_features(prices, rows.iloc[::-1])


def test_matured_open_clock_and_common_candidates(monkeypatch):
    from scripts import annual_cash as ac

    cfg = contract()
    rng = np.random.default_rng(1621)
    sessions = pd.bdate_range("2022-08-01", periods=330).strftime("%Y-%m-%d")
    ids = [str(i) for i in range(52)]
    prices = pd.DataFrame(
        rng.lognormal(size=(len(sessions), len(ids))), index=sessions, columns=ids
    )
    sectors = pd.Series(["x", "y"] * 26, index=ids)
    data = {s: dict(assets=rng.uniform(2, 9), cash=rng.normal(), roa=rng.normal()) for s in ids[1:]}

    def records(events, names, day, audit):
        audit["annual_exclusions"] = {"0": "no_visible_annual"}
        return data

    monkeypatch.setattr(ac, "annual_records", records)
    model = dt.JointForecast(cfg["sample"], cfg)
    opens = prices.copy()
    # This open is both an exit and the following entry. Lose both windows.
    opens.iloc[71, 3] = np.nan
    for t in range(60, 311, 10):
        day = sessions[t]
        audit = dict(entry=sessions[t + 1], exit=sessions[t + 11])
        out = model(audit, prices.loc[:day], opens.loc[:day], prices.loc[:day], None, sectors, {})
        assert audit["n"] == 51 and audit["missing"]["statement"] == ["0"]
        assert not audit["train_through"] or audit["train_through"] < day
        counts = [m.n for m in model.models]
        assert counts == [max(0, (t - 60) // 10 - 3)] * 4
        if counts[0] < 20:
            assert out is None and audit["blocked"] == "warmup"
        else:
            assert [len(w) for w in audit["weights"]] == [3, 7, 3, 7]
            assert all(
                list(panel.columns) == cfg["candidate_factors"] and list(panel.index) == ids[1:]
                for panel in out
            )
            for i in (0, 2):
                np.testing.assert_allclose(model.models[i].xx, model.models[i + 1].xx[:3, :3])
                np.testing.assert_allclose(model.models[i].xy, model.models[i + 1].xy[:3])
    assert all(
        m.excluded == {sessions[71]: "incomplete_label", sessions[81]: "incomplete_label"}
        for m in model.models
    )


def test_increment_is_date_matched_and_charges_both_sides():
    cfg = contract()
    cfg["statistics"]["bootstrap_iterations"] = 200
    ctrl, primary = cfg["candidate_factors"]
    a = dict(
        ic=0.12,
        robust=0.10,
        gross=0.02,
        turnover=0.2,
        ew=0.01,
        benchmark=0.015,
        mom_gross=0.01,
        mom_turnover=0.3,
        stress_valid=True,
    )
    b = dict(a, ic=0.09, robust=0.12, gross=0.021, turnover=0.8)
    data = {
        ctrl: {str(i): a.copy() for i in range(40)},
        primary: {str(i): b.copy() for i in reversed(range(40))},
    }
    paired, checks = paired_increment(data, cfg)
    x = paired["periods"]["9"]
    assert x["net"] == pytest.approx(0.001 - 0.006 * 0.6)
    assert x["ic"] == pytest.approx(-0.03)
    assert paired["summary"]["stress_mean"] == pytest.approx(0.001)
    assert checks == dict(
        incremental_ic=False,
        incremental_net=False,
        incremental_winsor=True,
        incremental_stress=True,
    )
    json.dumps(paired, allow_nan=False)
    data[primary]["5"]["ew"] = 0
    with pytest.raises(ValueError, match="Unmatched baseline"):
        paired_increment(data, cfg)
    del data[primary]["5"]
    with pytest.raises(ValueError, match="Unpaired"):
        paired_increment(data, cfg)
