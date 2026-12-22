"""Pre-registration protocol validation for frozen research studies/batches."""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime, timezone
from typing import Any, Mapping

PROTOCOL_SCHEMA = "research_protocol_v1"
DIRECTIONS = {"positive", "negative", "two_sided"}
SAMPLE_CLASSIFICATIONS = {"retrospective", "untouched_holdout", "prospective"}
REQUIRED_FIELDS = (
    "schema_version",
    "hypothesis",
    "direction",
    "label",
    "tradable_time",
    "costs",
    "sample",
    "baselines",
    "trial_family",
    "holding_period_sessions",
    "primary_metric",
    "elimination_rule",
    "maximum_trials",
)


class ResearchProtocolError(ValueError):
    """The pre-registration protocol is incomplete or internally inconsistent."""


def _nonempty_str(value: object, field: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ResearchProtocolError(f"research_protocol.{field} is required")
    return text


def _iso_date(value: object, field: str) -> str:
    text = str(value or "").strip()
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise ResearchProtocolError(f"research_protocol.{field} must be YYYY-MM-DD") from exc
    if parsed.isoformat() != text:
        raise ResearchProtocolError(f"research_protocol.{field} must be canonical YYYY-MM-DD")
    return text


def _positive_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ResearchProtocolError(f"research_protocol.{field} must be a positive integer")
    return value


def _non_negative_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ResearchProtocolError(f"research_protocol.{field} must be a number")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ResearchProtocolError(f"research_protocol.{field} must be finite and >= 0")
    return number


def validate_research_protocol(protocol: Any) -> dict[str, Any]:
    """Validate and normalize one frozen pre-registration protocol."""

    if not isinstance(protocol, Mapping):
        raise ResearchProtocolError("research_protocol must be an object")
    raw = dict(protocol)
    missing = [field for field in REQUIRED_FIELDS if field not in raw]
    if missing:
        raise ResearchProtocolError(f"research_protocol missing fields: {missing}")
    if raw.get("schema_version") != PROTOCOL_SCHEMA:
        raise ResearchProtocolError(f"research_protocol schema_version must be {PROTOCOL_SCHEMA}")
    hypothesis = _nonempty_str(raw.get("hypothesis"), "hypothesis")
    direction = _nonempty_str(raw.get("direction"), "direction")
    if direction not in DIRECTIONS:
        raise ResearchProtocolError(f"research_protocol.direction must be one of {sorted(DIRECTIONS)}")
    label = raw.get("label")
    if isinstance(label, Mapping):
        label_value: Any = dict(label)
        if not str(label.get("definition") or "").strip():
            raise ResearchProtocolError("research_protocol.label.definition is required")
    elif isinstance(label, str) and label.strip():
        label_value = label.strip()
    else:
        raise ResearchProtocolError("research_protocol.label must be a non-empty string or object")
    tradable_time = _nonempty_str(raw.get("tradable_time"), "tradable_time")
    costs_raw = raw.get("costs")
    if not isinstance(costs_raw, Mapping):
        raise ResearchProtocolError("research_protocol.costs must be an object")
    base_cost = _non_negative_number(costs_raw.get("base_cost_bps"), "costs.base_cost_bps")
    multipliers = costs_raw.get("stress_multipliers", [1.0, 2.0, 3.0])
    if (
        not isinstance(multipliers, list)
        or not multipliers
        or any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            or float(value) <= 0
            for value in multipliers
        )
    ):
        raise ResearchProtocolError("research_protocol.costs.stress_multipliers must be positive numbers")
    sample_raw = raw.get("sample")
    if not isinstance(sample_raw, Mapping):
        raise ResearchProtocolError("research_protocol.sample must be an object")
    market = _nonempty_str(sample_raw.get("market"), "sample.market")
    pool_id = _nonempty_str(sample_raw.get("pool_id"), "sample.pool_id")
    start = _iso_date(sample_raw.get("start"), "sample.start")
    end = _iso_date(sample_raw.get("end"), "sample.end")
    cutoff = _iso_date(sample_raw.get("as_of_cutoff"), "sample.as_of_cutoff")
    if start > end or end > cutoff:
        raise ResearchProtocolError("research_protocol.sample dates must be chronological and <= cutoff")
    classification = _nonempty_str(sample_raw.get("classification"), "sample.classification")
    if classification not in SAMPLE_CLASSIFICATIONS:
        raise ResearchProtocolError(
            f"research_protocol.sample.classification must be one of {sorted(SAMPLE_CLASSIFICATIONS)}"
        )
    data_seen_before = bool(sample_raw.get("data_seen_before", classification == "retrospective"))
    if data_seen_before and classification != "retrospective":
        raise ResearchProtocolError(
            "research_protocol.sample.data_seen_before=true requires classification=retrospective"
        )
    holdout = None
    if classification == "untouched_holdout":
        holdout_raw = sample_raw.get("holdout")
        if not isinstance(holdout_raw, Mapping):
            raise ResearchProtocolError("untouched_holdout requires sample.holdout dates")
        holdout = {
            "start": _iso_date(holdout_raw.get("start"), "sample.holdout.start"),
            "end": _iso_date(holdout_raw.get("end"), "sample.holdout.end"),
        }
        if holdout["start"] > holdout["end"]:
            raise ResearchProtocolError("sample.holdout dates are invalid")
        # An untouched holdout may sit inside the declared sample window or be
        # a reserved future period after the search cutoff; straddling the
        # cutoff would mix observed and unseen data and is rejected.
        if holdout["start"] <= cutoff < holdout["end"]:
            raise ResearchProtocolError("sample.holdout must not straddle the search cutoff")
        if data_seen_before:
            raise ResearchProtocolError("untouched_holdout cannot have data_seen_before=true")
    baselines_raw = raw.get("baselines")
    if not isinstance(baselines_raw, list) or not baselines_raw:
        raise ResearchProtocolError("research_protocol.baselines must be a non-empty list")
    baselines: list[Any] = []
    for index, item in enumerate(baselines_raw):
        if isinstance(item, str) and item.strip():
            baselines.append(item.strip())
        elif isinstance(item, Mapping) and str(item.get("id") or "").strip():
            baselines.append(dict(item))
        else:
            raise ResearchProtocolError(f"research_protocol.baselines[{index}] is invalid")
    trial_family = _nonempty_str(raw.get("trial_family"), "trial_family")
    holding = _positive_int(raw.get("holding_period_sessions"), "holding_period_sessions")
    primary_metric = _nonempty_str(raw.get("primary_metric"), "primary_metric")
    elimination_rule = _nonempty_str(raw.get("elimination_rule"), "elimination_rule")
    maximum_trials = _positive_int(raw.get("maximum_trials"), "maximum_trials")
    screened = raw.get("screened_variants", [])
    if not isinstance(screened, list):
        raise ResearchProtocolError("research_protocol.screened_variants must be a list")
    preregistered_at = raw.get("preregistered_at_utc")
    if preregistered_at is not None:
        text = str(preregistered_at).strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ResearchProtocolError("preregistered_at_utc must be ISO timestamp") from exc
        if parsed.tzinfo is None:
            raise ResearchProtocolError("preregistered_at_utc must include timezone (Z or offset)")
    normalized = {
        "schema_version": PROTOCOL_SCHEMA,
        "hypothesis": hypothesis,
        "direction": direction,
        "label": label_value,
        "tradable_time": tradable_time,
        "costs": {
            **dict(costs_raw),
            "base_cost_bps": base_cost,
            "stress_multipliers": [float(value) for value in multipliers],
        },
        "sample": {
            **dict(sample_raw),
            "market": market,
            "pool_id": pool_id,
            "start": start,
            "end": end,
            "as_of_cutoff": cutoff,
            "classification": classification,
            "data_seen_before": data_seen_before,
            **({"holdout": holdout} if holdout is not None else {}),
        },
        "baselines": baselines,
        "trial_family": trial_family,
        "holding_period_sessions": holding,
        "primary_metric": primary_metric,
        "elimination_rule": elimination_rule,
        "maximum_trials": maximum_trials,
        "screened_variants": list(screened),
    }
    for key, value in raw.items():
        if key not in normalized and key not in {"preregistered_at_utc"}:
            normalized[key] = value
    if preregistered_at is not None:
        normalized["preregistered_at_utc"] = str(preregistered_at).strip()
    return normalized


def protocol_sha256(protocol: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        dict(protocol), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()
