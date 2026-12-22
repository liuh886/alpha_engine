# CI/config audit — 2026-12-22 (names and scopes only; no secret values read)

Read-only audit using repository references and `gh secret list --json name` /
`gh variable list --json name`. No secret value was printed, changed or copied.

## Twelve Data token name mismatch

| Name | State | Repository references / scope | Classification |
| --- | --- | --- | --- |
| `TWELVE_DATA_API_TOKEN` | **absent** from repository secret names | `configs/...` provider catalog `credential_env` for Twelve Data adapter; `.github/workflows/formal-backtest-refresh.yml:720`; `.github/workflows/qqq-v4-3-signal-alert.yml:86`; `.github/workflows/formal-provider-reseed.yml:39` and `.github/workflows/us87-professional-prices-ci.yml:86` deliberately set `""` | Optional last-resort fallback in the documented provider chain (Tiingo primary → Yahoo governed fallback → Twelve Data last). Current workflows pass an empty value; no code path requires it for the primary Tiingo/Yahoo path. |
| `TEWLVEDATA_API_TOKEN` | **present** in GitHub secret names | **No reference** anywhere in the repository (grep). | Misnamed/unreferenced credential; likely intended for Twelve Data. Owner action: rename/replace the secret externally (do not create a new secret from this task); no code change needed. |

No value or scope metadata was inspected. The provider adapter treats the
missing `TWELVE_DATA_API_TOKEN` as unavailable; no fallback error is fabricated.

## SEC egress proxy

| Name | State | Path / behavior | Classification |
| --- | --- | --- | --- |
| `SEC_EGRESS_PROXY_URL` | **absent** from secret names | Referenced by `.github/workflows/selected-pool-event-population-ci.yml:188` as `${{ secrets.SEC_EGRESS_PROXY_URL || '' }}`. `src/data/sec_transport.py` defaults `SEC_EGRESS_MODE` to `direct`; in `direct` mode a non-empty proxy URL/ID is an error; only `declared_proxy` mode requires an HTTPS proxy origin plus `SEC_EGRESS_PROXY_ID`. Repository variable `SEC_EGRESS_MODE` is absent (variables present: `CLOUDFLARE_WEB_ANALYTICS_TOKEN`, `SEC_USER_AGENT`). | Optional / not enabled. In current direct mode the missing secret is consistent; do not add it unless the owner enables `declared_proxy` and supplies matching proxy id. |

## Dependabot (separate from CI fixes)

Observed 5 `Dependabot` uv update job failures in 48h (job step `Run Dependabot`,
workflow `uv in /. for soupsieve/tornado/filelock`); open Dependabot PR #1521
(`mlflow-skinny`) has green `Alpha Engine Backend CI`; unrelated to the
`E741`/deleted-module test failures. Diagnosis: separate dependency-bot
environment/update issue; not mixed with code/test fixes here.

## CI fixes in this branch

- Removed 5 E741 ambiguous `l` identifiers in research scripts
  (`record_l3_shadow_ledger.py`, `run_asymmetric_convexity_scan.py`,
  `run_asymmetric_exit_experiment.py` ×2, `run_dual_track_alpha_screen.py`).
  Note: after the shadow-ledger rewrite, the final E741 set is covered by the
  file-wide `ruff check` run listed in the runbook.
- Replaced the retired `src/assistant/services/data_service.py` source test
  with a behavioral test of the maintained snapshot identity consumer
  (`src/research/service.py::ResearchService.resolve_snapshot_binding` +
  `DataSnapshot`).
- No historical GitHub workflow registration was disabled; no workflow YAML was
  added or changed (budget remains 25/25).
