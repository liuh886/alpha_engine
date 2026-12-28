"""Duration-matched SEC facts from a sealed research extract, never a live signal."""

from datetime import date, timedelta
from math import isfinite

FLOW = "NetCashProvidedByUsedInOperatingActivities"
INCOME = "NetIncomeLoss"
FIELDS = (FLOW, INCOME, "Assets")


def annual_cash(fields, signal):
    """Reject partial, ambiguous and amended years without reverting to older ones."""
    visible = []
    for field in FIELDS:
        for row in fields.get(field, []):
            if row["form"] not in ("10-K", "10-K/A"):
                continue
            filed = date.fromisoformat(row["filed"])
            if filed + timedelta(days=1) >= signal:
                continue
            end = date.fromisoformat(row["end"])
            if 0 <= (filed - end).days <= 120:
                visible.append((end, field, row))
    if not visible:
        return None, "no_visible_annual"
    latest = max(x[0] for x in visible)
    if (signal - latest).days > 485:
        return None, "stale"
    current = [(field, row) for end, field, row in visible if end == latest]
    if any(row["form"] != "10-K" for _, row in current):
        return None, "amended"
    docs = {(row.get("accn"), row["filed"]) for _, row in current}
    if len(docs) != 1 or not next(iter(docs))[0]:
        return None, "document"
    values = {}
    for field in FIELDS:
        matches = [r for k, r in current if k == field]
        if len(matches) != 1:
            return None, "missing_or_duplicate"
        row = matches[0]
        if row.get("val") is None or not isfinite(row["val"]):
            return None, "invalid_value"
        values[field] = row
    start = values[FLOW].get("start")
    if (
        not start
        or start != values[INCOME].get("start")
        or not 330 <= (latest - date.fromisoformat(start)).days <= 380
    ):
        return None, "duration"
    assets = values["Assets"]["val"]
    if assets <= 0:
        return None, "invalid_assets"
    income = values[INCOME]["val"]
    return dict(
        assets=assets, roa=income / assets, cash=(values[FLOW]["val"] - income) / assets
    ), None


def annual_records(events, names, signal, audit):
    annual = {name: annual_cash(events.get(name, {}), signal) for name in names}
    audit["annual_exclusions"] = {s: reason for s, (_, reason) in annual.items() if reason}
    return {s: record for s, (record, _) in annual.items() if record is not None}


def joint_features(history, statements):
    """Construct the nested model on the control's exact signal-time cohort."""
    import pandas as pd

    if not history.columns.equals(statements.index) or len(history) != 21:
        raise ValueError("Misaligned joint history")
    frame = pd.DataFrame(index=statements.index)
    for h in (5, 20):
        frame[f"r{h}"] = history.iloc[-1] / history.iloc[-1 - h] - 1
    frame["risk"] = history.pct_change(fill_method=None).iloc[1:].std(ddof=0)
    frame[["roa", "cash"]] = statements[["roa", "cash"]]
    ranked = frame[["roa", "cash", "risk"]].rank()
    centered = (ranked - (len(frame) + 1) / 2) / len(frame)
    for col in ("roa", "cash"):
        frame[f"{col}_risk"] = centered[col] * centered.risk
    return frame


def paired_increment(diagnostics, cfg):
    """Evaluate signed differences on matched dates, with no fallback to the control."""
    from statistics import fmean
    from scripts.residual_study_worker import checked, rank_pvalue
    from src.research.factor_validation import _block_bootstrap_mean_ci

    control, primary = cfg["candidate_factors"]
    left, right = diagnostics[control], diagnostics[primary]
    checked(
        primary == cfg["primary_model"] and left and left.keys() == right.keys(),
        "Unpaired controls",
    )
    stats = cfg["statistics"]
    fee = 2 * cfg["costs"]["base_cost_bps"] / 10000
    rows = {}
    for d in sorted(left):
        a, b = left[d], right[d]
        checked(
            all(
                a[k] == b[k]
                for k in ("ew", "benchmark", "mom_gross", "mom_turnover", "stress_valid")
            ),
            "Unmatched baseline",
        )
        gross = b["gross"] - a["gross"]
        rows[d] = dict(
            ic=b["ic"] - a["ic"],
            net=gross - fee * (b["turnover"] - a["turnover"]),
            clipped_ic=b["robust"] - a["robust"],
            stress=gross if a["stress_valid"] else None,
        )
    checks = {}
    summary = {}
    for key in ("ic", "net"):
        series = [row[key] for row in rows.values()]
        ci = _block_bootstrap_mean_ci(
            series,
            block_size=stats["bootstrap_block_size"],
            iterations=stats["bootstrap_iterations"],
            seed=stats["seed"],
        )
        p = rank_pvalue(series, stats)
        corrected = min(1.0, p * cfg["maximum_trials"])
        summary[key] = dict(interval=ci, p=p, bonferroni_p=corrected)
        checks[f"incremental_{key}"] = bool(ci and ci["ci_low"] > 0 and corrected < 0.05)
    common = [r["stress"] for r in rows.values() if r["stress"] is not None]
    summary.update(
        clipped_ic=fmean(r["clipped_ic"] for r in rows.values()),
        stress_n=len(common),
        stress_mean=fmean(common) if common else None,
    )
    checks["incremental_stress"] = (
        len(common) >= stats["minimum_stress_windows"] and summary["stress_mean"] > 0
    )
    checks["incremental_winsor"] = summary["clipped_ic"] > 0
    return dict(control=control, summary=summary, periods=rows), checks
