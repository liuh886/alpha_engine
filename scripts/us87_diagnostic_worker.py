"""Colab CPU worker for the frozen US87 retrospective diagnostic only."""

import hashlib
import json
from pathlib import Path
import sys
from zipfile import ZipFile

import pandas as pd


def windows(dates):
    for t in range(20, len(dates) - 21, 20):
        yield dates[t], dates[t + 1], dates[t + 21]


def run():
    archive = Path("/content/input.zip")
    sys.path.insert(0, str(archive))
    from src.research.factor_validation import evaluate_factor_validation

    with ZipFile(archive) as z:
        spec = json.loads(z.read("spec.json"))
        close, opens = (pd.read_csv(z.open(f"{f}.csv"), index_col=0) for f in ("close", "open"))
    protocol = spec["protocol"]
    if not (
        close.index.equals(opens.index)
        and close.index.is_unique
        and close.index.is_monotonic_increasing
        and close.index[-1] == spec["cutoff"] <= protocol["sample"]["end"]
        and close.columns.tolist() == opens.columns.tolist() == list(map(str, range(88)))
    ):
        raise ValueError("Invalid date or pool boundary")
    close = close.drop(columns="87")
    changes = close.pct_change(fill_method=None)
    vol = changes.rolling(20).std()
    mom = close.pct_change(20, fill_method=None)
    short = close.pct_change(10, fill_method=None)
    series = [mom / (vol + 1e-12), short / (changes.rolling(10).std() + 1e-12), mom, -vol]
    labels, missing, benchmark = {}, {}, {}
    for day, entry, exit_day in windows(close.index):
        future = opens.loc[exit_day] / opens.loc[entry] - 1
        eligible = vol.loc[day].notna()
        missing[day] = dict(
            no_history=eligible.index[~eligible].tolist(),
            no_label=eligible.index[eligible & future.loc[eligible.index].isna()].tolist(),
        )
        # Drop the entire affected period rather than re-rank on future availability.
        if missing[day]["no_label"] or pd.isna(future["87"]):
            continue
        labels[day] = future.drop("87").where(eligible).dropna().to_dict()
        benchmark[day] = future["87"]
    if not labels:
        raise ValueError("No complete windows")

    def panel(frame):
        return {
            d: {
                s: float(x) if pd.notna(x) else None
                for s, x in frame.loc[d].where(vol.loc[d].notna()).items()
            }
            for d in labels
        }

    results = {}
    for name, fid, frame in zip(
        protocol["screened_variants"], protocol["candidate_factors"], series, strict=True
    ):
        results[name] = evaluate_factor_validation(
            factor_id=fid,
            factor_values=panel(frame),
            forward_returns=labels,
            momentum_values=panel(mom),
            benchmark_returns=benchmark,
            cost_bps=protocol["costs"]["base_cost_bps"],
            raw_trial_count=protocol["maximum_trials"],
            effective_independent_trials=protocol["maximum_trials"],
        )
    report = dict(
        spec=spec,
        results=results,
        missing=missing,
        benchmark=benchmark,
        input_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
        research_only=True,
        trade_ready=False,
        classification="retrospective",
        pit_certified=False,
    )
    Path("/content/result.json").write_text(json.dumps(report, allow_nan=False))
    print("Completed retrospective windows", len(labels))


if __name__ == "__main__":
    run()
