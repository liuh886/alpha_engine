# Factor Results API v1 — local runbook, verification and delivery record

**Operator update, 2026-12-27.** Use the [Worker deployment and recovery procedure](../../services/factor-api-worker/README.md#operations) for the private service. Authenticated latest, symbol, history and immutable reads matched the governed store on the four allowed formulas. Unauthenticated factor reads returned HTTP 401. Remote transport is verified. A new consecutive-day unattended update and independent predictive validation are separate checks. No third-party distribution is enabled.

## Original local verification record

Date: 2026-12-22. Branch: `feat/factor-api-v1-20261222` (worktree from `main`
`ffc4c34c`). Boundary: `research_only=true`, `trade_ready=false`. No remote
push/merge, cloud resource, secret change, production trigger or public data
upload was performed.

## 1. Copyable commands

All commands run from the repository root (the worktree) with the project
environment. `PYTHON` below means the project interpreter (`uv run --frozen python`).

### Initialization / configuration checks

```powershell
# Structure/identity/allowlist checks (no data fetch, no model)
PYTHON -m scripts.build_factor_market_schedule          # regenerate static schedule if calendars change (already committed)
PYTHON -c "from src.factor_api.contracts import load_allowlist; a=load_allowlist('configs/factor_api/publication_allowlist.json'); print(len(a['entries']))"
```

### Generate snapshots (synthetic contract fixture first, then governed slice)

```powershell
# Synthetic six-session fixture (100 -> 102.5 gives 0.025 for AAPL); exact US87 pool identity
PYTHON -m scripts.generate_factor_result `
  --factor-id ohlcv.momentum.ret_5d --version 1.0 --pool us_selected_equities_v2 `
  --as-of 2026-12-21 --source synthetic `
  --fixture tests/fixtures/factor_api/synthetic_ret5d_us_pool.json `
  --computed-at 2026-12-21T23:00:00Z --published-at 2026-12-21T23:05:00Z `
  --store-root artifacts/factor_results

# Second factor reuses the same code/route: only the allowlist reference + snapshot change
PYTHON -m scripts.generate_factor_result `
  --factor-id ohlcv.momentum.ret_3d --version 1.0 --pool us_selected_equities_v2 `
  --as-of 2026-12-21 --source synthetic `
  --fixture tests/fixtures/factor_api/synthetic_ret5d_us_pool.json `
  --computed-at 2026-12-21T23:00:00Z --published-at 2026-12-21T23:05:00Z `
  --store-root artifacts/factor_results

# 20-session return volatility and relative-volume samples (same allowlist/routes)
PYTHON -m scripts.generate_factor_result `
  --factor-id ohlcv.volatility.std_ret_20d --version 1.0 --pool us_selected_equities_v2 `
  --as-of 2026-12-21 --source synthetic `
  --fixture tests/fixtures/factor_api/synthetic_volatility_volume_us_pool.json `
  --computed-at 2026-12-21T23:00:00Z --published-at 2026-12-21T23:05:00Z `
  --store-root artifacts/factor_results
PYTHON -m scripts.generate_factor_result `
  --factor-id ohlcv.liquidity.volume_vs_ma_20d --version 1.0 --pool us_selected_equities_v2 `
  --as-of 2026-12-21 --source synthetic `
  --fixture tests/fixtures/factor_api/synthetic_volatility_volume_us_pool.json `
  --computed-at 2026-12-21T23:00:00Z --published-at 2026-12-21T23:05:00Z `
  --store-root artifacts/factor_results

# Governed local US87 slice (governed market evidence, observation-cutoff PIT only)
PYTHON -m scripts.generate_factor_result `
  --factor-id ohlcv.momentum.ret_5d --version 1.0 --pool us_selected_equities_v2 `
  --as-of 2026-11-19 --source governed --store-root artifacts/factor_results

# Daily bounded batch entry (manual backfill with --as-of or schedule-driven)
PYTHON -m scripts.build_factor_results_daily --as-of 2026-11-19 --store-root artifacts/factor_results
```

### Serve and query

```powershell
# Create private auth policy outside the repository; hash token without echoing it
PYTHON -c "import getpass,hashlib; print(hashlib.sha256(getpass.getpass('token: ').encode()).hexdigest())"
# Copy deploy/factor_api/auth_policy.example.json to a private path (mode 0600), replace hash.
PYTHON -m scripts.serve_factor_api --host 127.0.0.1 --port 8765 `
  --auth-policy D:/PrivateFactorApi/auth_policy.json --store-root artifacts/factor_results

$env:FACTOR_API_TOKEN = '<token>'
PYTHON -m scripts.factor_api_client --base-url http://127.0.0.1:8765 list
PYTHON -m scripts.factor_api_client --base-url http://127.0.0.1:8765 latest `
  --factor-id ohlcv.momentum.ret_5d --version 1.0 --pool us_selected_equities_v2 --symbol AAPL
PYTHON -m scripts.factor_api_client --base-url http://127.0.0.1:8765 latest `
  --factor-id ohlcv.momentum.ret_5d --version 1.0 --pool us_selected_equities_v2 --allow-stale

# curl equivalents (token header, never URL)
curl.exe -s -H "Authorization: Bearer $env:FACTOR_API_TOKEN" "http://127.0.0.1:8765/v1/factors"
curl.exe -s -H "Authorization: Bearer $env:FACTOR_API_TOKEN" "http://127.0.0.1:8765/v1/factors/ohlcv.momentum.ret_5d/latest?version=1.0&pool=us_selected_equities_v2&symbol=AAPL"
curl.exe -s -H "Authorization: Bearer $env:FACTOR_API_TOKEN" "http://127.0.0.1:8765/v1/factors/ohlcv.momentum.ret_5d/snapshots/<snapshot_id>"
curl.exe -s -H "Authorization: Bearer $env:FACTOR_API_TOKEN" "http://127.0.0.1:8765/v1/factors/ohlcv.momentum.ret_5d/history?version=1.0&pool=us_selected_equities_v2&start=2026-11-01&end=2026-12-31&symbol=AAPL&known_at=2026-12-22T05:00:00Z"
```

Responses are `Cache-Control: private, no-store`. Default `latest` returns
`503 stale` with actual/expected dates and no `rows`; `allow_stale=true` returns
the last verified snapshot with `freshness=stale` and its original `as_of`.
Missing/corrupt snapshots and revoked tokens never downgrade.

### Verify, rollback, failure inspection

```powershell
# Targeted automated tests (local verification)
PYTHON -m pytest tests/test_factor_api_core.py tests/test_factor_api_http.py tests/test_factor_api_daily.py -q
PYTHON -m pytest tests/test_daily_brief_and_shadow_governance.py tests/test_us_x1_3_calendar_anchor.py tests/test_l3_shadow_ledger.py -q
PYTHON -m pytest tests/test_research_protocol_and_factor_validation.py tests/test_colab_experiment_batch.py tests/test_study_workspace.py -q
# Frozen US x1.3 paired execution-timing reconciliation (does not overwrite history)
PYTHON -m scripts.run_us_x1_3_execution_reconciliation
PYTHON -m ruff check <changed files>
PYTHON -m scripts.diagnose_us_x1_3_calendar_anchor --provider-dir <provider_dir> --cutoff 2026-12-18 --output artifacts/factor_api_audit/us_x1_3_anchor_diagnosis_20261222.json

# Rollback latest pointer to a verified older snapshot (audited; freshness recomputed on read)
PYTHON -m scripts.rollback_factor_latest --store-root artifacts/factor_results `
  --factor-id ohlcv.momentum.ret_5d --version 1.0 --pool us_selected_equities_v2 `
  --snapshot-id <older_snapshot_id> --operator owner --reason "rollback drill" `
  --recorded-at 2026-12-22T01:00:00Z
```

Store layout and revocation method: see `deploy/factor_api/README.md`.
Failure receipts live under `factor_results/v1/failures/<factor>/`; the latest
pointer is untouched when a computation/publication fails.

## 2. Acceptance evidence (local execution, 2026-12-22)

| Batch | Evidence (local; no remote claim) |
| --- | --- |
| A — CIO/shadow/CI corrections | `tests/test_daily_brief_and_shadow_governance.py` 11 passed; `tests/test_l3_shadow_ledger.py` + `test_us_x1_3_forward_projection.py` + `test_us_x1_3_preview_publication.py` + `test_ranker_current_target.py` + `test_data_update_audit.py` green; old artifacts errata utility tested append-only/idempotent. |
| A — formal refresh (separate commit) | Replayed failing run `50865216542` provider calendar: 1532 provider sessions vs 1498 XNYS; 34 extra non-exchange dates (VIX holiday rows), window extras `2026-07-03`, `2026-09-07`, `2026-11-26`; provider grid 12-02/due 12-16 vs exchange grid 11-20/due 12-07; first divergence 07-15 vs 07-16. Fixed preview uses XNYS; 12-07 forward signal is in bounds without loosening (`[due, cutoff]`). Diagnostic output: `artifacts/factor_api_audit/us_x1_3_anchor_diagnosis_20261222.json` (local). PR #1501 catalog blob equals main; not merged. |
| B — formula to local snapshot to API | Synthetic six-session fixture: AAPL 0.025, rank 2, full pool 87 valid / 87 eligible / 87 total; single-symbol response identical row/rank. Second factor `ret_3d` published/read on the same routes (no new route/scheduler/calculator). Governed local slice 2026-11-19: 87 total / 86 eligible / 86 valid / 1 not_applicable; snapshot published as historical backfill, latest pointer kept 2026-12-21. |
| B2 — price/risk/volume samples | `ohlcv.volatility.std_ret_20d` (21 sessions) and `ohlcv.liquidity.volume_vs_ma_20d` (20 sessions) published via same allowlist/routes with receipts+approvals; synthetic fixture all 87 valid; governed 2026-11-19 slice 87 total / 86 eligible / 86 valid / 1 not_applicable, latest pointer kept 2026-12-21. Factor cards: `docs/evidence/factor_api/factor_card_ohlcv_volatility_std_ret_20d.md`, `docs/evidence/factor_api/factor_card_ohlcv_liquidity_volume_vs_ma_20d.md`. |
| C — private storage/daily/faults | Tests cover two normal days, missing data (failure receipt, pointer retained), delayed/stale (503 stale then fresh), same-day correction revision 2 + known_at history, concurrent older task kept_newer, weekend/early-close schedule, revocation before store read, digest corruption -> 503 then exact-byte recovery, rollback audit. Daily runner independent per factor and idempotent. |
| D — research acceptance/private-prep | Factor cards with raw evidence links: `factor_card_ohlcv_momentum_ret_5d.md`, `factor_card_ohlcv_volatility_std_ret_20d.md`, `factor_card_ohlcv_liquidity_volume_vs_ma_20d.md`; failure samples summary, deployment checklist/revocation runbook (`deploy/factor_api/README.md`, `deploy/factor_api/DEPLOYMENT_PLAN.md`), research protocol + validation module/tests, US x1.3 paired execution reconciliation + frozen spec/tests. |
| Live HTTP loopback smoke | Real `serve_factor_api` on 127.0.0.1:8791 with stdlib client: list 2 factors; latest AAPL fresh 2026-12-21 value 0.025 rank 2; full 87 rows; second factor 87 rows; history returned 2026-11-19 r1 and 2026-12-21 r1; snapshot historical 200; missing symbol 404; 20 GET median 8.2 ms, p95 26.9 ms (stdlib ASGI HTTP server), body 753 bytes. |
| Offline/no-compute proof | Subprocess import of `src.factor_api.app` loads none of pandas/numpy/qlib/yfinance/sklearn/xgboost/lightgbm/akshare/baostock/efinance/exchange_calendars/pydantic; 100 ASGI GETs do 0 writes/replaces/deletes, bounded reads only, 0 computation calls. |

## 2.1 Fault drill trace (HTTP + pointer transitions)

Reproduced by `tests/test_factor_api_fault_scenarios.py` (uses synthetic fixture;
no market data):

| Step | Scenario | HTTP / store outcome | Latest pointer (as_of, revision, generation) |
| ---: | --- | --- | --- |
| 1 | Normal day 1 + day 2 (12-17, 12-18) | 200 fresh on 12-18 | 2026-12-18, r1, g2 |
| 2 | Weekend + Monday 23:31 after deadline before refresh | 200 fresh over weekend (expected 12-18); Monday -> `503 stale` no values; `allow_stale=true` -> 200 stale | unchanged 2026-12-18, r1, g2 |
| 3 | Missing/low-coverage 12-21 | `PublicationBlocked coverage_below_threshold`, failure receipt written | unchanged 2026-12-18, r1, g2 |
| 4 | Delayed publish 12-21 (23:45 UTC) | pointer advances; next request 200 fresh | 2026-12-21, r1, g3 |
| 5 | Same-day correction | without reason blocked; with reason new revision, old snapshot retained | 2026-12-21, r2, g4 |
| 6 | Concurrent old task finishing late for 12-18 | stored as historical revision; `kept_newer` | unchanged 2026-12-21, r2, g4 |
| 7 | Token revoked in auth policy | `403 token_revoked` before any store read | unchanged |
| 8 | Corrupt payload bytes | `503 integrity_error` (also with allow_stale); exact bytes restored -> 200 fresh | unchanged 2026-12-21, r2, g4 |
| 9 | History by `known_at` | returns 12-18 r1/r2 and 12-21 r1/r2 as published | — |

Config audit (secret names/scopes, no values): `docs/evidence/factor_api/config_audit_20261222.md`.

## 3. Initial local status on 2026-12-22

| Scope | Status | Basis / remaining verification |
| --- | --- | --- |
| Local read-only API | **PASS (local)** | Real loopback HTTP + ASGI tests; contract validation, auth, freshness, history, integrity, rate limit; no remote host verified. |
| Unattended update | **LOCAL ONLY / REMOTE NOT VERIFIED** | Daily bounded entry + schedule/deadline tests + failure receipts + idempotency; workflow template only (budget 16/16 after convergence; attach to existing workflow, no new workflow); requires authorized workflow step, private store credentials and ≥2 real update days with this machine off. |
| Personal private remote access | **NOT EXECUTED** | Loopback reference server only; no TLS/reverse proxy/OIDC/remote host provisioning or external-client test performed. |
| Third-party distribution | **NOT AUTHORIZED** | Allowlist audience is `owner_private` only; source/derived redistribution license, audience, revocation and quota review not performed. |
| Factor predictive evidence | **NOT ESTABLISHED** | `evidence_status=unvalidated_formula`; descriptive sample only; factor validation module reports uncertainty/no auto-promotion; no alpha claim. |

## 4. Real vs simulated data boundary

- **Real governed data**: local tracked US87 market evidence used for the
  2026-11-19 governed snapshot (coverage shown; values kept private in ignored
  `artifacts/`; PIT is observation-cutoff only and `pit_certified=false`).
- **Simulated**: `tests/fixtures/factor_api/synthetic_ret5d_us_pool.json`
  (synthetic prices covering the exact 87-symbol pool, sessions ending
  2026-12-21; only six symbols vary). The factor API contract values for AAPL
  (0.025) come from this fixture. Synthetic outputs are labelled
  `source.kind=synthetic_fixture`, `slice_id=synthetic:...`.
- No provider bars, private credentials, strategy holdings or production data
  were copied into public Git, Pages or public CI artifacts.

## 5. Original local checklist on 2026-12-22 (historical)

1. **Remote authorization**: provision private RFC1918 host or private runner, TLS
   reverse proxy/OIDC, separate writer/reader identities, private store bucket;
   run external-client check and revocation drill remotely.
2. **Workflow budget**: 16/16 consumed after convergence; attach the daily
   factor step to the existing selected-pool refresh workflow after Owner
   review (no new workflow file). Template only in deploy/README.
3. **S3 adapter**: implemented with lazy optional `boto3` and conditional puts;
   not exercised against real object storage; verify versioning/conditional write
   and read-only API credentials.
4. **Data freshness**: local US87 market evidence cutoff is 2026-11-19; a
   production daily update must run after a successful selected-pool US87 refresh
   that reaches the expected session; until then `latest` correctly returns
   `503 stale` (no fabricated values).
5. **Statistical promotion**: Factor validation/reconciliation are descriptive
   only. Real promotion still requires pre-registered untouched holdout /
   prospective shadow evidence and Owner sign-off; no factor here is alpha
   evidence.
6. **PIT**: observation-cutoff limitation remains; knowledge-time/restatement
   lineage needs a separate certified data-plane project; adding fields today
   cannot retroactively certify historical PIT.
