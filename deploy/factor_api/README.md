# Private Factor Results API v1 — deployment template (not executed remotely)

Status: **local/reference configuration only**. No remote host, secret, cloud
resource or workflow was created or changed in this slice. Remote steps below
remain unverified until separately authorized and exercised.

## Boundary

- One repository, three execution boundaries (see
  `docs/adr/0010-factor-results-api-boundaries.md`): research defines evidence;
  batch publication writes immutable snapshots/pointers; the read-only ASGI API
  serves whitelisted JSON with request-time freshness.
- `research_only=true`, `trade_ready=false` on every artifact and response.
- Online API imports only the Python standard library: it does **not** import
  pandas, Qlib, models, market SDKs or research credentials. It reads fixed JSON
  snapshots, not provider bars.
- Access is private by default. Token hashes live in an auth policy file outside
  the public repository; factor access has its own audience policy and does not
  reuse strategy-holdings permissions or Supabase tables.

## Files and ownership

| Path | Owner | Git? |
| --- | --- | --- |
| `configs/factor_api/publication_allowlist.json` | publication allowlist (IDs/hashes/audience/deadline/approval refs; no formulas) | yes |
| `configs/factor_api/evidence/*` and `approvals/*` | immutable research receipt + approval records | yes |
| `configs/factor_api/market_schedule.json` | official exchange sessions + UTC close/deadline basis (regenerate with `scripts/build_factor_market_schedule.py`) | yes |
| `ARTIFACTS/factor_results/` (default `artifacts/factor_results`) | **private** snapshot objects, manifests, receipts, latest pointers, failures, audit | **no** (`artifacts/` ignored) |
| auth policy JSON | operator private file, mode 0600, outside repo | **no** |
| private object bucket | optional S3-compatible backend (`FACTOR_API_S3_BUCKET`, `FACTOR_API_S3_PREFIX`) | external |

Store layout under the private root:

```
factor_results/v1/
  objects/sha256/<payload>.json      immutable whitelisted snapshot payload
  manifests/sha256/<manifest>.json   immutable manifest (definition/pool/source/code/env/params/time/payload hash)
  snapshots/<factor>/<version>/<pool>/<snapshot_id>.json   immutable receipt + revision
  snapshot_index/<snapshot_id>.json  immutable global lookup receipt
  latest/<factor>/<version>/<pool>        atomic pointer (generation-guarded; no .json suffix)
  failures/<factor>/<failure_id>.json     failure receipt (pointer untouched)
  audit/rollbacks/<factor>/<...>.json     rollback audit
  locks/latest/<factor>/<version>/<pool>  publisher lock
```

Writers (batch) and readers (API) must use separate OS accounts/credentials:
the API account only needs read access to objects/manifests/receipts/pointers;
only the batch account may write the store. For object storage, enable bucket
versioning and least-privilege prefixes; `S3ObjectBackend` is implemented with
a lazy optional `boto3` import and conditional put (`IfNoneMatch="*"`), but has
**not** been exercised against a real bucket in this slice.

## Local initialization and demo

```powershell
# 1. Synthetic contract fixture (all values are synthetic, not market data)
uv run --frozen python -m scripts.generate_factor_result `
  --factor-id ohlcv.momentum.ret_5d --version 1.0 `
  --pool us_selected_equities_v2 --as-of 2026-12-21 `
  --source synthetic --fixture tests/fixtures/factor_api/synthetic_ret5d_us_pool.json `
  --computed-at 2026-12-21T23:00:00Z --published-at 2026-12-21T23:05:00Z `
  --store-root artifacts/factor_results

# 2. Other allowlisted factors reuse the same routes/store/calculator dispatch
uv run --frozen python -m scripts.generate_factor_result `
  --factor-id ohlcv.momentum.ret_3d --version 1.0 `
  --pool us_selected_equities_v2 --as-of 2026-12-21 `
  --source synthetic --fixture tests/fixtures/factor_api/synthetic_ret5d_us_pool.json `
  --computed-at 2026-12-21T23:00:00Z --published-at 2026-12-21T23:05:00Z `
  --store-root artifacts/factor_results
uv run --frozen python -m scripts.generate_factor_result `
  --factor-id ohlcv.volatility.std_ret_20d --version 1.0 `
  --pool us_selected_equities_v2 --as-of 2026-12-21 `
  --source synthetic --fixture tests/fixtures/factor_api/synthetic_volatility_volume_us_pool.json `
  --computed-at 2026-12-21T23:00:00Z --published-at 2026-12-21T23:05:00Z `
  --store-root artifacts/factor_results
uv run --frozen python -m scripts.generate_factor_result `
  --factor-id ohlcv.liquidity.volume_vs_ma_20d --version 1.0 `
  --pool us_selected_equities_v2 --as-of 2026-12-21 `
  --source synthetic --fixture tests/fixtures/factor_api/synthetic_volatility_volume_us_pool.json `
  --computed-at 2026-12-21T23:00:00Z --published-at 2026-12-21T23:05:00Z `
  --store-root artifacts/factor_results

# 3. Governed local US87 slice (real governed market evidence; blocked reasons return non-zero)
uv run --frozen python -m scripts.generate_factor_result `
  --factor-id ohlcv.momentum.ret_5d --version 1.0 `
  --pool us_selected_equities_v2 --as-of 2026-11-19 `
  --source governed --store-root artifacts/factor_results

# 4. Create a private auth policy with a token hash (token not stored in shell history)
uv run --frozen python -c "import getpass,hashlib; print(hashlib.sha256(getpass.getpass('token: ').encode()).hexdigest())"
# Put the hash into a copy of deploy/factor_api/auth_policy.example.json outside the repo.
# 5. Serve loopback only
uv run --frozen python -m scripts.serve_factor_api --host 127.0.0.1 --port 8765 `
  --auth-policy D:/PrivateFactorApi/auth_policy.json --store-root artifacts/factor_results
# 6. Query with the stdlib client (token from environment, never argv)
$env:FACTOR_API_TOKEN = '<token>'
uv run --frozen python -m scripts.factor_api_client --base-url http://127.0.0.1:8765 latest `
  --factor-id ohlcv.momentum.ret_5d --version 1.0 --pool us_selected_equities_v2 --symbol AAPL
```

OpenAPI contract: `docs/api/factor_results_api_v1.openapi.json` (also served at
`GET /openapi.json`). `GET /health` is liveness only and is independent of
factor freshness; stale factors return `503 stale` without values unless the
caller explicitly passes `allow_stale=true`.

## Daily update integration (template only — do not add a workflow)

The repository workflow budget is **16/16** after workflow convergence
(`.github/ci-policy.json`); this slice adds no workflow. After an authorized
deployment review, attach a bounded step to the **existing** workflow that
already refreshes the selected-pool US87 data (do not reuse the formal
four-strategy data path as a substitute unless it genuinely produces the US87
governed slice):

```yaml
# TEMPLATE ONLY — requires Owner authorization, workflow review and private
# store/credential provisioning; not applied by this branch.
- name: Publish private factor results (bounded batch)
  env:
    FACTOR_API_S3_BUCKET: ${{ secrets.FACTOR_API_S3_BUCKET }}
    FACTOR_API_S3_PREFIX: factor_results/v1
    # AWS credentials/role configured outside the repository with write scope only to the private prefix
  run: >-
    uv run --frozen python -m scripts.build_factor_results_daily
    --storage s3-env
    --allowlist configs/factor_api/publication_allowlist.json
    --schedule configs/factor_api/market_schedule.json
```

The daily entry validates the governed slice/profile/readiness and coverage,
records failure receipts without moving pointers, only publishes descriptive
factors (no training/search/backtest), is idempotent for unchanged inputs, and
uses one independent pointer per factor/version/pool. A failure for one factor
does not block another. Remote unattended update requires: private bucket or
private runner filesystem, write-only batch identity, read-only API identity,
workflow authorization, and two real update days while the developer machine is
off (see `docs/operations/factor_api_runbook.md`).

## Systemd / reverse proxy sketch

`deploy/factor_api/systemd/alpha-factor-api.service.example` runs the loopback
server under a dedicated account with a private env file. Put TLS and external
access behind the existing private reverse proxy/OIDC gateway only after
authorization; do not expose the loopback port publicly. Bearer tokens are
accepted only in the `Authorization` header (URL tokens are rejected), auth
runs before store reads, private responses use
`Cache-Control: private, no-store`, and every request enforces the policy file
(revocation takes effect on the next request without restart).

## Revocation and rollback

- **Revoke token/audience:** edit the private auth policy file and set the
  token's `"revoked": true` (or the audience's `"revoked": true`), or remove the
  token. The API reloads the policy per request; the next call returns
  `403 token_revoked` / `audience_revoked` before any store read. Rotate by
  replacing `token_sha256`. Keep policy changes in the operator's audit log.
- **Rollback latest:** verify the target snapshot exists and passes hash checks,
  then run `python -m scripts.rollback_factor_latest --store-root ...
  --factor-id ... --version 1.0 --pool ... --snapshot-id ... --operator ...
  --reason ... --recorded-at ...`. The pointer moves to the verified old
  snapshot, an audit record is written, and request-time freshness immediately
  reflects the older date (likely `503 stale`).
- **Corrupt object recovery:** stop the writer, restore exact bytes from the
  private backup (immutable content-addressed objects), verify the SHA-256, and
  confirm the API reads again. The pointer is never automatically downgraded.
