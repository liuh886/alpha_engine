"""Governance automation for research entropy: lifecycle graph + archive guard."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts.check_ci_governance import (
    archive_reference_violations,
    build_inventory,
    classify,
    inspect_dead_modules,
    inspect_research_assets,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def policy_checkout(tmp_path: Path) -> Path:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci-governance.yml").read_text(encoding="utf-8"))
    checkout = next(step for step in workflow["jobs"]["policy"]["steps"]
                    if step.get("uses") == "actions/checkout@v6")["with"]
    assert checkout["fetch-depth"] == 1 and checkout["lfs"] is False
    assert checkout["sparse-checkout-cone-mode"] is True
    root = tmp_path / "policy-checkout"
    for relative in checkout["sparse-checkout"].splitlines():
        if relative.strip():
            shutil.copytree(ROOT / relative.strip(), root / relative.strip(),
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    # Cone mode retains all tracked root files, including future root lockfiles.
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode("utf-8")
    for relative in tracked.split("\0"):
        if relative and "/" not in relative and (ROOT / relative).is_file():
            shutil.copyfile(ROOT / relative, root / relative)
    assert not (root / "data").exists()
    return root


def _policy_report(root: Path, output: Path) -> tuple[int, bytes]:
    result = subprocess.run(
        [sys.executable, "scripts/check_ci_policy.py", "--policy", ".github/ci-policy.json",
         "--output", str(output), "--enforce"],
        cwd=root, capture_output=True, text=True, check=False,
    )
    assert output.is_file(), result.stdout + result.stderr
    return result.returncode, output.read_bytes()


def test_policy_checkout_preserves_complete_report(policy_checkout: Path, tmp_path: Path) -> None:
    full = _policy_report(ROOT, tmp_path / "full.json")
    sparse = _policy_report(policy_checkout, tmp_path / "sparse.json")
    assert full[0] == sparse[0] == 0
    assert full[1] == sparse[1]


@pytest.mark.parametrize("violation", ["root_package", "nested_legacy_action"])
def test_policy_checkout_keeps_failure_detection(
    policy_checkout: Path, tmp_path: Path, violation: str,
) -> None:
    if violation == "root_package":
        (policy_checkout / "package.json").write_text('{"name":"unexpected-owner"}', encoding="utf-8")
        expected = "package_manager is none but JavaScript package files exist"
    else:
        local = policy_checkout / ".github/actions/policy-fixture/action.yml"
        local.parent.mkdir(parents=True)
        local.write_text("runs:\n  using: composite\n  steps:\n    - uses: actions/checkout@v4\n", encoding="utf-8")
        workflow = policy_checkout / ".github/workflows/ci.yml"
        workflow.write_text(workflow.read_text(encoding="utf-8").replace(
            "uses: ./.github/actions/setup-python-uv", "uses: ./.github/actions/policy-fixture", 1), encoding="utf-8")
        expected = "critical workflow uses legacy action runtime: actions/checkout@v4"
    code, payload = _policy_report(policy_checkout, tmp_path / "failed.json")
    assert code == 1
    assert any(expected in item for item in json.loads(payload)["violations"])


@pytest.mark.parametrize(
    ("filename", "tier"),
    [
        ("ci-governance.yml", "tier_1_required_pr"),
        ("provider-refresh.yml", "tier_2_main_release"),
        ("deploy-diagnostic.yml", "tier_4_advisory"),
        ("model-data-bundle-ci.yml", "tier_3_research_evidence"),
    ],
)
def test_explicit_policy_owns_workflow_tiers(filename: str, tier: str) -> None:
    policy = {
        "required_pr_workflows": [".github/workflows/ci-governance.yml"],
        "release_workflows": [".github/workflows/provider-refresh.yml"],
        "advisory_workflows": [".github/workflows/deploy-diagnostic.yml"],
    }
    assert classify(filename, policy)[0] == tier


def test_classifier_reads_the_canonical_policy(tmp_path: Path, monkeypatch) -> None:
    policy = tmp_path / "ci-policy.json"
    policy.write_text(
        '{"required_pr_workflows": [".github/workflows/custom.yml"]}',
        encoding="utf-8",
    )
    monkeypatch.setattr("scripts.check_ci_governance.POLICY_PATH", policy)
    assert classify("custom.yml")[0] == "tier_1_required_pr"


def _tree(root: Path) -> None:
    (root / "configs" / "research_paradigms").mkdir(parents=True)
    (root / "configs" / "research_experiments").mkdir(parents=True)
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / "src").mkdir(parents=True)
    (root / "docs").mkdir(parents=True)
    paradigms = root / "configs" / "research_paradigms"
    (paradigms / "live_scheduled.yaml").write_text(
        "id: live_scheduled\n", encoding="utf-8"
    )
    (paradigms / "live_code.yaml").write_text("id: live_code\n", encoding="utf-8")
    (paradigms / "dead.yaml").write_text("id: dead\n", encoding="utf-8")
    (root / ".github" / "workflows" / "feed.yml").write_text(
        "on: {schedule: [{cron: '0 0 * * *'}]}\njobs: {x: {steps: [{run: 'x live_scheduled'}]}}\n",
        encoding="utf-8",
    )
    (root / "src" / "engine.py").write_text("SPEC = 'live_code'\n", encoding="utf-8")
    (root / "docs" / "notes.md").write_text("we once tried dead\n", encoding="utf-8")


def test_lifecycle_derivation_separates_life_from_history(tmp_path: Path) -> None:
    _tree(tmp_path)
    assets = inspect_research_assets(tmp_path)

    assert assets["paradigm_count"] == 3
    assert assets["lifecycles"]["live_scheduled"] == "scheduled"
    assert assets["lifecycles"]["live_code"] == "referenced_only"
    # docs mentions never count as life.
    assert assets["lifecycles"]["dead"] == "orphan_candidate"
    assert assets["orphan_candidates"] == ["dead"]


def test_self_mentions_do_not_confer_life(tmp_path: Path) -> None:
    _tree(tmp_path)
    lonely = tmp_path / "configs" / "research_paradigms" / "lonely.yaml"
    lonely.write_text("id: lonely\nnotes: lonely supersedes nothing\n", encoding="utf-8")

    assets = inspect_research_assets(tmp_path)

    assert assets["lifecycles"]["lonely"] == "orphan_candidate"


def test_paradigm_to_paradigm_notes_do_not_confer_life(tmp_path: Path) -> None:
    _tree(tmp_path)
    (tmp_path / "configs" / "research_paradigms" / "dead.yaml").write_text(
        "id: dead\nnotes: supersedes live_code\n", encoding="utf-8"
    )

    assets = inspect_research_assets(tmp_path)

    assert assets["lifecycles"]["dead"] == "orphan_candidate"


def test_archive_references_are_blocking_violations(tmp_path: Path) -> None:
    _tree(tmp_path)
    # NOTE: the marker is assembled dynamically so this test file itself does
    # not become a (fake) live caller of the archive it protects.
    marker = "configs/research_paradigms/" + "archive/old.yaml"
    (tmp_path / "src" / "sneaky.py").write_text(
        f"SPEC = '{marker}'\n", encoding="utf-8"
    )

    violations = archive_reference_violations(tmp_path)

    assert len(violations) == 1
    assert "sneaky.py" in violations[0]


def test_clean_tree_has_no_archive_violations(tmp_path: Path) -> None:
    _tree(tmp_path)

    assert archive_reference_violations(tmp_path) == []


def test_dead_module_inventory_flags_unreferenced(tmp_path: Path) -> None:
    _tree(tmp_path)
    research = tmp_path / "src" / "research"
    research.mkdir(parents=True, exist_ok=True)
    (research / "used_module.py").write_text("used_module\n", encoding="utf-8")
    (research / "dead_module.py").write_text("nothing here\n", encoding="utf-8")
    (tmp_path / "src" / "engine.py").write_text("import used_module\n", encoding="utf-8")

    dead = inspect_dead_modules(tmp_path)

    assert dead["unreferenced"] == ["dead_module"]
    assert dead["module_count"] == 2


def test_dead_module_docs_only_reference_is_not_life(tmp_path: Path) -> None:
    _tree(tmp_path)
    research = tmp_path / "src" / "research"
    research.mkdir(parents=True, exist_ok=True)
    (research / "lonely_module.py").write_text("pass\n", encoding="utf-8")
    (tmp_path / "docs" / "notes.md").write_text("we tried lonely_module\n", encoding="utf-8")

    dead = inspect_dead_modules(tmp_path)

    assert "lonely_module" in dead["unreferenced"]


def test_dangling_workflow_run_target_is_a_governance_violation(
    tmp_path: Path, monkeypatch
) -> None:
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    policy = tmp_path / ".github" / "ci-policy.json"
    policy.write_text(
        json.dumps({"required_pr_workflows": [], "release_workflows": [], "advisory_workflows": []}),
        encoding="utf-8",
    )
    (wf_dir / "consumer.yml").write_text(
        "name: Consumer\non:\n  workflow_run:\n    workflows: ['Retired Producer']\n    types: [completed]\njobs: {}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("scripts.check_ci_governance.WORKFLOW_ROOT", wf_dir)
    monkeypatch.setattr("scripts.check_ci_governance.POLICY_PATH", policy)

    _, violations = build_inventory()

    assert any("unknown workflow 'Retired Producer'" in item for item in violations)
