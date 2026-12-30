from __future__ import annotations

from pathlib import Path

import yaml


WORKFLOW = Path(".github/workflows/formal-backtest-refresh.yml")
CI_WORKFLOW = Path(".github/workflows/formal-backtest-refresh-ci.yml")


def test_release_uses_workflow_dispatch_authority_and_verified_candidate_head() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    block = text.split(
        "      - name: Wait for candidate checks, merge reviewed refresh, and verify Pages",
        1,
    )[1].split("      - name: Upsert refresh operating status", 1)[0]
    assert "GH_TOKEN: ${{ github.token }}" in block.split("        run:", 1)[0]
    assert 'gh run watch "$validation_run"' in block
    assert 'test "$validation_conclusion" = "success"' in block
    assert '--match-head-commit "$CANDIDATE_SHA"' in block


def test_heavy_formal_refresh_does_not_trigger_from_its_own_outputs() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    forbidden_push_paths = (
        '      - "data/research/formal_backtests/**"',
        '      - "data/research/formal_model_runs/**"',
        '      - "data/research/model_runs/**"',
        '      - "data/research/market_evidence/**"',
        '      - "data/research/model_data_bundle_v1/**"',
        '      - "data/research/strategy_signal_ledgers/**"',
        '      - "qlib-dashboard/scripts/**"',
        '      - "qlib-dashboard/src/**"',
        '      - "qlib-dashboard/package.json"',
        '      - "qlib-dashboard/package-lock.json"',
    )
    for path in forbidden_push_paths:
        assert path not in text, f"heavy formal refresh recursively watches {path}"


def test_heavy_formal_refresh_excludes_independent_event_population_workstream() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    exclusions = (
        (
            '      - "configs/data/**"',
            '      - "!configs/data/selected_pool_event_population_v1.yaml"',
        ),
        (
            '      - "src/data/**"',
            '      - "!src/data/selected_pool_event_population.py"',
        ),
        ('      - "src/data/**"', '      - "!src/data/fundamentals/**"'),
        ('      - "src/data/**"', '      - "!src/data/corporate_actions/**"'),
        (
            '      - "scripts/data/**"',
            '      - "!scripts/data/populate_selected_pool_events.py"',
        ),
    )
    for broad_path, exclusion in exclusions:
        assert broad_path in text
        assert exclusion in text
        assert text.index(broad_path) < text.index(exclusion), (
            f"GitHub path exclusion must follow its positive pattern: {exclusion}"
        )


def test_formal_candidate_ci_excludes_independent_event_population_workstream() -> None:
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    exclusions = (
        '      - "!src/data/selected_pool_event_population.py"',
        '      - "!src/data/fundamentals/**"',
        '      - "!src/data/corporate_actions/**"',
        '      - "!scripts/data/populate_selected_pool_events.py"',
    )
    for exclusion in exclusions:
        assert exclusion in text
        broad_path = (
            '      - "scripts/data/**"'
            if exclusion.startswith('      - "!scripts/')
            else '      - "src/data/**"'
        )
        assert text.index(broad_path) < text.index(exclusion), (
            f"GitHub path exclusion must follow its positive pattern: {exclusion}"
        )


def test_heavy_formal_refresh_keeps_source_and_release_gates() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    required = (
        '  schedule:',
        '  workflow_dispatch:',
        '      - "configs/models/**"',
        '      - "configs/strategies/registry.json"',
        '      - "src/governance/**"',
        '      - "configs/factor_libraries/ohlcv.yaml"',
        '      - "scripts/run_formal_refresh_transaction.py"',
        '      - "scripts/run_formal_strategy_refresh.py"',
        '      - "scripts/build_us_x1_3_preview.py"',
        '      - "tests/test_us_x1_3_preview_publication.py"',
        '      - "tests/test_strategy_runtime_capabilities.py"',
        '      - name: Atomically fan in active preview results',
        '      - name: Wait for candidate checks, merge reviewed refresh, and verify Pages',
        '      - name: Upsert refresh operating status',
    )
    for token in required:
        assert token in text, f"formal refresh lost required source/release gate: {token}"


def test_heavy_formal_refresh_does_not_publish_after_explicit_cancellation() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    publish_job = (
        "  publish:\n"
        "    needs: [prepare, providers, plan, strategy]\n"
        "    if: ${{ !cancelled() }}\n"
    )
    assert publish_job in text
    assert "if: always()" not in text
    assert "      - name: Resolve effective publication delta" in text
    jobs = yaml.safe_load(text)["jobs"]
    guarded_steps = {
        "strategy": {"Retain complete strategy result privately", "Upload private strategy result binding"},
        "publish": {"Resolve effective publication delta", "Upsert refresh operating status",
                    "Capture operating acceptance observation", "Upload bounded refresh evidence"},
    }
    for job, names in guarded_steps.items():
        steps = {step.get("name"): step for step in jobs[job]["steps"]}
        for name in names:
            assert steps[name].get("if") == "${{ !cancelled() }}", name
    assert "      - name: Capture operating acceptance observation\n        if: ${{ !cancelled() }}" in text


def test_publication_checks_upstream_before_downloading_missing_evidence() -> None:
    text = WORKFLOW.read_text(encoding="utf-8").split("  publish:\n", 1)[1]
    gate = text.index("      - name: Verify upstream evidence is available")
    download = text.index("      - name: Download verified US provider")
    assert gate < download
    for upstream in ("prepare", "providers", "plan"):
        assert f"needs.{upstream}.result" in text[:download]
    assert "      - name: Upsert refresh operating status" in text


def test_formal_candidate_ci_uses_bounded_research_paths() -> None:
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    assert '      - "src/research/**"' not in text
    required = (
        '      - "src/research/formal_model_replay.py"',
        '      - "src/research/qqq_authoritative_replay.py"',
        '      - "src/research/rules_formal_replay_gate.py"',
        '      - "src/research/cn_x1_2_prospective.py"',
        '      - "src/research/cn_x1_2_current_target.py"',
        '      - "src/research/ranker_current_target.py"',
        '      - "src/research/us_x1_3_current_target.py"',
        '      - "src/research/replay_comparison.py"',
        '      - "src/research/ranker_training.py"',
        '      - "src/research/market_session_clock.py"',
        '      - "src/research/byd_v1_3_low_vol_recovery.py"',
    )
    for path in required:
        assert path in text, f"formal candidate CI lost required research input: {path}"


def test_heavy_formal_refresh_uses_bounded_research_paths() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert '      - "src/research/**"' not in text
    required = (
        '      - "src/research/formal_model_replay.py"',
        '      - "src/research/qqq_authoritative_replay.py"',
        '      - "src/research/rules_formal_replay_gate.py"',
        '      - "src/research/cn_x1_2_prospective.py"',
        '      - "src/research/cn_x1_2_current_target.py"',
        '      - "src/research/ranker_current_target.py"',
        '      - "src/research/us_x1_3_current_target.py"',
        '      - "src/research/replay_comparison.py"',
        '      - "src/research/ranker_training.py"',
        '      - "src/research/market_session_clock.py"',
        '      - "src/research/byd_v1_3_low_vol_recovery.py"',
    )
    for path in required:
        assert path in text, f"heavy formal refresh lost required research input: {path}"


def test_heavy_formal_refresh_resolves_cutoff_per_completed_market_session() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "from src.research.market_session_clock import completed_market_date" in text
    assert "Resolve immutable workflow start" in text
    assert 'gh api "/repos/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}"' in text
    assert "RUN_CREATED_AT: ${{ steps.run_identity.outputs.created_at }}" in text
    assert "os.environ['RUN_CREATED_AT']" in text
    assert "datetime.now(timezone.utc)" not in text
    assert "us_cutoff: ${{ steps.clock.outputs.us_cutoff }}" in text
    assert "cn_cutoff: ${{ steps.clock.outputs.cn_cutoff }}" in text
    assert "completed_market_date('us', requested, now_utc=now)" in text
    assert "completed_market_date('cn', requested, now_utc=now)" in text
    market_cutoff_binding = (
        "REQUESTED_CUTOFF: ${{ matrix.market == 'us' && "
        "needs.prepare.outputs.us_cutoff || needs.prepare.outputs.cn_cutoff }}"
    )
    assert text.count(market_cutoff_binding) == 2
    assert "requested_cutoff: ${{ steps.clock.outputs.requested_cutoff }}" not in text
    assert 'requested_cutoff="$(date -u +%Y-%m-%d)"' not in text


def test_heavy_formal_refresh_reuses_previous_governed_provider_incrementally() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "us_seed_cutoff: ${{ steps.clock.outputs.us_seed_cutoff }}" in text
    assert "cn_seed_cutoff: ${{ steps.clock.outputs.cn_seed_cutoff }}" in text
    assert "Restore previous governed provider seed" in text
    assert "Prepare governed provider seed" in text
    assert "seed_source=governed_cache" in text
    assert "Incrementally extend isolated selected-pool provider" in text
    assert '--source-csv-dir "$SOURCE_CSV_DIR"' in text
    assert "--auxiliary-symbol" in text
    assert "--full-refresh" not in text
    assert "Resolve latest complete provider cutoff" in text
    readiness_start = text.index("      - name: Resolve latest complete provider cutoff")
    readiness_end = text.index(
        "      - name: Resolve effective provider cache identity",
        readiness_start,
    )
    readiness = text[readiness_start:readiness_end]
    assert readiness.count("scripts/data/resolve_formal_provider_cutoff.py") == 1
    assert '--market "$MARKET"' in readiness
    assert '--seed-cutoff "$SEED_CUTOFF"' in readiness
    assert 'if [ "$MARKET" = "us" ]; then' not in readiness
    assert '"status": "current"' not in readiness
    assert (
        "formal-provider-1.1.0-${{ matrix.market }}-"
        "${{ steps.readiness.outputs.effective_seed_cutoff }}-"
    ) in text
    assert (
        "formal-provider-1.0.0-${{ matrix.market }}-"
        "${{ steps.readiness.outputs.effective_seed_cutoff }}-"
    ) in text


def test_declared_cutover_still_validates_provider_publication_interface() -> None:
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    start = text.index("      - name: Validate declared model cutover")
    end = text.index("      - name: Validate exact formal candidate contracts")
    block = text[start:end]
    for path in (
        "src/artifacts/formal_provider_cache.py",
        "src/data/selected_pool_price_publication.py",
        "src/data/governed_actions_artifact.py",
        "src/dashboard/market_evidence.py",
        "tests/test_formal_provider_cache.py",
        "tests/test_market_evidence.py",
        "tests/test_governed_actions_artifact.py",
        "tests/test_model_data_bundle.py",
        "tests/test_refresh_selected_pool_prices_v2.py",
        "tests/test_selected_pool_price_publication.py",
    ):
        assert path in block


def test_heavy_formal_refresh_has_no_retired_us_x1_2_live_contract() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "test_us_x1_2_current_target.py" not in text
    assert "run_us_x1_2_current_target.py" not in text
    assert "us_x1_2_current_target.py" not in text


def test_private_factor_publication_is_bound_to_main_and_one_scoped_step() -> None:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = doc["jobs"]["publish"]["steps"]
    by_id = {step.get("id"): step for step in steps}
    build, writer = by_id["factor_api_build"], by_id["factor_api_publish"]
    for step in (build, writer):
        assert "github.ref == 'refs/heads/main'" in step["if"]
        assert step["env"]["GH_TOKEN"] == ""
    assert steps.index(build) < steps.index(writer)
    assert "mktemp -d" in build["run"]
    assert '--as-of "$US_CUTOFF"' in build["run"]
    assert '--now "$GENERATED_AT"' in build["run"]
    assert "steps.factor_api_build.outputs.store_root" in writer["env"]["STORE_ROOT"]
    assert "--scoped-r2 --require-all --summary-only" in writer["run"]
    assert "--wrangler-login" not in writer["run"]
    for key in ("FACTOR_R2_ACCOUNT_ID", "FACTOR_R2_ACCESS_KEY_ID", "FACTOR_R2_SECRET_ACCESS_KEY"):
        assert writer["env"][key] == "${{ secrets." + key + " }}"
        assert WORKFLOW.read_text(encoding="utf-8").count("secrets." + key) == 1
    assert "CLOUDFLARE_API_TOKEN" not in str((build, writer))
    assert "FACTOR_API_TOKEN" not in str((build, writer))


def test_us_ranker_refresh_tracks_shared_selection_not_experiment_script() -> None:
    for workflow in (WORKFLOW, CI_WORKFLOW, Path(".github/workflows/ranker-10d-current-target.yml")):
        triggers = workflow.read_text(encoding="utf-8").split("jobs:", 1)[0]
        assert '"src/research/us_ranker_portfolio.py"' in triggers
        assert '"scripts/run_us_x1_1_rank_aware_sector_cap.py"' not in triggers
