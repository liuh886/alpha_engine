"""Test forecast risk ranking, separate from directional return screens and trading."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from statistics import fmean, stdev
from zipfile import ZipFile
import json
import math

import numpy as np
import pandas as pd

from scripts.residual_study_worker import checked, independent_ic, rank_pvalue
from src.research.cloud_exchange import verify
from src.research.factor_validation import _block_bootstrap_mean_ci
from src.research.research_protocol import protocol_sha256, validate_research_protocol

PIN = "2a4091b35ccee871aafe234e4336f766971b18b05c8aa860fb062bc48fe6a330"
FACTOR = "ohlcv.volatility.std_ret_20d"


def volatility(prices: np.ndarray) -> np.ndarray:
    """Use the API's 20 close returns, sample variance and no annualization."""
    checked(
        len(prices) in (6, 21) and np.isfinite(prices).all() and (prices > 0).all(),
        "Invalid close window",
    )
    v = np.std(prices[1:] / prices[:-1] - 1, ddof=1, axis=0)
    separate = [stdev(float(b) / float(a) - 1 for a, b in zip(col, col[1:])) for col in prices.T]
    checked(
        np.isfinite(v).all() and np.allclose(v, separate, rtol=1e-10, atol=1e-13),
        "Volatility arithmetic mismatch",
    )
    return v


def compare(x, y):
    ic = independent_ic(x.tolist(), y.tolist())
    if ic is not None:
        fast = float(pd.Series(x).rank().corr(pd.Series(y).rank()))
        checked(abs(ic - fast) < 1e-9, "Rank arithmetic mismatch")
    return ic


def window(panel: pd.DataFrame, t: int) -> dict:
    checked(t >= 20 and t + 21 < len(panel), "Immature window")
    # Select the cohort first. A missing label invalidates the entire comparison.
    history = panel.iloc[t - 20 : t + 1]
    eligible = history.notna().all()
    entry = dict(
        start=panel.index[t + 1],
        end=panel.index[t + 21],
        exclusions=eligible.index[~eligible].tolist(),
        n=int(eligible.sum()),
    )
    if entry["n"] < math.ceil(0.60 * len(eligible)):
        return dict(**entry, blocked="coverage")
    selection = history.loc[:, eligible].to_numpy()
    forecast = volatility(selection)
    short = volatility(selection[-6:])
    future = panel.iloc[t + 1 : t + 22].loc[:, eligible]
    unavailable = future.isna().any()
    if unavailable.any():
        return dict(
            **entry, blocked="incomplete_label", missing=unavailable.index[unavailable].tolist()
        )
    y = volatility(future.to_numpy())
    ic, baseline = compare(forecast, y), compare(short, y)
    if ic is None or baseline is None:
        return dict(**entry, blocked="undefined_correlation")
    q = math.ceil(len(y) / 5)
    symbols = np.array(future.columns)
    high = np.lexsort((symbols, -forecast))[:q]
    low = np.lexsort((symbols, forecast))[:q]
    checked(not set(high).intersection(low), "Ambiguous quintile boundary")
    return dict(
        **entry,
        ic=ic,
        short_ic=baseline,
        mae=float(np.mean(np.abs(y - forecast))),
        median_mae=float(np.mean(np.abs(y - np.median(forecast)))),
        high=float(y[high].mean()),
        low=float(y[low].mean()),
    )


def summarize(ledger, stats):
    valid = {k: v for k, v in ledger.items() if "blocked" not in v}
    if not valid:
        return dict(passed=False, scheduled=len(ledger), complete=0, blocked="no_complete_cohorts")
    avg = {
        k: fmean(v[k] for v in valid.values())
        for k in ("ic", "short_ic", "mae", "median_mae", "high", "low")
    }
    by_year = {
        yr: fmean(r["ic"] for d, r in valid.items() if d.startswith(yr))
        for yr in sorted({k[:4] for k in valid})
    }
    series = [r["ic"] for r in valid.values()]
    ci = _block_bootstrap_mean_ci(
        series,
        block_size=stats["bootstrap_block_size"],
        iterations=stats["bootstrap_iterations"],
        seed=stats["seed"],
    )
    adjusted_p = min(1.0, 2 * rank_pvalue(series, stats))
    checks = dict(
        enough=len(valid) >= 18,
        coverage=len(valid) >= 0.70 * len(ledger),
        rank=avg["ic"] > 0.20,
        lower=bool(ci and ci["ci_low"] > 0.10),
        multiplicity=adjusted_p < 0.05,
        stability=all(by_year.get(str(year), 0) > 0 for year in (2024, 2025, 2026)),
        error=avg["mae"] < avg["median_mae"],
        baseline=avg["ic"] > avg["short_ic"],
        spread=avg["high"] > avg["low"],
    )
    return dict(
        scheduled=len(ledger),
        complete=len(valid),
        mean=avg,
        by_year=by_year,
        ci=ci,
        adjusted_p=adjusted_p,
        checks=checks,
        passed=all(checks.values()),
    )


def study(path: Path, sample: dict, stats: dict) -> dict:
    manifest = verify(path)
    checked(
        manifest["market"] == sample["market"]
        and manifest["pool_id"] == sample["pool_id"]
        and manifest["data_cutoff"] == sample["as_of_cutoff"] == sample["end"],
        "Wrong source",
    )
    with ZipFile(path) as archive:
        source = "files/" + manifest["source_manifest_path"]
        spec = json.loads(archive.read(source))
        data = pd.read_csv(
            archive.open(source.rsplit("/", 1)[0] + "/candidates.csv"),
            dtype={"symbol": str, "time": str},
            float_precision="round_trip",
        )
    dates = spec["sessions"]
    symbols = sorted(spec["sectors"])
    checked(
        len(symbols) == (87 if sample["market"] == "us" else 130)
        and set(data.symbol) == set(symbols)
        and set(data.time) == set(dates)
        and dates == sorted(set(dates))
        and dates[0] == sample["start"]
        and dates[-1] == sample["end"]
        and data.is_eligible.dtype.kind == "b"
        and not data.duplicated(["time", "symbol"]).any(),
        "Invalid cohort or calendar",
    )
    good = (
        data.is_eligible
        & data.close.gt(0)
        & data.volume.gt(0)
        & np.isfinite(data.close)
        & np.isfinite(data.volume)
    )
    panel = (
        data[good]
        .pivot(index="time", columns="symbol", values="close")
        .reindex(index=dates, columns=symbols)
    )
    cutoff = "2024-01-01"
    ledger = {}
    for t in range(20, len(panel) - 21, 21):
        d = dates[t]
        if d < cutoff <= dates[t + 21]:
            ledger[d] = dict(blocked="boundary", end=dates[t + 21])
            continue
        ledger[d] = window(panel, t)
    test = {k: v for k, v in ledger.items() if k >= cutoff}
    context = [v["ic"] for k, v in ledger.items() if k < cutoff and "ic" in v]
    return dict(
        archive_sha256=sha256(path.read_bytes()).hexdigest(),
        revision=manifest["repo_revision"],
        source_manifest_sha256=manifest["source_manifest_sha256"],
        market=sample["market"],
        pool=sample["pool_id"],
        cutoff=sample["end"],
        reference_periods=len(context),
        reference_ic=fmean(context) if context else None,
        ledger=ledger,
        test=summarize(test, stats),
    )


def run(protocol: dict, inputs: dict[str, Path], target: Path) -> None:
    frozen = validate_research_protocol(protocol)
    checked(protocol_sha256(frozen) == PIN and set(inputs) == {"us", "cn"}, "Unknown risk protocol")
    checked(not target.exists(), "Verify the previous result")
    results = {
        spec["market"]: study(inputs[spec["market"]], spec, frozen["statistics"])
        for spec in (frozen["sample"], frozen["replication"])
    }
    receipt = dict(
        study_id=frozen["protocol_id"],
        factor_id=FACTOR,
        factor_version=frozen["factor_version"],
        protocol_sha256=PIN,
        classification="retrospective",
        research_only=True,
        trade_ready=False,
        independent_sample_verified=False,
        directional_alpha=False,
        historical_risk_screen_pass=all(r["test"]["passed"] for r in results.values()),
        auto_promotion_allowed=False,
        results=results,
    )
    with target.open("x", encoding="utf-8") as out:
        json.dump(receipt, out, sort_keys=True, allow_nan=False)
