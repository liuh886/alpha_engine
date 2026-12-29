"""Synthetic method checks only. No governed panel or observed price enters these tests."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from scripts import delay_transfer as dt
from scripts.residual_study_worker import paired_studies
from src.research.research_protocol import protocol_sha256, validate_research_protocol


def frozen():
    p = Path("configs/research_protocols/cross_sectional_delay_v1_20261228.json")
    spec = validate_research_protocol(json.loads(p.read_bytes()))
    assert protocol_sha256(spec) == dt.PIN
    return spec


def test_disjoint_market_inputs_and_trial_budget(tmp_path):
    cfg = frozen()
    assert cfg["prior_trial_count"] + len(cfg["candidate_factors"]) == cfg["maximum_trials"] == 112
    assert cfg["sample"]["end"] < "2026-11-20"
    assert cfg["sample"]["archive_sha256"] != cfg["replication"]["archive_sha256"]
    bad = tmp_path / "wrong"
    bad.write_bytes(b"replacement")
    with pytest.raises(ValueError, match="Exchange changed"):
        dt.study(bad, cfg["sample"], cfg)
    cfg["training"] += "!"
    with pytest.raises(ValueError, match="Protocol mismatch"):
        paired_studies()["delay_transfer"].transfer(
            cfg, {"us": bad, "cn": bad}, tmp_path / "result"
        )


def test_own_return_excluded_and_small_sectors_blocked():
    r = pd.DataFrame([[1.0, 2.0, 6.0, 3.0, 4.0]], columns=list("abcde"))
    s = pd.Series(["x", "x", "x", "y", "y"], index=r.columns)
    p = dt.peer_returns(r, s)
    assert p.loc[0, "a"] == 4 and p.loc[0, "b"] == 3.5
    assert p[["d", "e"]].isna().all().all()
    r.loc[0, "a"] = -999
    assert dt.peer_returns(r, s).loc[0, "a"] == 4


def test_synthetic_known_market_and_peer_response():
    rng = np.random.default_rng(6)
    m, g = rng.normal(size=(2, 60))
    residual = np.zeros(60)
    for k in range(1, 60):
        residual[k] = 0.2 * m[k - 1] + 0.3 * g[k - 1] - 0.1 * residual[k - 1]
    own = m + g + residual
    observed = dt.contributions(own, m, m + g)
    expected = np.array([0.2, 0.3, -0.1]) * np.array(
        [v[-1] - v[:-1].mean() for v in (m, g, residual)]
    )
    np.testing.assert_allclose(observed, expected, atol=1e-11)
    assert dt.contributions(own, m, m) is None


def test_ridge_waits_for_maturity_then_matches_augmented_solver():
    rng = np.random.default_rng(17)
    model = dt.ExpandingRidge()
    opens = pd.DataFrame(rng.uniform(50, 200, (49, 9)))
    features, labels = [np.eye(3)], [np.zeros(3)]
    for entry in range(0, 40, 2):
        x = rng.normal(size=(9, 3))
        model.queue(entry, entry + 1, opens.columns, x)
        features.append(x / 3)
        order = np.argsort(
            np.argsort(opens.loc[entry + 1].to_numpy() / opens.loc[entry].to_numpy())
        )
        labels.append((order - 4) / np.sqrt(60))
    model.mature(opens.loc[:39])
    assert model.n == 19 and model.last_exit == 37
    with pytest.raises(ValueError, match="Too few"):
        model.predict(features[0])
    model.mature(opens.loc[:40])
    expected = np.linalg.lstsq(np.vstack(features), np.concatenate(labels), rcond=None)[0]
    y, coef = model.predict(np.eye(3))
    assert model.last_exit == 39
    np.testing.assert_allclose(coef, expected, atol=1e-12)
    np.testing.assert_allclose(y, expected, atol=1e-12)
    model.mature(opens)
    assert model.n == 20


def test_missing_or_constant_labels_exclude_entire_training_windows():
    model = dt.ExpandingRidge()
    opens = pd.DataFrame(np.ones((6, 3)))
    opens.loc[2, 1] = np.nan
    model.queue(1, 2, opens.columns, np.eye(3))
    model.queue(3, 4, opens.columns, np.eye(3))
    model.mature(opens)
    assert model.n == 0
    assert model.excluded == {2: "incomplete_label", 4: "constant_label"}


def test_signal_clock_and_both_stress_fits(monkeypatch):
    cfg = frozen()
    sample = cfg["sample"]
    rng = np.random.default_rng(5)
    days = pd.bdate_range("2022-01-03", periods=400).strftime("%Y-%m-%d")
    names = [f"stock{i}" for i in range(60)]
    sectors = pd.Series(["A", "B", "C"] * 20, index=names)
    closes = pd.DataFrame(
        np.exp(rng.normal(0, 0.02, (400, 60)).cumsum(0)), index=days, columns=names
    )
    opens = closes * rng.uniform(0.98, 1.02, size=closes.shape)
    volumes = closes * 200
    ref = pd.DataFrame({"close": np.exp(rng.normal(0, 0.02, 400).cumsum())}, index=days)
    model = dt.DelayForecast(sample, cfg)
    monkeypatch.setattr(dt, "book_size", lambda *args: 75.0)
    for t in range(60, 301, 10):
        audit = dict(entry=days[t + 1], exit=days[t + 11])
        frames = model(
            audit,
            closes.iloc[: t + 1],
            opens.iloc[: t + 1],
            volumes.iloc[: t + 1],
            ref.iloc[: t + 1],
            sectors,
            {},
        )
        if days[t] < dt.TEST_START or audit["training_windows"] < 20:
            assert frames is None
        else:
            assert audit["train_through"] == days[t - 9]
            assert frames[0].shape == frames[1].shape == (60, 4)
            assert np.isfinite(frames[0]).all().all()
            np.testing.assert_allclose(frames[0].groupby(sectors).mean(), 0, atol=1e-8)
    assert frames is not None


def test_paired_runtime_keeps_only_pinned_protocols_and_modules(tmp_path):
    from zipfile import ZipFile

    from scripts.prepare_residual_study import pack_runtime, runtime_modules
    from scripts.volatility_transfer import PIN as RISK_PIN

    target = pack_runtime(tmp_path)
    files = {module.as_posix() for module in runtime_modules()}
    packages = {
        name + "/__init__.py" for name in ("scripts", "src", "src/research", "src/factor_api")
    }
    with ZipFile(target) as archive:
        assert archive.testzip() is None
        assert set(archive.namelist()) == files | packages | {
            "risk_protocol.json",
            "delay_protocol.json",
            "volume_protocol.json",
            "gap_protocol.json",
            "asymmetry_protocol.json",
            "timing_protocol.json",
            "peer_protocol.json",
            "state_protocol.json",
            "cash_protocol.json",
            "joint_protocol.json",
        }
        assert protocol_sha256(json.loads(archive.read("risk_protocol.json"))) == RISK_PIN
        assert protocol_sha256(json.loads(archive.read("delay_protocol.json"))) == dt.PIN
        for name in files:
            assert archive.read(name) == Path(name).read_bytes()
    original = target.read_bytes()
    with pytest.raises(FileExistsError):
        pack_runtime(tmp_path)
    assert target.read_bytes() == original


def test_paired_exchange_refuses_checkout_and_drift(tmp_path, monkeypatch):
    from scripts import prepare_residual_study as prep

    with pytest.raises(ValueError, match="outside the checkout"):
        prep.prepare(Path.cwd() / "study", "paired_runtime")
    monkeypatch.setattr(dt, "PIN", "9" * 64)
    with pytest.raises(ValueError, match="Delay protocol"):
        prep.pack_runtime(tmp_path)
    assert not (tmp_path / "runtime.zip").exists()


def test_volume_surprise_preceding_median_and_exclusions():
    import statistics

    rng = np.random.default_rng(1228)
    c = pd.DataFrame(np.exp(rng.normal(0, 0.03, (40, 4)).cumsum(0)), columns=list("abcd"))
    v = pd.DataFrame(rng.uniform(10, 100, (40, 4)), columns=c.columns)
    v.loc[39, "a"] = 900
    v.loc[0, "b"] = 0
    v["c"] = 20
    c.loc[38, "d"] = np.nan
    x, good = dt.volume_surprise(c, v)
    assert list(x.index) == ["a"]
    assert good.tolist() == [True, False, True, False]
    ret = [c.a[i] / c.a[i - 1] - 1 for i in range(20, 40)]
    abnormal = [np.log(v.a[i] / statistics.median(v.a.iloc[i - 20 : i])) for i in range(20, 40)]
    assert x["a"] == pytest.approx(statistics.correlation(ret, abnormal))
    with pytest.raises(ValueError, match="Misaligned"):
        dt.volume_surprise(c, v.iloc[::-1])


def test_volume_protocol_rejects_substitution(tmp_path):

    cfg = validate_research_protocol(
        json.loads(paired_studies()["volume_surprise"].path.read_bytes())
    )
    assert protocol_sha256(cfg) == dt.VOLUME_PIN
    assert cfg["prior_trial_count"] + 1 == cfg["maximum_trials"] == 114
    assert cfg["sample"]["end"] < "2026-11-20"
    for market in ["sample", "replication"]:
        assert cfg[market]["archive_sha256"] == frozen()[market]["archive_sha256"]
    inputs = dict(us=None, cn=None)
    with pytest.raises(ValueError, match="Protocol mismatch"):
        paired_studies()["delay_transfer"].transfer(cfg, inputs, tmp_path / "wrong")
    cfg["direction"] = "negative"
    with pytest.raises(ValueError, match="Protocol mismatch"):
        paired_studies()["volume_surprise"].transfer(cfg, inputs, tmp_path / "wrong")


def test_asymmetry_recovers_both_slopes_and_excludes_invalid_volume():
    m = np.tile([0.01, -0.02, 0.03, -0.01, 0.02, -0.03], 10)

    def prices(returns):
        return np.r_[1.0, (1 + returns).cumprod()]

    bench = pd.Series(prices(m))
    c = pd.DataFrame(
        {
            "convex": prices(np.maximum(m, 0)),
            "linear": prices(0.5 * m),
            "excluded": prices(m),
            "flat": 1.0,
        }
    )
    v = c * 0 + 100.0
    v.loc[0, "excluded"] = 0
    fit, good = dt.market_asymmetry(c, v, bench)
    assert list(fit.index) == ["convex", "linear"]
    assert not good["excluded"]
    assert fit.beta.tolist() == pytest.approx([0.5, 0.5])
    assert fit.gamma.tolist() == pytest.approx([0.5, 0])
    with pytest.raises(ValueError, match="Misaligned"):
        dt.market_asymmetry(c, v, bench[::-1])
    v[:] = 0
    assert dt.market_asymmetry(c, v, bench)[0].empty


def test_asymmetry_requires_two_sided_market_support_and_full_rank():
    c = pd.DataFrame({"a": np.arange(61) + 1.0})
    assert dt.market_asymmetry(c, c, c.a)[0] is None
    bench = pd.Series([1.0, 1.01] * 30 + [1.0])
    assert dt.market_asymmetry(c, c, bench)[0] is None
    bench.iloc[-1] = np.nan
    with pytest.raises(ValueError, match="Invalid benchmark"):
        dt.market_asymmetry(c, c, bench)


def test_asymmetry_protocol_cannot_substitute_market_or_direction(tmp_path):

    cfg = validate_research_protocol(
        json.loads(paired_studies()["market_asymmetry"].path.read_bytes())
    )
    assert protocol_sha256(cfg) == dt.ASYMMETRY_PIN
    assert cfg["maximum_trials"] == cfg["prior_trial_count"] + 1 == 116
    assert cfg["sample"]["end"] < "2026-11-20"
    for market in ["sample", "replication"]:
        assert cfg[market]["archive_sha256"] == frozen()[market]["archive_sha256"]
    for field, value in [("direction", "negative"), ("sample", cfg["replication"])]:
        with pytest.raises(ValueError, match="Protocol mismatch"):
            paired_studies()["market_asymmetry"].transfer(
                dict(cfg, **{field: value}), dict(us=None, cn=None), tmp_path / "wrong"
            )


def test_timing_refuses_extra_market_and_records_missing_pairs(tmp_path):

    cfg = validate_research_protocol(
        json.loads(paired_studies()["filing_timeliness"].path.read_bytes())
    )
    assert protocol_sha256(cfg) == dt.TIMING_PIN
    assert cfg["sample"] == frozen()["sample"]
    assert cfg["maximum_trials"] == cfg["prior_trial_count"] + 1 == 117
    with pytest.raises(ValueError, match="Protocol mismatch"):
        paired_studies()["filing_timeliness"].transfer(
            cfg, dict(us=None, cn=None), tmp_path / "wrong"
        )
    predictor = dt.ControlledForecast(cfg["sample"], cfg)
    dates = pd.date_range("2024-01-01", periods=21).strftime("%Y-%m-%d")
    closes = pd.DataFrame({"a": [1] * 21, "b": [0] + [1] * 20}, index=dates)
    audit = dict(entry="2024-01-22", exit="2024-02-01")
    assert predictor(audit, closes, None, closes, None, None, {}) is None
    assert audit["blocked"] == "coverage"
    assert audit["missing"]["statement"] == ["a"]
    assert audit["missing"]["history"] == ["b"]


def test_peer_clock_self_and_minimum_support():
    dates = pd.date_range("2024-01-01", periods=81).strftime("%Y-%m-%d")
    t = np.arange(81)
    price = np.cumprod(1 + 0.01 * np.sin(t))
    market = pd.Series(np.cumprod(1 + 0.01 * np.cos(t)), index=dates)
    closes = pd.DataFrame({k: price for k in "abcde"}, index=dates)
    closes["f"] = 1
    data = pd.DataFrame(
        dict(
            disclosed=[dates[-2]] * 3 + [dates[-21], dates[-1], dates[-2]],
            profitability=[99, 1, 3, 100, 200, 300],
        ),
        index=list("abcdef"),
    )
    scores, log = dt.peer_profit(closes, market, data)
    assert log["senders"] == list("abc")
    assert log["constant_residual"] == ["f"]
    assert scores.a == pytest.approx(2)
    closes.iloc[-20:, 0] = 7
    data.loc["a", "profitability"] = -500
    assert dt.peer_profit(closes, market, data)[0].a == pytest.approx(2)
    data.loc["b", "disclosed"] = dates[-1]
    scores, log = dt.peer_profit(closes, market, data)
    assert log["insufficient_peers"] == ["a", "c"]
    assert "a" not in scores
    data["disclosed"] = dates[-1]
    assert dt.peer_profit(closes, market, data)[0].empty
    with pytest.raises(ValueError, match="clock"):
        dt.peer_profit(closes, market[::-1], data)


def test_peer_pin_and_single_market(tmp_path):

    cfg = validate_research_protocol(json.loads(paired_studies()["peer_profit"].path.read_bytes()))
    assert protocol_sha256(cfg) == dt.PEER_PIN
    assert cfg["sample"] == frozen()["sample"]
    assert cfg["maximum_trials"] == cfg["prior_trial_count"] + 1 == 118
    with pytest.raises(ValueError, match="Protocol mismatch"):
        paired_studies()["peer_profit"].transfer(cfg, dict(us=None, cn=None), tmp_path / "wrong")


@pytest.mark.parametrize("scale,sign", [(2, -1), (0.5, 1)])
def test_state_signal_separates_recent_market_from_prior_and_removes_beta(scale, sign):
    m = np.tile([-0.02, 0.01, -0.01, 0.02], 15)
    m[-20:] *= scale

    def prices(r):
        return np.cumprod(np.r_[1, 1 + r])

    benchmark = pd.Series(prices(m))
    # Orthogonal to both slopes within each 20-session block.
    shock = np.tile(
        np.r_[[0.003, -0.003, 0.003, -0.003, -0.003, 0.003, -0.003, 0.003], np.zeros(12)], 3
    )
    c = pd.DataFrame(dict(linear=prices(m), mixed=prices(m + shock)))
    fit, _ = dt.market_asymmetry(c, c, benchmark)
    audit = {}
    scores = dt.state_scores(fit, benchmark, audit)
    assert list(scores.index) == ["mixed"]
    assert scores.mixed == pytest.approx(sign * shock[-20:].std())
    assert audit["recent_sd"] == pytest.approx(scale * audit["prior_sd"])


def test_both_states_must_pass_and_no_substitution(tmp_path):

    cfg = validate_research_protocol(
        json.loads(paired_studies()["volatility_state"].path.read_bytes())
    )
    assert protocol_sha256(cfg) == dt.STATE_PIN
    assert cfg["maximum_trials"] == cfg["prior_trial_count"] + 2 == 120
    with pytest.raises(ValueError, match="Protocol mismatch"):
        paired_studies()["volatility_state"].transfer(cfg, dict(us=None), tmp_path / "wrong")
    ledger = {i: dict(state="expansion" if i < 20 else "other") for i in range(40)}
    diag = {i: dict(ic=0.01) for i in ledger}
    assert dt.state_summary(ledger, diag)[1]
    diag[39]["ic"] = -0.3
    assert not dt.state_summary(ledger, diag)[1]
    del diag[39]
    assert not dt.state_summary(ledger, diag)[1]


def test_state_reserves_other_market_without_using_its_result():
    from scripts.residual_study_worker import padded_family

    cfg = validate_research_protocol(
        json.loads(paired_studies()["volatility_state"].path.read_bytes())
    )
    with pytest.raises(ValueError, match="Trial count mismatch"):
        padded_family([0.02], cfg)
    assert padded_family([0.02], cfg, reserved=1) == [0.02] + [1.0] * 119
    with pytest.raises(ValueError, match="Trial count mismatch"):
        padded_family([0.02, 0.01], cfg, reserved=1)


def test_annual_cash_requires_original_same_duration_and_conservative_availability():
    from datetime import date
    from scripts.annual_cash import annual_cash, FLOW, INCOME

    base = dict(
        start="2024-01-01", end="2024-12-31", filed="2025-02-01", accn="original", form="10-K"
    )
    fields = {
        FLOW: [dict(base, val=12)],
        INCOME: [dict(base, val=10)],
        "Assets": [dict(base, val=100)],
    }
    signal = date(2025, 2, 3)
    assert annual_cash(fields, date(2025, 2, 2))[0] is None
    assert annual_cash(fields, signal)[0] == dict(assets=100, roa=0.1, cash=0.02)
    assert annual_cash({}, signal)[0] is None
    for key, value, reason in [
        ("accn", "other", "document"),
        ("start", "2024-01-02", "duration"),
        ("form", "10-K/A", "amended"),
    ]:
        other = {**fields, FLOW: [dict(fields[FLOW][0], **{key: value})]}
        assert annual_cash(other, signal) == (None, reason)
    future = dict(fields[FLOW][0], form="10-K/A", filed="2025-03-01", val=999)
    updated = {**fields, FLOW: fields[FLOW] + [future]}
    assert annual_cash(updated, signal) == annual_cash(fields, signal)
    assert annual_cash(updated, date(2025, 3, 4)) == (None, "amended")
    assert annual_cash({**fields, FLOW: fields[FLOW] * 2}, signal) == (None, "missing_or_duplicate")
    newer = dict(base, start="2025-01-01", end="2025-12-31", filed="2026-02-01", accn="next", val=4)
    assert annual_cash({**fields, FLOW: fields[FLOW] + [newer]}, date(2026, 2, 4)) == (
        None,
        "missing_or_duplicate",
    )


def test_cash_rejects_replaced_extract(tmp_path):

    cfg = validate_research_protocol(json.loads(paired_studies()["annual_cash"].path.read_bytes()))
    assert protocol_sha256(cfg) == dt.CASH_PIN
    assert cfg["maximum_trials"] == cfg["prior_trial_count"] + 1 == 121
    bad = tmp_path / "bad"
    bad.write_bytes(b"{}")
    with pytest.raises(ValueError, match="Cash extract mismatch"):
        paired_studies()["annual_cash"].transfer(cfg, dict(us=None, cash=bad), tmp_path / "wrong")


@pytest.mark.parametrize(
    ("mode", "files", "result"),
    [
        ("volatility_transfer", ["us.zip", "cn.zip"], "volatility.json"),
        ("delay_transfer", ["us.zip", "cn.zip"], "delay-results.json"),
        ("volume_surprise", ["us.zip", "cn.zip"], "volume-results.json"),
        ("gap_reversal", ["us.zip", "cn.zip"], "gap-results.json"),
        ("market_asymmetry", ["us.zip", "cn.zip"], "asymmetry-results.json"),
        ("filing_timeliness", ["us.zip"], "timing-results.json"),
        ("peer_profit", ["us.zip"], "peer-results.json"),
        ("volatility_state", ["us.zip", "cn.zip"], "state-results.json"),
        ("joint_cash", ["us.zip", "cash.json"], "joint-results.json"),
        ("annual_cash", ["us.zip", "cash.json"], "cash-results.json"),
    ],
)
def test_runtime_dispatch_validates_each_source_before_call(
    tmp_path, monkeypatch, mode, files, result
):
    from hashlib import sha256
    from scripts import residual_study_worker as worker
    from scripts.prepare_residual_study import pack_runtime

    runtime = pack_runtime(tmp_path)
    entry = paired_studies()[mode]

    def fake(protocol, inputs, target):
        assert protocol_sha256(protocol) == entry.pin
        assert [p.name for p in inputs.values()] == files
        assert target == tmp_path / result
        target.write_bytes(b"receipt")

    monkeypatch.setattr(worker, "CONTENT", tmp_path)
    monkeypatch.setattr(worker, "paired_studies", lambda: {mode: entry._replace(transfer=fake)})
    for name in files:
        p = tmp_path / name
        p.write_bytes(name.encode())
        var = f"AE_{p.stem.upper()}_SHA256"
        monkeypatch.setenv(var, sha256(p.read_bytes()).hexdigest())
    expected = sha256(p.read_bytes()).hexdigest()
    monkeypatch.setenv(var, "0" * 64)
    with pytest.raises(ValueError, match="mismatched"):
        worker.run_paired(mode, runtime)
    monkeypatch.setenv(var, expected)
    worker.run_paired(mode, runtime)
    with pytest.raises(ValueError, match="Existing result"):
        worker.run_paired(mode, runtime)
    assert (tmp_path / result).read_bytes() == b"receipt"


def test_gap_reversal_pairs_the_same_day_and_counts_strict_inequalities():
    dates = pd.date_range("2023-01-01", periods=21)
    c = pd.DataFrame(10.0, index=dates, columns=list("ABCDE"))
    o = c.copy()
    v = c.copy()
    # The first close supplies an anchor only. Equality on either leg is false.
    o.iloc[0, 0] = 15.0
    o.iloc[1, 0] = 11.0
    o.iloc[2, 0] = 9.0
    o.iloc[3, 0] = 12.0
    c.iloc[3, 0] = 12.0
    o.iloc[4, 0] = 12.0
    o.iloc[20, 0] = 11.0
    v.iloc[1, 1] = 0.0
    c.iloc[0, 2] = np.nan
    o.iloc[19, 3] = np.inf
    score, good, margins = dt.gap_reversal(c, o, v)
    assert good.tolist() == [True, False, False, False, True]
    assert score.to_dict() == {"A": 2 / 20, "E": 0.0}
    assert margins.loc["A"].to_dict() == {"up_gap": 3 / 20, "down_day": 3 / 20}
    # A consistent unit change leaves the event unchanged.
    assert dt.gap_reversal(c * 0.5, o * 0.5, v)[0].equals(score)
    for wrong in [o.iloc[::-1], o.iloc[1:], o.iloc[:, ::-1]]:
        with pytest.raises(ValueError, match="Misaligned"):
            dt.gap_reversal(c, wrong, v)


def test_gap_schedule_and_controls_are_frozen(tmp_path, monkeypatch):
    entry = paired_studies()["gap_reversal"]
    cfg = entry.validate(entry.path.read_bytes())
    assert entry.pin == dt.GAP_PIN
    assert cfg["maximum_trials"] == cfg["prior_trial_count"] + 2 == 127
    assert cfg["sample"]["end"] < "2026-11-20"
    assert cfg["holding_period_sessions"] == 10 and cfg["direction"] == "positive"
    with pytest.raises(ValueError, match="Protocol mismatch"):
        entry.transfer(
            dict(cfg, direction="negative"), {"us": None, "cn": None}, tmp_path / "wrong"
        )
    with pytest.raises(ValueError, match="Protocol mismatch"):
        entry.transfer(cfg, {"us": None}, tmp_path / "wrong")
    rng = np.random.default_rng(44)
    names = [f"s{i}" for i in range(55)]
    days = pd.bdate_range("2023-01-02", periods=23).strftime("%Y-%m-%d")
    c = pd.DataFrame(100.0 * np.exp(rng.normal(size=(23, 55)) * 0.03), index=days, columns=names)
    o = c * (1 + rng.normal(size=c.shape) * 0.01)
    v = c * 100
    sectors = pd.Series(["a", "b", "c", "d", "e"] * 11, index=names)
    dates = []

    def book(events, day, market):
        dates.append(day.isoformat())
        return events

    monkeypatch.setattr(dt, "book_size", book)
    cut = days[20]
    score = dt.ControlledForecast(cfg["sample"], cfg)
    events = {s: i + 1 for i, s in enumerate(names)}

    def predict():
        audit = dict(entry=days[21], exit="2023-03-01")
        return score(audit, c.loc[:cut], o.loc[:cut], v.loc[:cut], None, sectors, events)[0].iloc[
            :, 0
        ]

    actual = predict()
    assert dates == [cut] * len(names)
    x, m = [], []
    for s in names:
        up = [o[s].iloc[t] > c[s].iloc[t - 1] for t in range(1, 21)]
        down = [o[s].iloc[t] > c[s].iloc[t] for t in range(1, 21)]
        x.append([sum(up), sum(down)])
        m.append(sum(u and d for u, d in zip(up, down)))
    assert np.max(np.abs(actual.to_numpy() @ pd.DataFrame(x).rank(pct=True).to_numpy())) < 1e-7
    assert actual.std(ddof=0) == pytest.approx(1)
    assert actual.to_numpy() @ pd.Series(m).rank().to_numpy() > 0
    # No next-open or exit information reaches the cross-section.
    o.iloc[21:] = np.nan
    c.iloc[21:] = 1.0e7
    pd.testing.assert_series_equal(actual, predict())
