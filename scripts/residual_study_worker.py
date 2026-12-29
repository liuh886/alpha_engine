"""CPU-only retrospective CN130 and US87 replay. Run on Colab with a verified private exchange."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from functools import partial
from hashlib import sha256
from io import BytesIO
import json
from math import ceil, isfinite
import os
from pathlib import Path
from statistics import correlation, fmean
import sys
from typing import Callable, NamedTuple
from zipfile import ZipFile

import numpy as np
import pandas as pd

PROTOCOL_PINS = {
    "cn130_residual_quality_v1_20261227": "b328434f4ce71538e03c7545bc3a3d5f23c6e84b490fb3fb37ba2684b1fbb7cb",
    "us87_filing_changes_v1_20261227": "696bdb4067b742f1661ae8884aed8027f33ebb412c9f45b9b2044c39de189ce6",
}
CONTENT = Path("/content")
COLS = ["qlib_alpha158." + s for s in ("wvma20", "vsumd20", "cord5", "rsv5")]


def checked(value, message):
    if not value:
        raise ValueError(message)


def load_asset(key, asset):
    import requests

    release = asset["durable_release"]
    path = CONTENT / (key + "-verified.zip")
    if not path.exists():
        url = (
            "https://github.com/liuh886/alpha_engine/releases/download/"
            + release["tag"]
            + "/"
            + release["asset_name"]
        )
        with requests.get(url, timeout=(15, 100), stream=True) as response:
            checked(
                response.status_code == 200, f"Asset {key} unavailable, HTTP {response.status_code}"
            )
            with path.with_suffix(".part").open("wb") as out:
                for part in response.iter_content(1024**2):
                    out.write(part)
                    checked(out.tell() <= release["size_bytes"], "Excess source bytes")
        path.with_suffix(".part").replace(path)
    checked(
        path.stat().st_size == release["size_bytes"]
        and sha256(path.read_bytes()).hexdigest() == release["sha256"],
        "Bad release digest",
    )
    z = ZipFile(path)
    checked(
        len(z.namelist()) == len(set(z.namelist())) <= asset["max_member_count"]
        and sum(i.file_size for i in z.infolist()) <= asset["max_uncompressed_bytes"],
        "Invalid source archive",
    )
    for component in asset["component_manifests"]:
        checked(
            sha256(z.read(component["path"])).hexdigest() == component["sha256"],
            "Unbound component",
        )
    return z


def reports_from(z, market):
    manifest = json.loads(z.read("event_population_manifest.json"))
    grouped = defaultdict(list)
    path = "fundamentals/events.jsonl"
    payload = z.read(path)
    bound = next(f for f in manifest["files"] if f["path"] == path)
    checked(sha256(payload).hexdigest() == bound["sha256"], "Mismatched event history")
    for line in payload.splitlines():
        row = json.loads(line)
        checked(row["market"] == market, "Cross-market event")
        if market == "us":
            grouped[row["symbol"]].append(row)
            continue
        checked(row["currency"] == "CNY", "Invalid event identity")
        grouped[row["symbol"]].append(
            (
                date.fromisoformat(row["available_at"][:10]),
                date.fromisoformat(row["fiscal_period_end"]),
                row["source_document_id"],
                row["field"],
                row["value"],
            )
        )
    return grouped


def filing_change(events, day, *, timing=False):
    """Compare original US statements, excluding look-ahead restatements."""
    fields = {"total_assets", "net_income", "stockholders_equity"}
    known = [r for r in events if r["available_at"][:10] < day.isoformat()]
    if not known:
        return None
    period = max(r["fiscal_period_end"] for r in known)
    end = date.fromisoformat(period)
    if not 0 <= (day - end).days <= 180:
        return None
    docs = defaultdict(list)
    for r in known:
        age = (
            date.fromisoformat(r["available_at"][:10]) - date.fromisoformat(r["fiscal_period_end"])
        ).days
        if (
            r["field"] in fields
            and r["filing_type"] in ("10-Q", "10-K")
            and r["currency"] == r["unit"] == "USD"
            and 0 <= age <= 120
            and r["revision_sequence"] == 0
            and not r["is_derived"]
        ):
            docs[
                (
                    r["fiscal_period_end"],
                    r["filing_type"],
                    r["fiscal_period"],
                    r["source_document_id"],
                )
            ].append(r)
    current = [k for k in docs if k[0] == period]
    if len(current) != 1:
        return None
    doc = current[0]
    before = [
        k
        for k in docs
        if k[1:3] == doc[1:3] and 340 <= (end - date.fromisoformat(k[0])).days <= 390
    ]
    if len(before) != 1:
        return None
    statements = []
    for k in (doc, before[0]):
        rows = docs[k]
        if (
            len(rows) != 3
            or {r["field"] for r in rows} != fields
            or not all(r["value"] is not None and isfinite(r["value"]) for r in rows)
        ):
            return None
        values = {r["field"]: r["value"] for r in rows}
        assets = values["total_assets"]
        if assets <= 0:
            return None
        statements.append(
            (assets, values["net_income"] / assets, values["stockholders_equity"] / assets)
        )
    (a, profit, equity), (a0, profit0, equity0) = statements
    if timing:

        def lag(key):
            available = max(date.fromisoformat(r["available_at"][:10]) for r in docs[key])
            return (available - date.fromisoformat(key[0])).days

        prior = lag(before[0])
        return dict(
            assets=a,
            earlier=prior - lag(doc),
            disclosed=max(r["available_at"][:10] for r in docs[doc]),
            prior=prior,
            period=doc[2],
            profitability=(4 if doc[1] == "10-Q" else 1) * (profit - profit0),
        )
    return a, (4 if doc[1] == "10-Q" else 1) * (profit - profit0), equity - equity0, -np.log(a / a0)


def report_at(events, day):
    # Any visible disclosure of a newer fiscal period invalidates prior reports.
    seen = [e for e in events if e[0] < day and 0 <= (day - e[1]).days <= 180]
    if not seen:
        return None
    period = max(e[1] for e in seen)
    fields = ("stockholders_equity", "total_assets")
    rows = [e for e in seen if e[1] == period and e[3] in fields]
    if len(rows) != 2 or len({r[2] for r in rows}) != 1 or {r[3] for r in rows} != set(fields):
        return None
    values = {r[3]: r[4] for r in rows}
    if not all(v is not None and isfinite(v) for v in values.values()) or values[fields[1]] <= 0:
        return None
    return values[fields[0]], values[fields[1]]


def technical(z, names, signals, cutoff):
    manifest = json.loads(z.read("alpha158/factor_panel_manifest.json"))
    paths = {f"panels/{s}.csv.gz" for s in names}
    checked(
        paths == {p for p in manifest["files"] if p.startswith("panels/")}
        and manifest["last_date"] == cutoff
        and manifest["status"] == "ready"
        and manifest["factor_count"] == 158
        and manifest["ready_symbol_count"] == 130,
        "Panel boundary",
    )
    catalog = json.loads(z.read("alpha158/factor_catalog.json"))
    ids = {r["factor_id"] for r in catalog["factors"] if r["availability_lag_sessions"] == 0}
    checked(
        ids.issuperset(COLS)
        and sha256(z.read("alpha158/factor_catalog.json")).hexdigest()
        == manifest["catalog_sha256"],
        "Catalog mismatch",
    )
    frames = {}
    for s in names:
        path = f"panels/{s}.csv.gz"
        buf = z.read("alpha158/" + path)
        checked(sha256(buf).hexdigest() == manifest["files"][path], "Panel digest mismatch")
        frame = pd.read_csv(
            BytesIO(buf), compression="gzip", usecols=["date", *COLS], index_col="date"
        )
        frame.index = frame.index.astype(str).str[:10]
        checked(frame.index.is_unique and frame.index.max() <= cutoff, "Panel time mismatch")
        frames[s] = frame.reindex(signals)[COLS]
    return pd.concat(frames, names=["symbol", "date"]).swaplevel().sort_index()


def residuals(raw, sectors, assets, momentum):
    # Only signal-time information enters the regressions.
    controls = pd.get_dummies(sectors, dtype=float)
    controls["book_size"] = np.log(assets).rank(pct=True)
    controls["prior_return"] = momentum.rank(pct=True)
    e = neutral_components(raw, controls)
    return pd.DataFrame(np.column_stack([e, e.mean(axis=1)]), index=raw.index)


def neutral_components(raw, controls):
    """Standardized cross-sectional rank residuals on signal-time controls."""
    x = controls.to_numpy()
    y = raw.rank(pct=True).to_numpy()
    e = y - x @ np.linalg.lstsq(x, y, rcond=None)[0]
    checked((e.std(axis=0) > 1e-10).all(), "Degenerate residual factor")
    e = e / e.std(axis=0)
    checked(np.max(abs(x.T @ e)) < 1e-6, "Residual exposure mismatch")
    return e


def independent_ic(x, y):
    """Separate average-rank calculation without pandas/NumPy ranking."""
    if len(x) != len(y) or not all(isfinite(a) for a in [*x, *y]):
        raise ValueError("Bad rank inputs")

    def ranks(a):
        order = sorted(range(len(a)), key=a.__getitem__)
        result = [0.0] * len(a)
        i = 0
        while i < len(a):
            j = i + 1
            while j < len(a) and a[order[j]] == a[order[i]]:
                j += 1
            for idx in order[i:j]:
                result[idx] = (i + 1 + j) / 2
            i = j
        return result

    if len(set(x)) < 2 or len(set(y)) < 2:
        return None
    return correlation(ranks(x), ranks(y))


def rank_pvalue(series, stats):
    v = np.array(series)
    n = len(v)
    size = stats["bootstrap_block_size"]
    if n < size:
        return 1.0
    draws = stats["bootstrap_iterations"]
    starts = np.random.default_rng(stats["seed"]).integers(0, n - size + 1, (draws, ceil(n / size)))
    idx = (starts[:, :, None] + np.arange(size)).reshape(draws, -1)[:, :n]
    null_means = (v - v.mean())[idx].mean(axis=1)
    return float(1 + (null_means >= v.mean()).sum()) / (1 + draws)


def picks(scores):
    return sorted(scores, key=lambda s: (-scores[s], s))[: ceil(len(scores) / 5)]


def windows(n):
    return [(t, t + 1, t + 11) for t in range(60, n - 11, 10)]


def screen(spec, price, ref, events, tech, *, forecaster=None):
    cfg = spec["protocol"]
    days = spec["sessions"]
    sectors = pd.Series(spec["sectors"]).sort_index()
    names = sectors.index
    base = price.loc[price.is_eligible].set_index(["time", "symbol"])
    checked(
        set(price.symbol) == set(names)
        and len(names) == (130 if cfg["sample"]["market"] == "cn" else 87)
        and base.index.is_unique
        and ref.index.tolist() == days
        and ref.is_eligible.all(),
        "Price identity",
    )

    def field(name):
        return base[name].unstack().reindex(index=days, columns=names)

    c, o, v = map(field, ("close", "open", "volume"))
    good = ((c > 0) & (v > 0)).rolling(21).sum().eq(21)
    history = c / c.shift(20) - 1
    factors = cfg["candidate_factors"]
    panels = {key: {} for key in factors}
    diagnostics = {key: {} for key in factors}
    prior = {key: {} for key in [*factors, "mom"]}
    labels, momentum, bench, ledger = {}, {}, {}, {}

    def turnover(key, basket):
        w = dict.fromkeys(basket, 1 / len(basket))
        old = prior[key]
        prior[key] = w
        return 1.0 if not old else 1 - sum(min(w[s], old.get(s, 0)) for s in w)

    for t, i, j in windows(len(days)):
        d = days[t]
        if forecaster is not None:
            audit = ledger[d] = dict(entry=days[i], exit=days[j])
            predicted = forecaster(
                audit, c.loc[:d], o.loc[:d], v.loc[:d], ref.loc[:d], sectors, events
            )
            if predicted is None:
                checked("blocked" in audit, "Unexplained skipped signal")
                continue
            scores, capped = predicted
            eligible = scores.index
            checked(
                scores.columns.tolist() == capped.columns.tolist() == factors
                and eligible.equals(capped.index)
                and eligible.is_unique
                and eligible.isin(names).all()
                and len(eligible) >= cfg["eligibility"]["minimum_symbols"]
                and np.isfinite(scores).all().all()
                and np.isfinite(capped).all().all(),
                "Invalid forecast panel",
            )
            mom = history.loc[d, eligible]
        else:
            now = date.fromisoformat(d)
            if tech is not None:
                statements = [report_at(events.get(s, []), now) or (np.nan, np.nan) for s in names]
                balance = pd.DataFrame(statements, index=names, columns=["equity", "assets"])
                features = -tech.loc[d].reindex(names)
                features["equity_to_assets"] = balance.equity / balance.assets
            else:
                statements = [filing_change(events.get(s, []), now) or (np.nan,) * 4 for s in names]
                balance = pd.DataFrame(
                    statements,
                    index=names,
                    columns=["assets", "change_roa", "change_equity", "discipline"],
                )
                features = balance.drop(columns="assets")
            reasons = {
                "history": names[~good.loc[d]].tolist(),
                "statement": balance.index[balance.assets.isna()].tolist(),
                "technical": features.index[~np.isfinite(features[COLS]).all(axis=1)].tolist()
                if tech is not None
                else [],
            }
            eligible = names[good.loc[d] & np.isfinite(features).all(axis=1)]
            audit = ledger[d] = dict(entry=days[i], exit=days[j], n=len(eligible), missing=reasons)
            if len(eligible) < cfg["eligibility"]["minimum_symbols"]:
                audit["blocked"] = "coverage"
                continue
            assets = balance.assets.loc[eligible]
            mom = history.loc[d, eligible]
            raw = features.loc[eligible]

            def orthogonal(frame):
                result = residuals(frame, sectors.loc[eligible], assets, mom)
                result.columns = factors
                return result

            scores = orthogonal(raw)
            lo, hi = cfg["statistics"]["cap_outliers"]
            capped = orthogonal(raw.clip(raw.quantile(lo), raw.quantile(hi), axis=1))
        baskets = {key: picks(scores[key].to_dict()) for key in factors}
        baskets["mom"] = picks(mom.to_dict())
        # Freeze all portfolios and their comparator before accessing any label.
        buy, sell = o.iloc[i].loc[eligible], o.iloc[j].loc[eligible]
        missing = ~np.isfinite(buy) | ~np.isfinite(sell) | (buy <= 0) | (sell <= 0)
        audit["missing_forward"] = eligible[missing].tolist()
        ref_open = ref.open.iloc[[i, j]]
        if missing.any() or not (np.isfinite(ref_open) & (ref_open > 0)).all():
            audit["blocked"] = "missing_open"
            continue
        forward = sell / buy - 1
        labels[d] = forward.to_dict()
        benchmark = bench[d] = float(ref_open.iloc[1] / ref_open.iloc[0] - 1)
        momentum[d] = mom.to_dict()
        ew = fmean(labels[d].values())
        gap = set()
        for h in (i, j):
            change = (o.iloc[h] / c.iloc[h - 1] - 1).abs()
            gap.update(names[~(change.lt(0.048) & v.iloc[h].gt(0))])
        audit["execution_flags"] = sorted(gap.intersection(eligible))
        affected = gap.intersection(set().union(*baskets.values()))
        audit["flagged_selections"] = sorted(affected)
        mom_cost = turnover("mom", baskets["mom"])
        mom_gross = fmean(labels[d][s] for s in baskets["mom"])
        for key in factors:
            series = panels[key][d] = scores[key].to_dict()
            chosen = baskets[key]
            gross = fmean((float(sell[s]) - float(buy[s])) / float(buy[s]) for s in chosen)
            ic = independent_ic(list(series.values()), list(labels[d].values()))
            robust = independent_ic(capped[key].tolist(), list(labels[d].values()))
            checked(ic is not None and robust is not None, "Undefined rank IC")
            diagnostics[key][d] = dict(
                ic=ic,
                robust=robust,
                gross=gross,
                ew=ew,
                benchmark=benchmark,
                turnover=turnover(key, chosen),
                mom_gross=mom_gross,
                mom_turnover=mom_cost,
                stress_valid=not affected,
            )
    checked(bool(labels), "No usable dates")
    return panels, labels, momentum, bench, ledger, diagnostics


def padded_family(observed, cfg, *, reserved=0):
    # Other markets are neither pooled nor credited with small p-values.
    values = list(observed) + [1.0] * (cfg["prior_trial_count"] + reserved)
    checked(len(values) == cfg["maximum_trials"], "Trial count mismatch")
    return values


def evaluate(spec, panels, labels, momentum, bench, diagnostics, *, reserved=0):
    from src.research.factor_validation import (
        evaluate_factor_validation,
        deflated_sharpe_ratio,
        benjamini_hochberg,
    )

    cfg = spec["protocol"]
    stats = cfg["statistics"]
    trials = cfg["maximum_trials"]
    family = [rank_pvalue([r["ic"] for r in data.values()], stats) for data in diagnostics.values()]
    family = padded_family(family, cfg, reserved=reserved)
    adjusted = benjamini_hochberg(family)
    reports = {}
    for n, (key, panel) in enumerate(panels.items()):
        audit = diagnostics[key]
        report = evaluate_factor_validation(
            factor_id=key,
            factor_values=panel,
            forward_returns=labels,
            momentum_values=momentum,
            benchmark_returns=bench,
            sectors=spec["sectors"],
            bootstrap_iterations=stats["bootstrap_iterations"],
            bootstrap_block_size=stats["bootstrap_block_size"],
            seed=stats["seed"],
            cost_bps=cfg["costs"]["base_cost_bps"],
            raw_trial_count=trials,
            effective_independent_trials=trials,
            minimum_ic_periods=stats["minimum_windows"],
        )
        daily = list(audit.values())
        ranks = report["rank_ic"]
        checked(
            len(ranks["periods"]) == len(daily)
            and all(abs(r["rank_ic"] - audit[r["date"]]["ic"]) < 1e-9 for r in ranks["periods"]),
            "Rank verification failed",
        )
        for stress in report["portfolio"]["cost_stress"]:
            fee = stress["cost_bps"] / 10000
            net = [r["gross"] - fee * r["turnover"] for r in daily]
            mom = [r["mom_gross"] - fee * r["mom_turnover"] for r in daily]
            checked(
                abs(fmean(net) - stress["mean_net_per_period"]) < 1e-9
                and abs(fmean(net) - fmean(mom) - stress["mean_net_increment_vs_simple_momentum"])
                < 1e-9
                and abs(
                    fmean(net)
                    - fmean(r["ew"] for r in daily)
                    - stress["mean_net_increment_vs_ew_pool"]
                )
                < 1e-9,
                "Independent return/turnover check failed",
            )
        cost = cfg["costs"]["base_cost_bps"] / 10000
        excess = [r["gross"] - r["turnover"] * cost - r["ew"] for r in daily]
        dsr = deflated_sharpe_ratio(
            excess, raw_trial_count=trials, effective_independent_trials=trials
        )
        robust = fmean(r["robust"] for r in daily)
        conservative = [r["gross"] - 2 * cost - r["ew"] for r in daily if r["stress_valid"]]
        pos = [y for y, v in ranks["by_year"].items() if v["mean"] > 0]
        ci = report["uncertainty"]["block_bootstrap"]["mean_rank_ic"]
        stress = report["portfolio"]["cost_stress"][1]
        tests = {
            "windows": len(daily) >= stats["minimum_windows"],
            "bootstrap": bool(ci and ci["ci_low"] > stats["minimum_ic"]),
            "fdr": adjusted["q_values"][n] < stats["maximum_fdr"],
            "excess_dsr": dsr.get("dsr") is not None and dsr["dsr"] >= stats["minimum_dsr"],
            "consistent_years": len(pos) >= stats["minimum_positive_years"] and "2026" in pos,
            "net_ew": stress["mean_net_increment_vs_ew_pool"] > 0,
            "net_momentum": stress["mean_net_increment_vs_simple_momentum"] > 0,
            "full_turnover": len(conservative) >= stats["minimum_stress_windows"]
            and fmean(conservative) > 0,
            "winsor": robust > 0,
        }
        reports[key] = dict(
            validation=report,
            checks=tests,
            screen_pass=all(tests.values()),
            independent_arithmetic_verified=True,
            independent_sample_verified=False,
            p=family[n],
            q=adjusted["q_values"][n],
            excess_dsr=dsr,
            stress_windows=len(conservative),
            full_turnover_mean=fmean(conservative) if conservative else None,
            winsorized_ic=robust,
            net_vs_reference=fmean(
                r["gross"] - r["benchmark"] - cost * r["turnover"] for r in daily
            ),
        )
    return reports, adjusted


def verify_archive(path: Path, variable: str) -> str:
    """The independently supplied digest must match before importing cloud code."""
    digest = sha256(path.read_bytes()).hexdigest()
    checked(os.environ.get(variable) == digest, f"Missing or mismatched {variable}")
    return digest


class PairedStudy(NamedTuple):
    """One pinned entry used both to package and to execute an existing study."""

    key: str
    protocol_id: str
    pin: str
    transfer: Callable

    @property
    def path(self):
        return Path("configs/research_protocols") / (self.protocol_id + ".json")

    @property
    def result(self):
        return "volatility.json" if self.key == "risk" else self.key + "-results.json"

    def validate(self, raw):
        from src.research.research_protocol import validate_research_protocol, protocol_sha256

        cfg = validate_research_protocol(json.loads(raw))
        checked(
            cfg["protocol_id"] == self.protocol_id and protocol_sha256(cfg) == self.pin,
            f"{self.key.title()} protocol mismatch",
        )
        return cfg


def paired_studies():
    # Imports are lazy: the standalone Colab worker must verify runtime.zip first.
    from scripts import delay_transfer as dt, volatility_transfer as risk

    def directional(key, protocol_id, pin):
        return PairedStudy(key, protocol_id, pin, partial(dt.run, pin=pin))

    return {
        "volatility_transfer": PairedStudy(
            "risk", "volatility_persistence_20d_v1_20261227", risk.PIN, risk.run
        ),
        "delay_transfer": directional("delay", "cross_sectional_delay_v1_20261228", dt.PIN),
        "volume_surprise": directional("volume", "volume_surprise_v1_20261228", dt.VOLUME_PIN),
        "market_asymmetry": directional(
            "asymmetry", "market_asymmetry_v1_20261228", dt.ASYMMETRY_PIN
        ),
        "filing_timeliness": directional("timing", "filing_timeliness_v1_20261228", dt.TIMING_PIN),
        "peer_profit": directional("peer", "peer_profit_v1_20261228", dt.PEER_PIN),
        "volatility_state": directional("state", "volatility_state_v1_20261228", dt.STATE_PIN),
        "joint_cash": directional("joint", "joint_cash_v1_20261229", dt.JOINT_PIN),
        "annual_cash": directional("cash", "annual_cash_v1_20261228", dt.CASH_PIN),
        "gap_reversal": directional("gap", "gap_reversal_v1_20261229", dt.GAP_PIN),
    }


def run_paired(mode, runtime):
    selected = paired_studies().get(mode)
    checked(selected is not None, "Unknown study")
    target = CONTENT / selected.result
    checked(not target.exists(), "Existing result: download and verify it instead")
    filename = selected.key + "_protocol.json"
    with ZipFile(runtime) as z:
        checked(z.namelist().count(filename) == 1, "Missing or ambiguous protocol")
        cfg = selected.validate(z.read(filename))
    archives = {
        cfg[k]["market"]: CONTENT / (cfg[k]["market"] + ".zip")
        for k in ("sample", "replication")
        if k in cfg
    }
    if "cash_sha256" in cfg["sample"]:
        archives["cash"] = CONTENT / "cash.json"
    for key, path in archives.items():
        verify_archive(path, f"AE_{key.upper()}_SHA256")
    selected.transfer(cfg, archives, target)
    print(mode, sha256(target.read_bytes()).hexdigest())


def run():
    import time

    start = time.monotonic()
    runtime = CONTENT / "runtime.zip"
    verify_archive(runtime, "AE_RUNTIME_SHA256")
    sys.path.insert(0, str(runtime))
    from src.research.cloud_exchange import verify

    mode = os.environ.get("AE_STUDY", "residual")
    if mode != "residual":
        run_paired(mode, runtime)
        return

    archive = CONTENT / "input.zip"
    verify_archive(archive, "AE_INPUT_SHA256")
    target = CONTENT / "result.json"
    checked(not target.exists(), "Existing result: download and verify it instead")
    manifest = verify(archive)
    with ZipFile(archive) as z:
        source = "files/" + manifest["source_manifest_path"]
        spec = json.loads(z.read(source))

        def rows(name):
            return pd.read_csv(
                z.open(source.rsplit("/", 1)[0] + "/" + name + ".csv"),
                dtype={"symbol": str, "time": str},
            )

        price = rows("candidates")
        ref = rows("reference").set_index("time").sort_index()
    checked(
        sha256(runtime.read_bytes()).hexdigest() == spec["runtime_sha256"], "Runtime hash mismatch"
    )
    checked(
        manifest["study_id"] == spec["protocol"]["protocol_id"]
        and manifest["data_cutoff"] == spec["sessions"][-1] == spec["protocol"]["sample"]["end"]
        and spec["protocol_sha256"] == PROTOCOL_PINS[manifest["study_id"]]
        and sha256(
            json.dumps(
                spec["protocol"], sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode()
        ).hexdigest()
        == spec["protocol_sha256"],
        "Protocol mismatch",
    )
    market = spec["protocol"]["sample"]["market"]
    benchmark = spec["protocol"]["baselines"][-1]
    checked(set(ref.symbol) == {benchmark} and benchmark not in spec["sectors"], "Role mismatch")
    signals = [spec["sessions"][t] for t, _, _ in windows(len(spec["sessions"]))]
    key = market + "_events"
    with load_asset(key, spec["assets"][key]) as z:
        events = reports_from(z, market)
    tech = None
    if market == "cn":
        with load_asset("cn_alpha158", spec["assets"]["cn_alpha158"]) as z:
            tech = technical(z, sorted(spec["sectors"]), signals, manifest["data_cutoff"])
    print("Input identities and governed assets checked", len(signals))
    panels, labels, momentum, bench, ledger, diagnostics = screen(spec, price, ref, events, tech)
    reports, family = evaluate(spec, panels, labels, momentum, bench, diagnostics)
    result = dict(
        study_id=manifest["study_id"],
        revision=manifest["repo_revision"],
        input_sha256=sha256(archive.read_bytes()).hexdigest(),
        protocol_sha256=spec["protocol_sha256"],
        results=reports,
        diagnostics=diagnostics,
        family=family,
        ledger=ledger,
        research_only=True,
        trade_ready=False,
        pit_certified=False,
        classification="retrospective",
        auto_promotion_allowed=False,
        elapsed_seconds=round(time.monotonic() - start, 2),
        versions={
            "python": sys.version.split()[0],
            "numpy": np.__version__,
            "pandas": pd.__version__,
        },
    )
    payload = json.dumps(result, allow_nan=False, sort_keys=True).encode()
    with target.open("xb") as dest:
        dest.write(payload)
    print("Retrospective only", len(labels), "windows", len(reports), "trials")
    print(sha256(payload).hexdigest())


if __name__ == "__main__":
    run()
