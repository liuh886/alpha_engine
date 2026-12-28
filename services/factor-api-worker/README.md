# Alpha Engine — Factor API v1 Cloudflare Worker

Private, read-only **Cloudflare Worker + private R2** adapter for `alpha_engine` Factor Results API v1.

- Zero Qlib, zero pandas, zero runtime computation, zero npm dependencies.
- Serves verified, immutable JSON snapshots from private R2 binding `FACTOR_BUCKET`.
- `research_only: true`, `trade_ready: false` on every payload and response.
- Parity target: [`src/factor_api/app.py`](../../src/factor_api/app.py), [`src/factor_api/contracts.py`](../../src/factor_api/contracts.py), [`src/factor_api/freshness.py`](../../src/factor_api/freshness.py), [`src/factor_api/store.py`](../../src/factor_api/store.py), and [`docs/api/factor_results_api_v1.openapi.json`](../../docs/api/factor_results_api_v1.openapi.json).

> The service is live on its configured custom domain. The R2 bucket is private. Successful delivery of an unvalidated formula is evidence of transport integrity only.

---

## Why `wrangler.jsonc` instead of `cloudflare.config.ts` (`cf` 1.4.0)

Tested directly on this machine (`cf 1.4.0`, `wrangler 4.177.0`):
- `cf deploy --dry-run` on a standalone `cloudflare.config.ts` fails without a local Vite+ dev-server install (`"No Cloudflare dev server is installed ... Checked package.json."`), and `cf` does not yet support single-secret `secret put`.
- `wrangler 4.177.0` validates, generates `worker-configuration.d.ts` (`wrangler types`), and passes `wrangler deploy --dry-run` cleanly with **zero** npm installs.
- Once the team adopts Vite+/`cf`, run `cf migrate --dry-run` to preview migrating `wrangler.jsonc`.

## Contract parity & pointer-key note

| Endpoint | Method | Auth | Behavior |
| --- | --- | --- | --- |
| `/health`, `/healthz` | `GET` | None | Liveness only (`200`), independent of R2 and factor freshness |
| `/openapi.json` | `GET` | None | Serves bundled copy of `docs/api/factor_results_api_v1.openapi.json` |
| `/v1/factors` | `GET` | Bearer | Lists the 4 allowlisted factors (`owner_private` scope) |
| `/v1/factors/{id}/latest?version=&pool=[&symbol=][&allow_stale=]` | `GET` | Bearer | Verified latest snapshot; `503 stale` (no values) past deadline unless `allow_stale=true` |
| `/v1/factors/{id}/snapshots/{snapshot_id}` | `GET` | Bearer | Exact historical snapshot (`freshness: "historical"`, no freshness gating) |
| `/v1/factors/{id}/history?version=&pool=&start=&end=[&symbol=][&known_at=][&limit=][&offset=]` | `GET` | Bearer | Cursor-paginated existing snapshots filtered by `known_at`; `empty_segment: true` when empty |

> **Pointer-key contract:** This Worker and `scripts/validate-and-pack-snapshot.mjs` follow `src/factor_api/store.py:437` 1:1 — **`latest/<factor>/<version>/<pool>` (no `.json` suffix)**. (An earlier `deploy/factor_api/README.md:40` note listed `.json`; corrected separately.)

### Security guarantees
- **Fail-closed auth:** Missing/empty `FACTOR_API_TOKEN` returns `503 auth_not_configured`; missing/invalid token returns `401` with `WWW-Authenticate: Bearer`; compared via SHA-256 + `crypto.subtle.timingSafeEqual` (constant-time XOR fallback in Node tests).
- **No tokens in URLs or logs:** Query params `token`, `access_token`, `api_key`, `apikey`, `authorization` are rejected (`400`) before auth/R2 reads. Structured JSON logs omit headers, tokens, and raw query strings, and `observability.redact_query_string` is `true`.
- **No path traversal or arbitrary object keys:** Raw URL checked for `..`, `%2e`, `%2f`, `%5c`, `\`, `\0`; `(factor_id, version, pool)` must exist in `publication_allowlist.json`.
- **Integrity fail-closed:** Recomputes SHA-256 on payload and manifest raw bytes (`503 integrity_error` on missing/corrupt/mismatched data, even with `allow_stale=true`).
- **Response headers on every reply:** `Cache-Control: private, no-store`, `X-Content-Type-Options: nosniff`, `Vary: Authorization`, no CORS headers. `POST`/`PUT`/`DELETE`/`PATCH`/`OPTIONS` return `405` (`Allow: GET`).
- **Private by default:** `workers_dev: false` and `preview_urls: false` in `wrangler.jsonc`. Do **not** enable public `r2.dev` access on the bucket.
- **Read-only R2 access:** Worker only calls `.get()` and `.list()` (never `.put()` or `.delete()`).
- **No-rate-limiter state at isolate level:** Enforce per-token request limits via Cloudflare WAF Rate Limiting rules rather than mutable module-level globals.

---

## Local Verification (no Cloudflare credentials or R2 needed)

```powershell
cd services\factor-api-worker

# 1. Regenerate binding types from wrangler.jsonc
npm run types

# 2. Run unit tests (Node 22.18+ / 24+)
npm test

# 3. Validate bundle and R2 binding config without deploying
npm run dry-run
```

## Validate & Pack a Local Snapshot Before Upload

Generate snapshots locally with `scripts.generate_factor_result` (see [`docs/operations/factor_api_runbook.md`](../../docs/operations/factor_api_runbook.md)), then validate and print an ordered upload plan (**immutable objects first, `latest` pointer last**):

```powershell
node scripts/validate-and-pack-snapshot.mjs `
  --store-root ..\..\artifacts\factor_results `
  --factor-id ohlcv.momentum.ret_5d `
  --version 1.0 `
  --pool us_selected_equities_v2 `
  --bucket alpha-engine-factor-snapshots `
  --out-plan packed-snapshots\ret_5d.upload-plan.json
```

The validator checks raw-byte SHA-256 digests without re-serializing (preventing Python `100.0` vs JS `100` drift), finite JSON, allowlist identity, coverage counts, and `min_coverage_ratio`. No secrets are read or written.

---

## Reading a vintage

In R2, `published_at` is the later of the declared publication and the canonical receipt's upload time. History also honors any later declared `known_at` and caps a requested cutoff at the request time. Timestamps retain fractional seconds. Rebuilding an index does not change the first receipt. Latest and immutable routes verify the same receipt. An immutable read alone cannot prove that a particular client received the data before its decision deadline. Preserve dated observations separately in the existing research workspace.

## Operations

Keep the Worker secret in Cloudflare. The read client accepts a local file outside this repository with access limited to the operator. Never paste its contents into an argument, log, frontend, or Pages artifact.

From the repository root, with the custom HTTPS origin in `$env:FACTOR_API_BASE_URL` and the **path** in `$env:FACTOR_TOKEN_FILE`, check authorization using

```powershell
python -m scripts.factor_api_client --base-url $env:FACTOR_API_BASE_URL --token-file $env:FACTOR_TOKEN_FILE list
```

The formal refresh workflow builds snapshots at the exact governed US cutoff. Only its final main-branch step receives `FACTOR_R2_ACCOUNT_ID`, `FACTOR_R2_ACCESS_KEY_ID`, and `FACTOR_R2_SECRET_ACCESS_KEY` from GitHub Actions secrets. Use object read and write permission for the one private bucket. Keep the Worker read token and interactive CLI credentials separate. A failed factor leaves its previous pointer untouched. Other valid factors can still advance. Monitor the factor step separately from the formal model release.

Scheduled runs use `--scoped-r2 --require-all --summary-only`. The Node publisher uses the Ubuntu runner's curl (8.x) with S3 SigV4. It passes credentials through stdin, signs the content digest and reads each object back. Only an explicit missing key permits creation with `If-None-Match: *`. Updating an existing latest pointer requires the ETag from the same read. A failed precondition ends that factor's attempt. Recheck the remote receipt before replaying the same cutoff.

The publish step runs independently of the formal strategy release. The job summary contains only aggregate counts. A successful run accounts for every requested factor as published, unchanged, or retained at a newer date. A nonzero exit always fails the factor step. Check `r2_read_auth` and `r2_read_denied` against the CI account and bucket permissions. For `r2_write_denied`, check write access. For transport failures, retry the same governed cutoff. Investigate conflicts or failed readback before retrying. Never force a new revision or delete evidence to make a replay pass.

For an operator recovery, use a signed-in Wrangler session and the same validated store as the scheduled writer. Run only one publisher at a time. From the repository root run

```powershell
node services/factor-api-worker/scripts/publish-snapshots-to-r2.mjs --store-root artifacts/factor_results --require-all --dry-run
node services/factor-api-worker/scripts/publish-snapshots-to-r2.mjs --store-root artifacts/factor_results --require-all --wrangler-login
```

The publisher verifies immutable content, reads each write back, reconciles the original receipt on retry and publishes the latest pointer last. A retry with matching content preserves the original publication time. Keep the bucket private and check an authenticated latest, history and immutable read after publication.

The Worker imports the same allowlist and schedule under `configs/factor_api/` as the builder, and reads the schema from `docs/api/factor_results_api_v1.openapi.json`. Run tests and `wrangler deploy --dry-run` from the Worker directory before deploying a new bundle. Use `wrangler deploy --keep-vars` for an existing service. Verify the required secret binding and compare payloads against the source store after rollout.
