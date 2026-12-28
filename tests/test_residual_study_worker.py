"""Small synthetic checks for the frozen CN130 worker. No market data or fitting."""

from datetime import date, timedelta
from math import sqrt

import numpy as np
import pandas as pd
import pytest

from scripts.residual_study_worker import (
    independent_ic,
    picks,
    report_at,
    windows,
    residuals,
    rank_pvalue,
)


def test_ties_constant_and_nonfinite():
    assert independent_ic([1, 2, 2, 3], [1, 3, 2, 4]) == pytest.approx(sqrt(0.9))
    assert independent_ic([1, 1, 2, 3], [10, 20, 20, 30]) == pytest.approx(5 / 6)
    assert independent_ic([1, 1], [1, 2]) is None
    with pytest.raises(ValueError):
        independent_ic([1, np.nan], [2, 3])


def test_windows_mature_in_bounds_and_never_train_on_next_open():
    periods = windows(132)
    assert windows(71) == []
    assert periods[0] == (60, 61, 71)
    assert periods[-1][2] == 131
    assert all(a[2] == b[1] > b[0] for a, b in zip(periods, periods[1:]))


def test_no_substitution_on_missing_outcomes():
    basket = picks({"C": 1, "A": 2, "B": 2, "E": 1, "F": 0})
    assert basket == ["A"]
    future = {"A": None, "B": 10}
    assert future[basket[0]] is None


def test_availability_and_staleness_are_strict():
    now = date(2026, 2, 1)
    old = now - timedelta(days=180)
    prior = now - timedelta(days=2)
    rows = [
        (prior, old, "doc1", "stockholders_equity", 3.0),
        (prior, old, "doc1", "total_assets", 5.0),
    ]
    assert report_at(rows, now) == (3.0, 5.0)
    assert report_at(rows, now + timedelta(days=1)) is None
    assert report_at(rows, prior) is None
    partial = (prior, old + timedelta(days=90), "doc2", "total_assets", 6.0)
    late = (now, old + timedelta(days=90), "doc2", "stockholders_equity", 4.0)
    assert report_at([*rows, partial, late], now) is None
    assert report_at([*rows, partial, late], now + timedelta(days=1)) == (4.0, 6.0)
    assert report_at([*rows, rows[-1]], now) is None
    assert report_at([rows[0], (prior, old, "doc2", "total_assets", 5.0)], now) is None


def test_residuals_are_neutral_to_declared_controls_only():
    rng = np.random.default_rng(103)
    raw = pd.DataFrame(rng.normal(size=(30, 5)))
    sectors = pd.Series(["A", "B", "C"] * 10)
    size = pd.Series(rng.uniform(1, 10, 30))
    momentum = pd.Series(rng.normal(size=30))
    out = residuals(raw, sectors, size, momentum)
    assert out.shape == (30, 6)
    assert np.allclose(out.iloc[:, -1], out.iloc[:, :5].mean(axis=1))
    assert np.allclose(out.groupby(sectors).mean(), 0, atol=1e-9)
    for control in (size, momentum):
        assert np.allclose(out.T @ control.rank(), 0, atol=1e-8)


def test_p_value_rejects_tiny_sample_and_adverse_direction():
    stats = dict(bootstrap_block_size=5, bootstrap_iterations=100, seed=42)
    assert rank_pvalue([0.9] * 3, stats) == 1.0
    assert rank_pvalue([-0.1] * 20, stats) == 1.0
    assert rank_pvalue([0.1] * 20, stats) == pytest.approx(1 / 101)


def test_original_filing_same_period_comparison_and_no_restatement():
    from scripts.residual_study_worker import filing_change

    def generate(yr, profit, book, assets):
        return [
            dict(
                fiscal_period_end=f"{yr}-03-31",
                available_at=f"{yr}-05-01T00:00:00Z",
                fiscal_period="Q1",
                source_document_id=str(yr),
                filing_type="10-Q",
                currency="USD",
                unit="USD",
                is_derived=False,
                revision_sequence=0,
                field=key,
                value=val,
            )
            for key, val in [
                ("total_assets", assets),
                ("net_income", profit),
                ("stockholders_equity", book),
            ]
        ]

    prior = generate(2025, 1, 4, 10)
    now = generate(2026, 4, 10, 20)
    after = date(2026, 5, 2)
    late = [*prior[:-1], dict(prior[-1], available_at="2025-05-05T18:00:00Z")]
    assert filing_change([*late, *now], after, timing=True) == dict(
        assets=20, disclosed="2026-05-01", earlier=4, prior=35, period="Q1", profitability=0.4
    )
    assert filing_change([*late, *now], date(2026, 5, 1), timing=True) is None
    assert filing_change([*prior, *now], after) == pytest.approx((20, 0.4, 0.1, -np.log(2)))
    assert filing_change([*prior, *now], date(2026, 5, 1)) is None
    assert filing_change([*prior, *now[:-1]], after) is None
    assert filing_change([*prior, *now, now[0]], after) is None
    restated = [dict(r, available_at="2026-05-01T00:00:00Z", value=999) for r in prior]
    assert filing_change([*prior, *now, *restated], after) == pytest.approx(
        (20, 0.4, 0.1, -np.log(2))
    )
    assert filing_change([*prior, *now], date(2026, 10, 30)) is None
    assert filing_change([*prior, *[dict(r, fiscal_period="Q2") for r in now]], after) is None


def test_runtime_digest_required_before_import(monkeypatch, tmp_path):
    from hashlib import sha256
    from scripts.residual_study_worker import verify_archive

    path = tmp_path / "runtime.zip"
    path.write_bytes(b"original")
    monkeypatch.delenv("AE_RUNTIME_SHA256", raising=False)
    with pytest.raises(ValueError, match="AE_RUNTIME"):
        verify_archive(path, "AE_RUNTIME_SHA256")
    observed = sha256(path.read_bytes()).hexdigest()
    monkeypatch.setenv("AE_RUNTIME_SHA256", observed)
    assert verify_archive(path, "AE_RUNTIME_SHA256") == observed
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="AE_RUNTIME"):
        verify_archive(path, "AE_RUNTIME_SHA256")


def test_protocol_identity_and_exchange_overwrite_denial(tmp_path):
    from pathlib import Path
    import json
    from scripts.prepare_residual_study import prepare
    from scripts.residual_study_worker import PROTOCOL_PINS
    from src.research.research_protocol import protocol_sha256, validate_research_protocol

    existing = tmp_path / "runtime.zip"
    existing.write_bytes(b"previous")
    for name, pin in PROTOCOL_PINS.items():
        path = Path("configs/research_protocols") / (name + ".json")
        spec = validate_research_protocol(json.loads(path.read_bytes()))
        assert protocol_sha256(spec) == pin
        assert spec["maximum_trials"] == len(spec["candidate_factors"]) + spec["prior_trial_count"]
        with pytest.raises(FileExistsError):
            prepare(tmp_path, name)
    assert existing.read_bytes() == b"previous"
