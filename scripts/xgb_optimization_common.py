"""Shared development and frozen 2026H1 challenge for the US87 and CN130 runners."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

Row = dict[str, Any]


def _load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"expected JSON mapping: {path}")
    return payload


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def _development_candidates(run_dir: Path, score: Callable[[Row], None]) -> list[dict[str, Any]]:
    stability = _load_json(run_dir / "walk_forward_stability.json")
    manifest = _load_json(run_dir / "candidate_manifest.json")
    definitions = {
        str(item["name"]): item
        for item in manifest.get("candidates", [])
        if isinstance(item, dict) and item.get("model_family") == "xgb"
    }
    rows: list[dict[str, Any]] = []
    for raw in stability.get("candidates", []):
        if not isinstance(raw, dict):
            continue
        full_name = str(raw.get("candidate", ""))
        if not full_name.endswith("/xgb_rank_ndcg/original"):
            continue
        base_name = full_name.split("/", 1)[0]
        definition = definitions.get(base_name)
        if definition is None:
            continue
        row = dict(raw)
        row["base_name"] = base_name
        row["definition"] = definition
        score(row)
        rows.append(row)
    return sorted(rows, key=lambda item: float(item["selection_score"]), reverse=True)


def _freeze_spec(
    dev_spec: Path,
    *,
    definition: dict[str, Any],
    experiment_id: str,
    output_path: Path,
) -> Path:
    frozen = yaml.safe_load(dev_spec.read_text(encoding="utf-8"))
    if not isinstance(frozen, dict):
        raise ValueError("development spec must be a mapping")
    frozen["experiment_id"] = experiment_id
    frozen["factor_library"]["groups"] = [
        str(definition["feature_group"]["name"])
    ]
    calibration = dict(definition["calibration"])
    calibration.pop("name", None)
    frozen["candidate_grid"]["ranker"] = {
        "model_families": ["xgb"],
        "calibrations": [calibration],
    }
    frozen["candidate_grid"]["factor_baselines"] = []
    frozen["walk_forward"]["test_end"] = "2026-06-30"
    frozen["walk_forward"]["last_test_year"] = 2026
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(yaml.safe_dump(frozen, sort_keys=False), encoding="utf-8")
    return output_path


def _baseline_definition(spec: Path, name: str) -> dict[str, Any]:
    payload = yaml.safe_load(spec.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("baseline spec must be a mapping")
    calibration = dict(payload["candidate_grid"]["ranker"]["calibrations"][0])
    return {
        "name": name,
        "model_family": "xgb",
        "feature_group": {
            "name": str(payload["factor_library"]["groups"][0]),
        },
        "calibration": calibration,
    }


def _challenge_row(run_dir: Path, experiment_id: str) -> dict[str, Any]:
    window_path = run_dir / "windows" / f"{experiment_id}_2026H1.json"
    payload = _load_json(window_path)
    report = payload.get("comparison_report", {})
    candidates = report.get("candidates", []) if isinstance(report, dict) else []
    matches = [
        dict(item)
        for item in candidates
        if isinstance(item, dict)
        and item.get("candidate_kind") == "xgb_rank_ndcg"
        and item.get("orientation") == "original"
    ]
    if len(matches) != 1:
        raise ValueError(f"expected one original XGBoost challenge row: {window_path}")
    return matches[0]


def run_challenge(
    root: Path,
    *,
    provider_uri: Path,
    output_dir: Path,
    dev_spec: Path,
    baseline_spec: Path,
    baseline_name: str,
    validate: Callable[..., Row],
    score: Callable[[Row], None],
    decide: Callable[[Row, Row], str],
    decision_rules: Row,
) -> Row:
    root = root.resolve()
    output_dir = output_dir.resolve()
    dev_result = validate(
        root,
        spec_path=dev_spec,
        output_dir=output_dir / "development",
        provider_uri=provider_uri,
    )
    dev_run_dir = output_dir / "development" / dev_spec.stem
    candidates = _development_candidates(dev_run_dir, score)
    eligible = [item for item in candidates if item["eligible"]]
    if not eligible:
        payload = {
            "schema_version": "1.0",
            "status": "ranking_signal_unstable",
            "research_only": True,
            "trade_ready": False,
            "development_result": dev_result,
            "candidates": candidates,
        }
        _write_json(output_dir / "optimization_decision.json", payload)
        return payload

    selected = eligible[0]
    generated_dir = output_dir / "generated_specs"
    market = dev_spec.stem.split("_", 1)[0]
    selected_experiment = f"{market}_10d_xgb_optimization_challenge_v1"
    baseline_experiment = f"{market}_10d_xgb_baseline_challenge_v1"
    selected_spec = _freeze_spec(
        root / dev_spec,
        definition=dict(selected["definition"]),
        experiment_id=selected_experiment,
        output_path=generated_dir / f"{selected_experiment}.yaml",
    )
    frozen_baseline = _freeze_spec(
        root / dev_spec,
        definition=_baseline_definition(root / baseline_spec, baseline_name),
        experiment_id=baseline_experiment,
        output_path=generated_dir / f"{baseline_experiment}.yaml",
    )

    validate(
        root,
        spec_path=selected_spec,
        output_dir=output_dir / "challenge",
        provider_uri=provider_uri,
    )
    validate(
        root,
        spec_path=frozen_baseline,
        output_dir=output_dir / "challenge",
        provider_uri=provider_uri,
    )
    selected_challenge = _challenge_row(
        output_dir / "challenge" / selected_experiment,
        selected_experiment,
    )
    baseline_challenge = _challenge_row(
        output_dir / "challenge" / baseline_experiment,
        baseline_experiment,
    )
    decision = decide(selected_challenge, baseline_challenge)
    payload = {
        "schema_version": "1.0",
        "status": decision,
        "research_only": True,
        "trade_ready": False,
        "development_windows": ["2024H1", "2024H2", "2025H1", "2025H2"],
        "challenge_window": "2026H1",
        "attempted_development_variants": len(candidates),
        "selected_candidate": selected,
        "selected_challenge": selected_challenge,
        "baseline_challenge": baseline_challenge,
        "decision_rules": decision_rules,
    }
    _write_json(output_dir / "optimization_decision.json", payload)
    return payload


def challenge_cli(run: Callable[..., Row], default_output: Path, description: str | None) -> None:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--provider-uri", type=Path, required=True)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=default_output,
    )
    args = parser.parse_args()
    payload = run(
        args.root,
        provider_uri=args.provider_uri,
        output_dir=args.output_dir,
    )
    print(json.dumps(payload, indent=2, default=str))
