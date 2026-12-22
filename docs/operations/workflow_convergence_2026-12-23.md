# Workflow convergence record — 2026-12-23

> Scope: repository CI/operations workflow surface only. Boundaries remain
> `research_only=true`, `trade_ready=false`; no sealed evidence, data store,
> historical record or secret was changed or removed. Local evidence is
> marked separately from remote GitHub Actions state.

## 1. Result

| Surface | Before | After | Evidence |
| --- | --- | --- | --- |
| Main workflow files | 25 | **16** | `.github/workflows/`, `.github/ci-policy.json` budget 25 → 16 |
| `ci-policy.json` workflow count budget | 25 | **16** | `scripts/check_ci_policy.py`: `workflows=16 budget=16 violations=0` |
| Active GitHub workflow registrations | 123 (25 main + 96 legacy + 2 Dependabot) | **18** (16 main + 2 Dependabot) after PR merge | 96 stale registrations not present on `main` disabled with `gh workflow disable`; 2 dynamic Dependabot registrations left active |
| Governance violations | 0 | **0** | `scripts/check_ci_governance.py --enforce` |

## 2. What changed

### 2.1 Folded into `ci.yml`

`ci.yml` is the single backend PR/push entrypoint. Its trigger paths now cover
`.github/workflows/**`, `.github/actions/**`, `.github/ci-policy.json` and
workspace lockfiles in addition to the existing code/data/config/test paths.

Folded jobs/steps, preserving the previous commands and coverage:

- **CI governance** (`ci-governance.yml`): `policy` job (sparse checkout +
  `check_ci_policy.py --enforce` + retained report) and `branch-gc` job.
- **Event store contracts** (`event-store-contracts-ci.yml`): ruff, mypy and
  contract tests for fundamental and corporate-action stores.
- **Researcher data CLI** (`researcher-data-cli-ci.yml`): offline CLI smoke
  checks (empty `TIINGO_API_TOKEN` / `TUSHARE_TOKEN` env), ruff, mypy, tests.
- **Pages publication contracts** (`pages-governance-ci.yml`): ruff, mypy,
  Pages impact/release verification tests.
- **Repository model run bridge** (`repository-model-run-bridge.yml`): bridge
  validation, static-site export/rebuild checks and tests.
- **Research experiment harness** (`research-experiment.yml`): the PR
  validation commands and tests. Manual experiment/campaign execution remains
  available through the committed scripts locally or through the existing
  governed Colab batch path; this workflow was not a scheduled production path.
- **Formal bundle v2 projection contracts** (`formal-bundle-v2-sync.yml`): the
  Python projection contract ruff/pytest checks. The production projection is
  performed by `formal-backtest-refresh.yml` and `scripts/sync_formal_bundle_v2.py`.
- **US87 professional prices contract** (`us87-professional-prices-ci.yml`):
  ruff/mypy/tests; manual build/probe scripts remain in the repository.
- **CN_27 contract tests** (`cn27-current-target.yml`): CN_27 is contract-frozen
  and dormant; its target scripts/tests remain, and the `workflow_run` reference
  was removed from `strategy-signal-delivery-outbox.yml`.

### 2.2 Retained workflows (16)

| Workflow | Reason retained |
| --- | --- |
| `ci.yml` | Required backend PR CI, policy enforcement, branch GC and weekly full-suite health gate |
| `frontend-static-pwa.yml` | Required frontend static PWA contract/build |
| `deploy-pages.yml` | Read-only Pages deployment release |
| `pages-release-receipt.yml` | Independent Pages live-origin verification/receipt observer |
| `formal-backtest-refresh.yml` | Daily formal refresh and reviewed publication transaction |
| `formal-backtest-refresh-ci.yml` | Exact-candidate-SHA validation required by formal publication |
| `strategy-operations-release.yml` | Strategy operations runtime publication |
| `strategy-signal-delivery-outbox.yml` | Signal delivery outbox |
| `qqq-v4-3-signal-alert.yml` | Active daily QQQ Rotation v4.3 signal |
| `byd-daily-signal-alert.yml` | Active daily BYD v1.3 signal |
| `byd-prospective-shadow.yml` | Active BYD prospective shadow/paired evidence chain |
| `ranker-10d-current-target.yml` | Active US x1.3 / CN target evaluation |
| `alpha158-canonical-vwap-ci.yml` | Monthly/ manual canonical VWAP and Alpha158 data-plane materialization |
| `selected-pool-event-population-ci.yml` | Monthly/ manual selected-pool event population |
| `etf-reference-bundle-ci.yml` | Weekly/ manual QQQI/QQQ/TQQQ reference bundle |
| `formal-provider-reseed.yml` | Manual-only governed full-provider reseed escape hatch; kept outside the incremental refresh workflow by contract test |

### 2.3 Stale GitHub registrations

96 workflow registrations absent from `main` (one-off patch/bootstrap/
materialize/repair/promotion workflows from earlier initiatives) were active on
GitHub and able to be dispatched by API. They were disabled with
`gh workflow disable` after verifying every path was absent from the main
workflow directory. No files were deleted from history and no evidence was
changed.

## 3. Boundary and follow-up

- Retired workflow files are removed from the working tree on the convergence
  branch; historical records, docs and sealed evidence naming them remain.
- The two dynamic Dependabot workflows remain active; Dependabot update PRs are
  dependency-tooling advisory and out of this convergence scope.
- Workflow budget is now 16/16. Future new permanent workflows must retire an
  existing one or fold into `ci.yml` / an existing operating workflow; Factor
  API deployment uses an existing-workflow step, not a new workflow.
- Remote verification after merge: confirm the deleted workflow registrations
  are gone or disabled, `ci.yml` required checks run on a normal PR, and the
  next scheduled/main refresh remains green.
