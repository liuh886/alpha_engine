# Alpha Engine — Factor API v1 Cloudflare Worker

Private, read-only **Cloudflare Worker + private R2** adapter for `alpha_engine` Factor Results API v1.

- Zero Qlib, zero pandas, zero runtime computation, zero npm dependencies.
- Serves verified, immutable JSON snapshots from private R2 binding `FACTOR_BUCKET`.
- `research_only: true`, `trade_ready: false` on every payload and response.
- Parity target: [`src/factor_api/app.py`](../../src/factor_api/app.py), [`src/factor_api/contracts.py`](../../src/factor_api/contracts.py), [`src/factor_api/freshness.py`](../../src/factor_api/freshness.py), [`src/factor_api/store.py`](../../src/factor_api/store.py), and [`docs/api/factor_results_api_v1.openapi.json`](../../docs/api/factor_results_api_v1.openapi.json).

> **Current account status (2026-12-26):** Cloudflare R2 **is enabled** and the private bucket `alpha-engine-factor-snapshots` (`Standard`, `r2.dev` disabled) **is created**. The Worker itself has **not** been deployed live yet — complete the initial deploy & snapshot upload steps below once authorized.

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

## Activation Checklist (Status as of 2026-12-26)

1. **[Done] Enable R2 in the Cloudflare Dashboard** — enabled on the account (public `r2.dev` remains disabled).
2. **[Done] Create the private R2 bucket** — `alpha-engine-factor-snapshots` (`Standard` storage class, `r2.dev` disabled).
3. **[Pending] Initial Worker deploy with required Bearer token secret** — because `wrangler.jsonc` sets `"secrets": { "required": ["FACTOR_API_TOKEN"] }`, `wrangler secret put` fails before the Worker exists. Use `--secrets-file` with a temporary **JSON** file outside the repo (JSON avoids dotenv `$VAR` expansion), and delete it immediately after deploy. Optionally uncomment `"routes"` in `wrangler.jsonc` first to attach `api-alpha.zhihaol.eu.org` (or keep it behind Cloudflare Access):
   ```powershell
   $tmpSecrets = Join-Path $env:TEMP ("factor-api-secrets-" + [guid]::NewGuid() + ".json")
   try {
     # Populate {"FACTOR_API_TOKEN":"<token>"} securely without echoing to shell history
     $secure = Read-Host "FACTOR_API_TOKEN" -AsSecureString
     $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
     try {
       $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
       [IO.File]::WriteAllText($tmpSecrets, (@{ FACTOR_API_TOKEN = $plain } | ConvertTo-Json -Compress))
       $plain = $null
     } finally {
       [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
     }
     wrangler deploy --secrets-file $tmpSecrets
   } finally {
     Remove-Item -Path $tmpSecrets -Force -ErrorAction SilentlyContinue
   }
   ```
   After the Worker exists, subsequent token rotations can use `wrangler secret put FACTOR_API_TOKEN`. Never commit tokens or store them in `wrangler.jsonc`, `vars`, or shell arguments.
4. **[Pending] Upload validated snapshot objects** in the exact order emitted by `scripts/validate-and-pack-snapshot.mjs` (payload → manifest → receipt → `snapshot_index` → `latest` pointer last).
