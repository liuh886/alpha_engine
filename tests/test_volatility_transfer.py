"""Synthetic checks only. Historical risk studies run in the private Colab workspace."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from scripts.volatility_transfer import PIN, compare, summarize, volatility, window
from src.factors.ohlcv_results import _series_value
from src.research.research_protocol import validate_research_protocol, protocol_sha256

SPEC = Path("configs/research_protocols/volatility_persistence_20d_v1_20261227.json")


def example():
    prices = np.array([100 * (1.03 ** (i % 2)) for i in range(42)])[:, None]
    # Distinct magnitudes with the same order on each side of the gap.
    return pd.DataFrame(
        100 + (prices - 100) * np.arange(1, 11),
        index=pd.date_range("2023-12-10", periods=42).strftime("%Y-%m-%d"),
        columns=list("ABCDEFGHIJ"),
    )


def test_api_numeric_equivalence_and_ties():
    p = example().iloc[:21]
    x = volatility(p.to_numpy())
    for i, name in enumerate(p):
        assert x[i] == pytest.approx(_series_value("return_std", p[name].to_dict(), list(p.index)))
    assert compare(np.array([1, 2, 2, 3]), np.array([1, 3, 2, 4])) == pytest.approx(np.sqrt(0.9))
    assert compare(np.ones(4), np.arange(4)) is None
    with pytest.raises(ValueError):
        volatility(p.iloc[1:].to_numpy())


def test_signal_to_label_gap_and_incomplete_cohort():
    p = example()
    v = window(p, 20)
    assert v["n"] == 10 and v["ic"] == pytest.approx(1)
    assert v["start"] == p.index[21] and v["end"] == p.index[41]
    p.iloc[21:] *= 1.25
    scaled = window(p, 20)
    for key in ("ic", "short_ic", "mae", "median_mae", "high", "low"):
        assert scaled[key] == pytest.approx(v[key])
    with pytest.raises(ValueError):
        window(p.iloc[:-1], 20)
    p.iloc[36, 0] = np.nan
    failed = window(p, 20)
    assert (
        failed["n"] == 10 and failed["missing"] == ["A"] and failed["blocked"] == "incomplete_label"
    )
    assert "ic" not in failed
    p.iloc[1, 0] = np.nan
    assert window(p, 20)["exclusions"] == ["A"] and window(p, 20)["n"] == 9
    p.iloc[1, :5] = np.nan
    assert window(p, 20)["blocked"] == "coverage"


def test_risk_contract_and_small_samples():
    spec = validate_research_protocol(json.loads(SPEC.read_bytes()))
    assert protocol_sha256(spec) == PIN
    assert (
        spec["sample"]["classification"] == spec["replication"]["classification"] == "retrospective"
    )
    assert not summarize({}, spec["statistics"])["passed"]
    r = summarize({"2025-02-03": window(example(), 20)}, spec["statistics"])
    assert not r["passed"] and not r["checks"]["lower"]
