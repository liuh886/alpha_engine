"""Pre-registered two-market delay study. All fitting and settlement run in Colab."""

from __future__ import annotations

import json
from datetime import date
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pandas as pd

from scripts.residual_study_worker import (
    PROTOCOL_PINS,
    checked,
    evaluate,
    filing_change,
    load_asset,
    neutral_components,
    report_at,
    reports_from,
    screen,
)
from src.research.cloud_exchange import verify
from src.research.research_protocol import protocol_sha256, validate_research_protocol

PIN = "b6460ae916e42004524361310781a2911ac36cbc063af751b15ecf91952296ee"
VOLUME_PIN = "1e9fb2465fa42c2fd77a986db6115e4e1274c34bb30c97cb5f4e0da5a33d7511"
JOINT_PIN = "5003d38219d5e6a3fce8e513c354e90e4c2da929aed56849400ad8a19596596d"
CASH_PIN = "b81df9db500e813f8865d24fe9ac9d1784362d82f9edfa8d326903b8aee7e6ce"
STATE_PIN = "961db06eaa6a77557243f83c20b935657c1d02194910562c294a512e342b27e0"
PEER_PIN = "400ff45ab248a1c18546b48b1081d620b53a393a0be3807a462de248d54fb098"
TIMING_PIN = "fc41a12b9f719f511c2d1910358bb4a2811e8644e03d3cf9eb51f826986c0b1c"
ASYMMETRY_PIN = "0cabec7af71a32d465222c50152fcf48faee42d2d37437bf00b2fc5034d23273"
GAP_PIN = "f70cbdc38a45db4c1fca29908237ae69e987b67907354fa42757d36758b0bc3c"
TEST_START = "2023-01-01"


def peer_returns(returns, sectors):
    """An equal-weight leave-one-out peer with at least two other eligible names."""
    result = pd.DataFrame(np.nan, index=returns.index, columns=returns.columns)
    for _, members in sectors.loc[returns.columns].groupby(sectors).groups.items():
        if len(members) >= 3:
            group = returns.loc[:, members]
            result.loc[:, members] = group.rsub(group.sum(axis=1), axis=0) / (len(members) - 1)
    return result


def contributions(own, market, peer):
    """Estimate lag coefficients on 59 ordered pairs and apply the final close shock."""
    checked(own.shape == market.shape == peer.shape == (60,), "Expected 60 returns")
    shocks = np.column_stack((market, peer - market, own - peer))
    x = np.column_stack((np.ones(59), shocks[1:, :2], shocks[:-1]))
    y = (own - market)[1:]
    coef, _, rank, _ = np.linalg.lstsq(x, y, rcond=None)
    if rank != x.shape[1]:
        return None
    return coef[-3:] * (shocks[-1] - shocks[:-1].mean(axis=0))


class ExpandingRidge:
    """Hold features pending until their exit open is strictly behind the decision."""

    def __init__(self, width=3):
        self.pending = {}
        self.xx = np.eye(width)
        self.xy = np.zeros(width)
        self.n = 0
        self.last_exit = None
        self.excluded = {}

    def mature(self, opens):
        day = opens.index[-1]
        for exit_day in sorted(list(self.pending)):
            if exit_day >= day:
                break
            entry, names, x = self.pending.pop(exit_day)
            pair = opens.loc[[entry, exit_day], names].to_numpy()
            if not (np.isfinite(pair) & (pair > 0)).all():
                self.excluded[exit_day] = "incomplete_label"
                continue
            y = pd.Series(pair[1] / pair[0] - 1).rank().to_numpy()
            if y.std() <= 1e-10:
                self.excluded[exit_day] = "constant_label"
                continue
            y = (y - y.mean()) / y.std()
            self.xx += x.T @ x / len(y)
            self.xy += x.T @ y / len(y)
            self.n += 1
            self.last_exit = exit_day

    def queue(self, entry, exit_day, names, x):
        checked(exit_day not in self.pending and entry < exit_day, "Invalid window")
        self.pending[exit_day] = (entry, names, x.copy())

    def predict(self, x):
        checked(self.n >= 20, "Too few completed training windows")
        weights = np.linalg.solve(self.xx, self.xy)
        checked(np.isfinite(weights).all(), "Unusable ridge weights")
        return x @ weights, weights


def book_size(history, signal, market):
    if market == "us":
        prior = filing_change(history, signal)
        return prior[0] if prior else np.nan
    prior = report_at(history, signal)
    return prior[1] if prior else np.nan


def gap_reversal(closes, opens, volumes):
    """Count same-session reversals, with two marginal rates as controls."""
    checked(
        len(closes) == 21
        and closes.index.is_unique
        and closes.index.is_monotonic_increasing
        and closes.columns.is_unique
        and all(
            frame.index.equals(closes.index) and frame.columns.equals(closes.columns)
            for frame in (opens, volumes)
        ),
        "Misaligned gap history",
    )
    good = pd.concat(
        [((f > 0) & np.isfinite(f)).all() for f in (closes, opens, volumes)], axis=1
    ).all(axis=1)
    opening = opens.loc[:, good].iloc[1:]
    up = opening.gt(closes.loc[:, good].shift(1).iloc[1:])
    down = closes.loc[:, good].iloc[1:].lt(opening)
    margins = pd.DataFrame({"up_gap": up.mean(), "down_day": down.mean()})
    return (up & down).mean(), good, margins


def volume_surprise(history, volume):
    # Each volume baseline ends strictly before that day.
    checked(
        len(history) == 40
        and history.index.equals(volume.index)
        and history.columns.equals(volume.columns),
        "Misaligned 40-session history",
    )
    good = ((history > 0) & np.isfinite(history) & (volume > 0) & np.isfinite(volume)).all()
    v = volume.loc[:, good].astype(float)
    abnormal = np.log(v / v.shift(1).rolling(20).median()).tail(20)
    returns = history.loc[:, good].pct_change(fill_method=None).tail(20)
    variable = (returns.std() > 1e-12) & (abnormal.std() > 1e-12)
    scores = returns.loc[:, variable].corrwith(abnormal.loc[:, variable])
    return scores[np.isfinite(scores)], good


def market_asymmetry(history, volume, benchmark):
    """Fit a continuous two-slope response on the signal-time window only."""
    checked(
        len(history) == 61
        and history.index.equals(volume.index)
        and history.columns.equals(volume.columns)
        and history.index.equals(benchmark.index)
        and history.index.is_unique
        and history.index.is_monotonic_increasing,
        "Misaligned asymmetry window",
    )
    checked((np.isfinite(benchmark) & (benchmark > 0)).all(), "Invalid benchmark")
    good = ((history > 0) & np.isfinite(history) & (volume > 0) & np.isfinite(volume)).all()
    m = benchmark.pct_change(fill_method=None).iloc[1:].to_numpy()
    if min((m > 0).sum(), (m < 0).sum()) < 10:
        return None, good
    x = np.column_stack((np.ones(len(m)), m, np.abs(m)))
    if np.linalg.matrix_rank(x) != 3:
        return None, good
    r = history.loc[:, good].pct_change(fill_method=None).iloc[1:]
    vol = r.std(ddof=0)
    ids = vol.index[vol > 1e-12]
    coef = np.linalg.lstsq(x, r.loc[:, ids].to_numpy(), rcond=None)[0]
    frame = pd.DataFrame(dict(beta=coef[1], gamma=coef[2], vol=vol.loc[ids]), index=ids)
    frame["residual_sd"] = (r.loc[:, ids].to_numpy()[-20:] - x[-20:] @ coef).std(axis=0)
    return frame.loc[np.isfinite(frame).all(axis=1)], good


def state_scores(exposure, benchmark, audit):
    m = benchmark.pct_change(fill_method=None).iloc[1:].to_numpy()
    checked(len(m) == 60 and np.isfinite(m).all(), "Invalid state window")
    recent, prior = float(m[-20:].std()), float(m[:-20].std())
    expansion = recent > prior
    audit.update(state="expansion" if expansion else "other", recent_sd=recent, prior_sd=prior)
    sd = exposure.residual_sd
    return sd[sd > 1e-12] * (-1 if expansion else 1)


def state_summary(ledger, diagnostics):
    summary = {}
    for state in ("expansion", "other"):
        values = [row["ic"] for day, row in diagnostics.items() if ledger[day]["state"] == state]
        summary[state] = dict(n=len(values), mean_ic=float(np.mean(values)) if values else None)
    checked(sum(s["n"] for s in summary.values()) == len(diagnostics), "Unknown volatility state")
    return summary, all(s["n"] >= 20 and s["mean_ic"] > 0 for s in summary.values())


def peer_profit(history, benchmark, filings):
    """Estimate links before the disclosure window. Never count self as a sender."""
    checked(
        len(history) == 81
        and history.index.equals(benchmark.index)
        and history.index.is_monotonic_increasing
        and history.index.is_unique,
        "Invalid peer clock",
    )
    pre = history.iloc[:61]
    market = benchmark.iloc[:61].pct_change(fill_method=None).iloc[1:].to_numpy()
    design = np.column_stack([np.ones(60), market])
    checked(np.linalg.matrix_rank(design) == 2, "Degenerate market")
    returns = pre.pct_change(fill_method=None).iloc[1:].to_numpy()
    errors = returns - design @ np.linalg.lstsq(design, returns, rcond=None)[0]
    valid = errors.std(axis=0) > 1e-12
    ids = history.columns[valid]
    residual = pd.DataFrame(errors[:, valid], columns=ids)
    data = filings.loc[ids]
    recent = (data.disclosed > history.index[-21]) & (data.disclosed < history.index[-1])
    weights = residual.corr().clip(lower=0)
    weights = weights.mask(np.eye(len(ids), dtype=bool), 0.0).loc[:, recent]
    counts = (weights > 0).sum(axis=1)
    scores = (weights @ data.loc[recent, "profitability"].astype(float)) / weights.sum(
        axis=1
    ).where(counts >= 2)
    return scores.dropna(), dict(
        senders=data.index[recent].tolist(),
        insufficient_peers=ids[counts < 2].tolist(),
        constant_residual=history.columns[~valid].tolist(),
    )


class ControlledForecast:
    def __init__(self, sample, cfg):
        self.sample = sample
        self.column = cfg["primary_model"]
        self.caps = cfg["statistics"]["cap_outliers"]

    def __call__(self, audit, closes, opens, volumes, ref, sectors, events):
        d = closes.index[-1]
        checked(d < audit["entry"] < audit["exit"], "Invalid clock")
        if d < TEST_START:
            audit["blocked"] = "warmup"
            return None
        exposure = None
        timing = None
        margins = None
        conditional = self.column == "risk.state_residual_volatility"
        peer = self.column == "filing.peer_profitability"
        cash = self.column == "filing.annual_cash_backing"
        if cash or peer or self.column == "filing.earlier_yoy":
            window = 81 if peer else 21
            history = closes.tail(window)
            v = volumes.tail(window)
            good = ((history > 0) & np.isfinite(history) & (v > 0) & np.isfinite(v)).all()
            if cash:
                from scripts.annual_cash import annual_records

                rows = annual_records(events, good.index[good], date.fromisoformat(d), audit)
            else:
                rows = {
                    s: filing_change(events.get(s, []), date.fromisoformat(d), timing=True)
                    for s in good.index[good]
                }
            timing = pd.DataFrame.from_dict(
                {s: r for s, r in rows.items() if r is not None},
                orient="index",
                columns=["assets", "cash", "roa"]
                if cash
                else ["assets", "prior", "earlier", "period", "profitability", "disclosed"],
            )
            scores = (timing.cash if cash else timing.earlier).reindex(good.index[good])
        elif conditional or self.column == "exposure.market_asymmetry60":
            history = closes.tail(61)
            exposure, good = market_asymmetry(history, volumes.tail(61), ref.close.tail(61))
            if exposure is None:
                audit.update(
                    blocked="benchmark_support", missing={"history": good.index[~good].tolist()}
                )
                return None
            scores = (
                state_scores(exposure, ref.close.tail(61), audit) if conditional else exposure.gamma
            )
        elif self.column == "reversal.gap_up_down_day20":
            history = closes.tail(21)
            scores, good, margins = gap_reversal(history, opens.tail(21), volumes.tail(21))
        else:
            checked(self.column == "volume.return_surprise_corr20", "Unexpected controlled factor")
            history = closes.tail(40)
            scores, good = volume_surprise(history, volumes.tail(40))
        assets = (
            timing.assets.astype(float)
            if timing is not None
            else pd.Series(
                {
                    s: book_size(events.get(s, []), date.fromisoformat(d), self.sample["market"])
                    for s in scores.index
                },
                dtype=float,
            )
        )
        size = assets[np.isfinite(assets) & (assets > 0)]
        ids = size.index
        audit.update(
            n=len(ids),
            missing={
                "history": good.index[~good].tolist(),
                "constant_or_invalid": good.index[good].difference(scores.index).tolist(),
                "statement": scores.index.difference(ids).tolist(),
            },
        )
        if peer and len(ids):
            scores, audit["network"] = peer_profit(history.loc[:, ids], ref.close.tail(81), timing)
            ids = scores.index
            size = size.loc[ids]
            audit["n"] = len(ids)
        if len(ids) < self.sample["minimum_symbols"]:
            audit["blocked"] = "coverage"
            return None
        controls = pd.get_dummies(sectors.loc[ids], dtype=float)
        controls["book_size"] = np.log(size).rank(pct=True)
        for horizon in (5, 20):
            controls[str(horizon)] = (
                history.loc[d, ids] / history.iloc[-horizon - 1].loc[ids] - 1
            ).rank(pct=True)
        if margins is not None:
            controls = controls.join(margins.loc[ids].rank(pct=True))
        if cash:
            controls["roa"] = timing.loc[ids, "roa"].rank(pct=True)
        elif timing is not None:
            data = timing.loc[ids]
            controls = controls.join(
                pd.get_dummies(data.period, prefix="period", drop_first=True, dtype=float)
            )
            for field in ("prior", "profitability"):
                controls[field] = data[field].rank(pct=True)
        if exposure is not None:
            x = exposure.loc[ids]
            if conditional:
                controls["asymmetry"] = x.gamma.rank(pct=True)
            controls["linear_beta"] = x.beta.rank(pct=True)
            controls["volatility"] = x.vol.rank(pct=True)
            audit.update(
                median_up_slope=float((x.beta + x.gamma).median()),
                median_down_slope=float((x.beta - x.gamma).median()),
            )
        frame = scores.loc[ids].to_frame(self.column)
        panels = neutral_panels(frame, controls, self.caps, audit)
        if panels is None:
            return None
        return [pd.DataFrame(panel, index=ids, columns=[self.column]) for panel in panels]


class JointForecast:
    """Score both predeclared arms with a common set of matured labels."""

    def __init__(self, sample, cfg):
        self.sample = sample
        self.columns = cfg["candidate_factors"]
        self.caps = cfg["statistics"]["cap_outliers"]
        self.models = [ExpandingRidge(width) for width in (3, 7, 3, 7)]

    def __call__(self, audit, closes, opens, volumes, ref, sectors, events):
        from scripts.annual_cash import annual_records, joint_features

        d = closes.index[-1]
        checked(d == opens.index[-1] and d < audit["entry"] < audit["exit"], "Invalid joint clock")
        for ridge in self.models:
            ridge.mature(opens)
        base = self.models[0]
        checked(
            all(
                (m.n, m.last_exit, m.excluded) == (base.n, base.last_exit, base.excluded)
                for m in self.models
            ),
            "Nonmatching training dates",
        )
        checked(base.last_exit is None or base.last_exit < d, "Immature training label")
        audit.update(training_windows=base.n, train_through=base.last_exit)
        h, v = closes.tail(21), volumes.tail(21)
        checked(h.index.equals(v.index) and h.columns.equals(v.columns), "Misaligned market inputs")
        good = ((h > 0) & np.isfinite(h) & (v > 0) & np.isfinite(v)).all()
        records = annual_records(events, good.index[good], date.fromisoformat(d), audit)
        statements = pd.DataFrame.from_dict(
            records, orient="index", columns=["assets", "roa", "cash"]
        )
        ids = statements.index
        audit.update(
            n=len(ids),
            missing=dict(
                history=good.index[~good].tolist(), statement=list(audit["annual_exclusions"])
            ),
        )
        if len(ids) < self.sample["minimum_symbols"]:
            audit["blocked"] = "coverage"
            return None
        raw = joint_features(h.loc[:, ids], statements)
        controls = pd.get_dummies(sectors.loc[ids], dtype=float)
        controls["book_size"] = np.log(statements.assets).rank(pct=True)
        panels = neutral_panels(raw, controls, self.caps, audit)
        if panels is None:
            return None
        inputs = [arr for panel in panels for arr in (panel[:, :3], panel)]
        for model, x in zip(self.models, inputs, strict=True):
            model.queue(audit["entry"], audit["exit"], ids, x)
        if d < TEST_START or base.n < 20:
            audit["blocked"] = "warmup"
            return None
        predicted = []
        for model, x in zip(self.models, inputs, strict=True):
            signal, weights = model.predict(x)
            if signal.std() <= 1e-10:
                audit["blocked"] = "constant_prediction"
                return None
            predicted.append(signal)
            audit.setdefault("weights", []).append(weights.tolist())
        return [
            pd.DataFrame(np.column_stack(predicted[k : k + 2]), index=ids, columns=self.columns)
            for k in (0, 2)
        ]


def neutral_panels(frame, controls, caps, audit):
    lo, hi = caps
    clipped = frame.clip(frame.quantile(lo), frame.quantile(hi), axis=1)
    try:
        return [neutral_components(f, controls) for f in (frame, clipped)]
    except ValueError as exc:
        if str(exc) != "Degenerate residual factor":
            raise
        audit["blocked"] = "degenerate"
        return None


class DelayForecast:
    def __init__(self, sample, cfg):
        self.sample = sample
        self.columns = cfg["candidate_factors"]
        self.caps = cfg["statistics"]["cap_outliers"]
        self.models = [ExpandingRidge(), ExpandingRidge()]

    def __call__(self, audit, closes, opens, volumes, ref, sectors, events):
        d = closes.index[-1]
        for model in self.models:
            model.mature(opens)
        model = self.models[0]
        audit.update(training_windows=model.n, train_through=model.last_exit)
        checked(model.last_exit is None or model.last_exit < d, "Immature training label")
        history, volume = closes.tail(61), volumes.tail(61)
        checked(len(history) == 61 and d < audit["entry"] < audit["exit"], "Invalid clock")
        good = ((history > 0) & np.isfinite(history) & (volume > 0) & np.isfinite(volume)).all()
        r = history.loc[:, good].pct_change(fill_method=None).iloc[1:]
        m = ref.close.tail(61).pct_change(fill_method=None).iloc[1:].to_numpy()
        checked(np.isfinite(m).all(), "Missing reference series")
        peers = peer_returns(r, sectors)
        names = peers.columns[peers.notna().all()]
        raw = {}
        for name in names:
            z = contributions(r[name].to_numpy(), m, peers[name].to_numpy())
            if z is not None:
                raw[name] = z
        features = pd.DataFrame.from_dict(raw, orient="index", columns=self.columns[:3])
        available = pd.Series(
            {
                name: book_size(events.get(name, []), date.fromisoformat(d), self.sample["market"])
                for name in features.index
            },
            dtype=float,
        )
        size = available[np.isfinite(available) & (available > 0)]
        ids = size.index
        audit.update(
            n=len(ids),
            missing={
                "history": good.index[~good].tolist(),
                "peers": r.columns.difference(names).tolist(),
                "collinear": names.difference(features.index).tolist(),
                "statement": features.index.difference(ids).tolist(),
            },
        )
        if len(ids) < self.sample["minimum_symbols"]:
            audit["blocked"] = "coverage"
            return None
        controls = pd.get_dummies(sectors.loc[ids], dtype=float)
        controls["book_size"] = np.log(size).rank(pct=True)
        for horizon in (5, 20):
            returns = history.loc[d, ids] / history.iloc[-horizon - 1].loc[ids] - 1
            controls[str(horizon)] = returns.rank(pct=True)
        frame = features.loc[ids]
        panels = neutral_panels(frame, controls, self.caps, audit)
        if panels is None:
            return None
        for ridge, x in zip(self.models, panels):
            ridge.queue(audit["entry"], audit["exit"], ids, x)
        if d < TEST_START or model.n < 20:
            audit["blocked"] = "warmup"
            return None
        outputs = []
        for ridge, x in zip(self.models, panels):
            predicted, weights = ridge.predict(x)
            if not outputs:
                audit["weights"] = weights.tolist()
            if predicted.std() <= 1e-10:
                audit["blocked"] = "constant_prediction"
                return None
            outputs.append(
                pd.DataFrame(np.column_stack([x, predicted]), index=ids, columns=self.columns)
            )
        return outputs


def study(path, sample, protocol, *, cash_source=None):
    checked(sha256(path.read_bytes()).hexdigest() == sample["archive_sha256"], "Exchange changed")
    manifest = verify(path)
    market = sample["market"]
    checked(
        manifest["market"] == market
        and manifest["pool_id"] == sample["pool_id"]
        and manifest["data_cutoff"] == sample["end"] == sample["as_of_cutoff"],
        "Exchange identity",
    )
    with ZipFile(path) as archive:
        source = "files/" + manifest["source_manifest_path"]
        spec = json.loads(archive.read(source))
        checked(spec["protocol_sha256"] == PROTOCOL_PINS[manifest["study_id"]], "Source protocol")

        def read(role):
            return pd.read_csv(
                archive.open(source.rsplit("/", 1)[0] + "/" + role + ".csv"),
                dtype={"symbol": str, "time": str},
                float_precision="round_trip",
            )

        price = read("candidates")
        ref = read("reference").set_index("time").sort_index()
    dates = spec["sessions"]
    checked(
        dates == sorted(set(dates))
        and dates[0] == sample["start"]
        and dates[-1] == sample["end"]
        and set(price.time) == set(dates)
        and not price.duplicated(["time", "symbol"]).any()
        and price.is_eligible.dtype.kind == "b"
        and ref.is_eligible.dtype.kind == "b"
        and set(ref.symbol) == {sample["benchmark"]}
        and sample["benchmark"] not in spec["sectors"]
        and (
            (ref.close > 0) & np.isfinite(ref.close) & (ref.open > 0) & np.isfinite(ref.open)
        ).all(),
        "Invalid governed series",
    )
    if protocol_sha256(protocol) in {CASH_PIN, JOINT_PIN}:
        checked(cash_source is not None and market == "us", "Missing cash extract")
        docs = cash_source["documents"]
        checked(
            cash_source["mapping_sha256"] == sample["mapping_sha256"]
            and set(docs) == set(spec["sectors"]) - {"SBGSY"}
            and all(d["symbol"] == s for s, d in docs.items()),
            "Cash identity",
        )
        events = {s: d["fields"] for s, d in docs.items()}
    else:
        checked(cash_source is None, "Unexpected extract")
        asset = market + "_events"
        with load_asset(asset, spec["assets"][asset]) as src:
            events = reports_from(src, market)
    cfg = dict(
        protocol,
        sample=sample,
        costs={**protocol["costs"], "base_cost_bps": sample["base_cost_bps"]},
        eligibility={"minimum_symbols": sample["minimum_symbols"]},
    )
    spec["protocol"] = cfg
    predictor_class = {
        PIN: DelayForecast,
        VOLUME_PIN: ControlledForecast,
        GAP_PIN: ControlledForecast,
        ASYMMETRY_PIN: ControlledForecast,
        TIMING_PIN: ControlledForecast,
        PEER_PIN: ControlledForecast,
        STATE_PIN: ControlledForecast,
        CASH_PIN: ControlledForecast,
        JOINT_PIN: JointForecast,
    }
    predictor = predictor_class[protocol_sha256(protocol)](sample, cfg)
    panels, labels, mom, bench, ledger, diagnostics = screen(
        spec, price, ref, events, None, forecaster=predictor
    )
    checked(min(labels) >= TEST_START, "In-sample leakage")
    scheduled = sum(d >= TEST_START for d in ledger)
    coverage = len(labels) / scheduled
    pin = protocol_sha256(protocol)
    reserved = {STATE_PIN: 1, JOINT_PIN: 2, GAP_PIN: 1}.get(pin, 0)
    reports, family = evaluate(spec, panels, labels, mom, bench, diagnostics, reserved=reserved)
    if pin == JOINT_PIN:
        from scripts.annual_cash import paired_increment

        paired, checks = paired_increment(diagnostics, cfg)
        reports[paired["control"]]["checks"]["eligible_for_selection"] = False
        challenger = reports[cfg["primary_model"]]
        challenger["paired"] = paired
        challenger["checks"].update(checks)
    for key, result in reports.items():
        if pin == STATE_PIN:
            result["states"], result["checks"]["state_consistency"] = state_summary(
                ledger, diagnostics[key]
            )
        result["bonferroni_p"] = min(1.0, result["p"] * cfg["maximum_trials"])
        result["checks"]["bonferroni"] = result["bonferroni_p"] < 0.05
        result["checks"]["coverage"] = coverage >= 0.70
        result["screen_pass"] = all(result["checks"].values())
    return dict(
        market=market,
        pool=sample["pool_id"],
        cutoff=sample["end"],
        archive_sha256=sample["archive_sha256"],
        source_manifest_sha256=manifest["source_manifest_sha256"],
        revision=manifest["repo_revision"],
        scheduled=scheduled,
        complete=len(labels),
        training_exclusions=predictor.models[0].excluded
        if isinstance(predictor, (DelayForecast, JointForecast))
        else {},
        ledger=ledger,
        family=family,
        results=reports,
        diagnostics=diagnostics,
        primary_pass=reports[cfg["primary_model"]]["screen_pass"],
    )


def run(protocol: dict, inputs: dict[str, Path], target: Path, *, pin: str) -> None:
    """Use the pin bound by the packaged study, never a digest supplied by data."""
    frozen = validate_research_protocol(protocol)
    checked(protocol_sha256(frozen) == pin, "Protocol mismatch")
    keys = [k for k in ("sample", "replication") if k in frozen]
    expected = {frozen[k]["market"] for k in keys}
    if "cash_sha256" in frozen["sample"]:
        expected.add("cash")
    checked(set(inputs) == expected, "Protocol mismatch")
    checked(not target.exists(), "Verify the existing result first")
    cash_source = None
    if "cash" in expected:
        raw = inputs["cash"].read_bytes()
        checked(sha256(raw).hexdigest() == frozen["sample"]["cash_sha256"], "Cash extract mismatch")
        cash_source = json.loads(raw)
    results = {}
    for key in keys:
        sample = frozen[key]
        market = sample["market"]
        results[market] = study(inputs[market], sample, frozen, cash_source=cash_source)
        print("Study complete", market, flush=True)
    if cash_source is not None:
        results["us"]["cash_sha256"] = frozen["sample"]["cash_sha256"]
    receipt = dict(
        study_id=frozen["protocol_id"],
        protocol_sha256=pin,
        classification="retrospective",
        research_only=True,
        trade_ready=False,
        pit_certified=False,
        independent_sample_verified=False,
        auto_promotion_allowed=False,
        historical_model_pass=all(m["primary_pass"] for m in results.values()),
        results=results,
        pandas=pd.__version__,
        numpy=np.__version__,
    )
    with target.open("x", encoding="utf-8") as file:
        json.dump(receipt, file, sort_keys=True, allow_nan=False)
