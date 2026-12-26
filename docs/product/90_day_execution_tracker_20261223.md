# Alpha Engine 90-day execution tracker — PM update 2026-12-26

> Working coordination record. Current baseline: `origin/main` `2d71ae739`
> (2026-12-26); source direction: 2026-12-22 diagnostic blueprint
> (local `artifacts/reviews/alpha-engine-blueprint-2026-12-22.html`),
> `docs/product/alpha_engine_90_day_roadmap_2026-12-22.md`, and
> `docs/product/factor_api_v1_agent_plan_2026-12-22.md`. Boundary:
> `research_only=true`, `trade_ready=false`. This record changes no registry,
> workflow, evidence, or production state; remote observations and unexecuted
> cloud gates are marked explicitly.
>
> **2026-12-26 PM update:** PRs `#1528` (tracker factor samples), `#1529`
> (bounded data/frontend briefs), `#1532` (hygiene fixes, `TEWLVEDATA_API_TOKEN`
> fallback, Stage 2 US87 protocol, pointer-key doc fix), `#1533` (Cloudflare
> Worker + private R2 read-only adapter), `#1534` (`us_x1_3` 10d XNYS alignment
> and fail-closed null benchmark NAV), `#1536` (governed evidence published
> through US `2026-12-24` / CN `2026-12-25`), and `#1537` (scheduled R2 publish
> step in `formal-backtest-refresh.yml` + custom domain route
> `api-alpha.zhihaol.eu.org`) are merged into `origin/main`.
>
> **Open P0 regression alert:** `#1519` bumped `qlib-dashboard` Vite to
> `^8.4.4`, while `origin/main:qlib-dashboard/vite.config.ts` still uses the
> pre-8.4 `/"?__VITE_PRELOAD__"?/g` regex. Fix branch
> `origin/fix/pages-vite-8-4-4-regression` (`a477b9281`) merges cleanly onto
> `origin/main` (zero conflicts verified via `git merge-tree`) and is queued
> for immediate PR merge.

## 0. Five-dimension independent status (2026-12-26)

| Dimension | Status | Verified evidence / blocking gate |
| --- | --- | --- |
| **Local Factor API** | **PASS** | 4 descriptive samples (`ret_5d`, `ret_3d`, `std_ret_20d`, `volume_vs_ma_20d`), OpenAPI, 100-GET no-compute proof, fault/daily test suites merged (`#1523`, `#1527`) |
| **Owner private remote access** | **NOT DEPLOYED** | Private R2 bucket `alpha-engine-factor-snapshots` (`Standard`, `r2.dev` disabled) provisioned; Worker + custom domain `api-alpha.zhihaol.eu.org` merged (`#1533`, `#1537`); pending Owner-authorized `wrangler deploy --secrets-file`, initial snapshot upload, and external client verification |
| **Unattended scheduled updates** | **WIRED, UNVERIFIED** | R2 publish step wired into `formal-backtest-refresh.yml` (`#1537`, gated on `CLOUDFLARE_API_TOKEN` + `CLOUDFLARE_ACCOUNT_ID`); pending GitHub Secrets check, ≥2 unattended US sessions with dev machine off, and 1 failure/rollback drill |
| **Factor predictive evidence** | **NONE (`unvalidated_formula`)** | All 4 API samples remain descriptive-only; Stage 2 protocol `configs/research_protocols/us87_risk_adjusted_momentum_v1_20261223.json` frozen (`#1532`, retrospective `2024-01-02..2026-11-19`, holdout `2026-11-20..2027-02-26`); first pre-registered run pending |
| **Third-party distribution** | **NOT AUTHORIZED** | Remains `owner_private`; no license, audience, quota, or redistribution sign-off |

## 1. 90-day workstream status

| Workstream | 90-day target from blueprint | Status on `origin/main` (`2d71ae739`) | Evidence / next gate |
| --- | --- | --- | --- |
| **P0 Daily publication recovery** | Formal refresh green ≥30 days; cutoff lag ≤1 session; weekly health green; workflow surface clean | **Recovered; advancing.** Governed evidence published through US `2026-12-24` / CN `2026-12-25` (`#1536`); `us_x1_3` 10d XNYS alignment & fail-closed null benchmark NAV merged (`#1534`); `TEWLVEDATA_API_TOKEN` fallback merged (`#1532`); BYD prospective evidence appending daily (`12-23`..`12-25`) | Merge `origin/fix/pages-vite-8-4-4-regression` (`a477b9281`) to protect Pages inline build after `#1519` Vite `8.4.4` bump; verify ≥3 consecutive trading-day green refreshes & weekly health |
| **Research integrity (CIO/shadow)** | No hard-coded verdict; qualified shadow only receipt-bound; veto provenance enforced; historical artifacts corrected append-only | **Merged in `#1523`; local artifacts corrected.** 11 brief/shadow governance tests; errata appended to 2026-12-16 local brief/ledgers (originals preserved; idempotent) | Run `scripts/append_cio_errata.py` if artifacts are restored elsewhere; no backfill of old records |
| **Factor Results API v1** | Local formula→snapshot→API, daily batch, private deployment prep | **Local API PASS; Cloudflare Worker + R2 publish code merged (`#1533`, `#1537`).** Zero-dependency Worker serves R2 `FACTOR_BUCKET` (`alpha-engine-factor-snapshots`, `r2.dev` disabled) with fail-closed Bearer auth, SHA-256 integrity checks, `workers_dev=false`, custom domain `api-alpha.zhihaol.eu.org`, and scheduled R2 publish step in `formal-backtest-refresh.yml` | Pending Owner execution: (1) confirm DNS free for `api-alpha.zhihaol.eu.org`, (2) configure `CLOUDFLARE_API_TOKEN` + `CLOUDFLARE_ACCOUNT_ID` in GitHub Secrets, (3) initial `wrangler deploy --secrets-file` (`FACTOR_API_TOKEN`) & snapshot upload, (4) external client smoke + 2-session unattended shutdown drill |
| **Research quality standard (Stage 2)** | Pre-registration, trial registry, DSR/PBO/CPCV/FDR/block bootstrap, no auto promotion | **Infrastructure + first US87 protocol merged (`#1523`, `#1532`).** `configs/research_protocols/us87_risk_adjusted_momentum_v1_20261223.json` frozen (4 candidates, ≤12 trials, 20d next-open horizon, retrospective window vs unconsumed holdout `2026-11-20..2027-02-26`) | Execute first pre-registered US87 study and produce first evidence-linked factor validation card; draft independent CN130 protocol after US87 passes workflow check |
| **Data/storage modernization** | Parquet/DuckDB/Polars + bitemporal PIT; remove binary data from Git | **Bounded brief merged (`#1529`); implementation NOT AUTHORIZED** (`docs/architecture/data_storage_pit_modernization_brief_2026-12-23.md`) | Owner decision: defer vs approve Phase 0 measurement only; Factor API remains fixed JSON snapshots |
| **Frontend decision-first & payload** | Today brief first/all strategies; lazy sections; route chunks; frozen surfaces demoted | **Bounded brief merged (`#1529`); non-core UI remains frozen by Owner** (`docs/product/frontend_decision_first_brief_2026-12-23.md`) | Keep frozen during Stage 1 cloud go-live & Stage 2 first study; merge P0 Vite 8.4.4 bugfix (`a477b9281`) separately |
| **Research code simplification** | Archive one-off modules; single evaluation core; ≤15 workflows; complexity budget | **Workflow convergence merged (`#1524`).** 25 → **16/16** workflows (96 stale registrations disabled). Module archive not executed | Remaining archive backlog waits for owner-approved manifest at monthly review |

## 2. Health metrics snapshot (local evidence vs remote)

| KPI | Baseline 2026-12-22 | Status 2026-12-26 | Next 30-day gate |
| --- | --- | --- | --- |
| Formal refresh publication | 0 days (28 failures) | Published through US `2026-12-24` / CN `2026-12-25` (`#1536`); `us_x1_3` XNYS/NAV fix merged (`#1534`) | ≥3 consecutive green trading days, then 7/30-day observation |
| Pages build health | green | **At risk on `origin/main`** after `#1519` Vite `8.4.4` bump (`a477b9281` fix branch ready, zero conflicts) | Merge `fix/pages-vite-8-4-4-regression` and verify Pages deploy green |
| Workflow count | 25/25 | **16/16** budget (R2 publish folded into `formal-backtest-refresh.yml`, no new workflow added) | Keep ≤16; zero new permanent workflows |
| Factor API | absent | Local PASS (`#1523`/`#1527`); R2 bucket provisioned; Worker + R2 publish merged (`#1533`/`#1537`); **live deploy pending** | Live private deploy + external client test + 2 unattended update days (dev machine off) |
| Research attempts | ad hoc, gitignored | Append-only trial registry + `research_protocol_v1` enforced; first US87 protocol frozen (`#1532`) | First pre-registered US87 campaign receipt & factor card |
| Probationary factor evidence | unvalidated | `unvalidated_formula` (no predictive claim) | Untouched holdout/prospective shadow + Owner sign-off before any promotion |
| Repository hygiene | 2.09 GiB pack, 13.6k files | No private Factor API outputs committed; local root checkout needs sync from 12-16 branch | Separate data-out-of-Git migration decision after Stage 1 |

## 3. Immediate P0/P1 action queue (2026-12-26)

1. **P0 — Merge Vite 8.4.4 regression fix:** Open/merge `origin/fix/pages-vite-8-4-4-regression` (`a477b9281`) into `main` (verified zero conflicts via `git merge-tree`).
2. **P0 — Local workspace hygiene:** Decide disposition of local uncommitted edits on old branch `fix/us-x1-3-delayed-forward-signal-20261216` (`AGENTS.md`, `.agents/skills/alpha-risk-veto/SKILL.md`), switch root to latest `origin/main`, add `services` and `deploy` to sparse-checkout, and prune merged `.worktrees/factor-api-v1`.
3. **P0 — Factor API v1 live private activation (Owner-authorized):**
   - Confirm no conflicting DNS record for `api-alpha.zhihaol.eu.org` in Cloudflare Dashboard.
   - Verify GitHub repo secrets `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` are set for `formal-backtest-refresh.yml`.
   - Run `services/factor-api-worker` initial `wrangler deploy --secrets-file <tmp.json>` (with `FACTOR_API_TOKEN`), upload initial validated snapshots to `alpha-engine-factor-snapshots`, and run external client smoke (`200`, `401`, `503 stale`, `allow_stale=true`, `history`).
   - Observe ≥2 unattended US trading sessions with the dev machine powered off and run 1 failure/rollback drill.
4. **P1 — Stage 2 first pre-registered US87 study:** Execute `configs/research_protocols/us87_risk_adjusted_momentum_v1_20261223.json`, record all trials (including rejections) in the trial registry, and emit the first evidence-linked factor validation card.
5. **P2 — Owner scope gates (keep deferred unless explicitly approved):** Data/storage Phase 0 measurement (`docs/architecture/data_storage_pit_modernization_brief_2026-12-23.md`), frontend freeze status (`docs/product/frontend_decision_first_brief_2026-12-23.md`), and one-off script archive manifest.

## 4. Operating cadence

- **Daily (3 min):** `doctor` / daily brief / freshness; failure receipts triage.
- **Weekly (30 min):** CI health, data cutoffs, trial registry, Factor API
  freshness/deadline status; no grid expansion without pre-registration.
- **Monthly (90 min):** strategy/shadow review, factor validation evidence,
  kill criteria, deployment/revocation drill record.
- **Guardrails:** no live orders, no multi-tenant/SaaS, no new scheduler/second
  registry/second DB, no LLM autonomous promotion, no claims beyond evidence.
