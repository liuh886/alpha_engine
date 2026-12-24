# Alpha Engine 90-day execution tracker — PM update 2026-12-23

> Working coordination record. Baseline: branch `feat/factor-api-v1-20261222`
> from `main` `ffc4c34c`; source direction: 2026-12-22 diagnostic blueprint
> (local `artifacts/reviews/alpha-engine-blueprint-2026-12-22.html`) and the
> Factor API v1 implementation plan. Boundary: `research_only=true`,
> `trade_ready=false`. This record changes no registry, workflow, evidence or
> production state; remote observations are marked explicitly.
>
> Remote update 2026-12-23 (UTC 2026-12-22 evening): PRs #1523 (Factor API/
> research protocol/CIO governance/calendar fix), #1524 (workflow convergence
> 25 → 16 and private deployment plan) and #1525 (system-health test data-drift
> fix) are merged; formal refresh run `51132412350` succeeded and published
> PR #1501 merge `b1010f807` through US 2026-12-21 / CN 2026-12-22; live
> Pages `deployment.json` matches `b1010f807`.
>
> Later update: PR #1527 merged and adds the price/risk/volume descriptive
> samples (`ret_5d`, `ret_3d`, `std_ret_20d`, `volume_vs_ma_20d`); four-factor
> local loopback HTTP smoke is fresh. Remote deployment, real S3 conditional
> writes and shutdown-period update drills remain unauthorized/unexecuted.

## 1. 90-day workstream status

| Workstream | 90-day target from blueprint | Status on this branch | Evidence / next gate |
| --- | --- | --- | --- |
| **P0 Daily publication recovery** | Formal refresh green ≥30 days; cutoff lag ≤1 session; weekly health green; workflow surface clean | **Remote recovery PASS — first green refresh.** Calendar fix merged #1523; BYD paired 2026-12-22 observation restored by rerunning failed prospective jobs `51093794340` (Yahoo rate-limit); system-health test data drift fixed #1525; formal refresh `51132412350` success; PR #1501 merged `b1010f807` (US 2026-12-21 / CN 2026-12-22); Pages deploy `51138456250` success; live `deployment.json` commit=`b1010f807`; issue #1256 closed `current` | Need ≥3 consecutive trading-day green refreshes (1 observed) and continuing weekly health; Twelve Data fallback wired via `${{ secrets.TWELVE_DATA_API_TOKEN || secrets.TEWLVEDATA_API_TOKEN }}` (no external rename required); triage Dependabot separately |
| **Research integrity (CIO/shadow)** | No hard-coded verdict; qualified shadow only receipt-bound; veto provenance enforced; historical artifacts corrected append-only | **Merged in #1523; local artifacts corrected.** 11 brief/shadow governance tests; errata appended to 2026-12-16 local brief/ledgers (originals preserved; idempotent) | Run `scripts/append_cio_errata.py` if artifacts are restored elsewhere; no backfill of old records |
| **Factor Results API v1** | Local formula→snapshot→API, daily batch, private deployment prep | **Local API PASS; merged in #1523/#1527.** Price/risk/volume samples now cover `ret_5d`/`ret_3d`, `std_ret_20d`, `volume_vs_ma_20d`; 4 synthetic snapshots + loopback HTTP smoke all fresh (e.g. `AAPL ret_5d=0.025` rank 2, `MSFT std_ret_20d=0.097934297244` rank 1, `AAPL volume_vs_ma_20d=0.463414634146` rank 2); governed 2026-11-19 slices 87 total/86 eligible/86 valid/1 not_applicable; factor cards added; deployment plan merged #1524 (`deploy/factor_api/DEPLOYMENT_PLAN.md`) | Remote deployment, workflow attachment and external-client test **NOT EXECUTED**; S3 adapter not tested against real bucket; third-party distribution NOT AUTHORIZED; owner decision on Primary/Alternate deployment plan pending |
| **Research quality standard** | Pre-registration, trial registry, DSR/PBO/CPCV/FDR/block bootstrap, no auto promotion | **Module + tests complete; merged in #1523.** Study/Colab specs accept/require `research_protocol_v1`; trial registry records ready/blocked/screened/reused; factor validation report and US x1.3 close-vs-next-open paired reconciliation implemented | Apply protocol to the next real Colab campaign; current L1/L2 outputs remain exploratory; no factor has predictive evidence (`unvalidated_formula`) |
| **Data/storage modernization** | Parquet/DuckDB/Polars + bitemporal PIT; remove binary data from Git | **Bounded brief drafted; implementation NOT AUTHORIZED** (`docs/architecture/data_storage_pit_modernization_brief_2026-12-23.md`); measurement Phase 0 proposed first | Owner decision on Phase 0 measurement vs Phase 0–2 pilot, storage target and Git cleanup scope; current Factor API stays fixed JSON snapshots |
| **Frontend decision-first & payload** | Today brief first/all strategies; lazy sections; route chunks; frozen surfaces demoted | **Bounded brief drafted; implementation NOT AUTHORIZED** (`docs/product/frontend_decision_first_brief_2026-12-23.md`); non-core UI expansion remains frozen by Owner | Owner decision whether to keep freeze or approve measurement/bounded Today optimization; preserve read-only static Pages boundary |
| **Research code simplification** | Archive one-off modules; single evaluation core; ≤15 workflows; complexity budget | **Workflow convergence merged #1524.** 25 → **16** workflow files, budget 25 → 16, 96 stale active registrations disabled (123 → 18 active = 16 main + 2 Dependabot); PR-only contracts folded into `ci.yml`; record `docs/operations/workflow_convergence_2026-12-23.md`. Module archive not executed | Remaining archive backlog needs owner-approved manifest; do not delete sealed evidence memory |

## 2. Health metrics snapshot (local evidence vs remote)

| KPI | Baseline 2026-12-22 | This branch (local) | Next 30-day gate |
| --- | --- | --- | --- |
| Formal refresh consecutive success | 0 days (28 failures) | **1 remote green day** (run `51132412350`, merged `b1010f807`; US 2026-12-21 / CN 2026-12-22; live Pages verified) | 3 consecutive remote green trading days, then 7/30-day observation |
| Weekly health gate | failing (#1520) | remote run `51118167175` green; issue #1520 closed | Next weekly green run (4 shards, 0 failed) |
| Workflow count | 25/25 | **16/16** budget; 123 → 18 active GitHub registrations (16 main + 2 Dependabot) | No new permanent workflow; keep ≤16 |
| Factor API | absent | local read-only API PASS; merged #1523; deployment plan merged #1524; 3 fault/daily test suites; 100-GET no-compute proof | Owner authorization for private deploy; 2 unattended update days with machine off |
| Research attempts | ad hoc, gitignored | append-only trial registry + protocol required for new Colab batches | First pre-registered campaign receipt; no auto promotion |
| Probationary factor evidence | unvalidated | `unvalidated_formula`; descriptive validation module; US x1.3 close-vs-next-open reconciliation 30 usable periods (39 skipped, no imputation) | Untouched holdout/prospective shadow + owner sign-off before any promotion |
| Repository hygiene | 2.09 GiB pack, 13.6k files | no data/evidence committed; private outputs in ignored `artifacts/factor_results` | Separate data-out-of-Git migration brief |

## 3. Decisions / follow-ups

1. **Merged**: #1523 (Factor API/research protocol/CIO governance/calendar fix),
   #1524 (workflow convergence + deployment plan), #1525 (system-health test
   drift fix), and formal refresh PR #1501 (`b1010f807`).
2. **P0 remaining owner follow-ups**: keep the daily refresh green for 3
   consecutive trading days (1 observed) and keep weekly health green;
   `TEWLVEDATA_API_TOKEN` is now supported via workflow fallback without
   external renaming; triage Dependabot alerts separately.
3. **Factor API deployment**: plan merged at `deploy/factor_api/DEPLOYMENT_PLAN.md`
   (private object store + private host systemd + TLS tunnel, separate read/write
   identities); no remote resources created. Owner must choose Primary/Alternate
   before any authorized remote deployment or S3 conditional-write test.
4. **Next 90-day priority**: bounded briefs now drafted for data/Parquet+PIT
   migration (`docs/architecture/data_storage_pit_modernization_brief_2026-12-23.md`)
   and frontend decision-first payload work
   (`docs/product/frontend_decision_first_brief_2026-12-23.md`), both awaiting
   Owner authorization; module archive needs an owner-approved manifest.

## 4. Operating cadence

- **Daily (3 min):** `doctor` / daily brief / freshness; failure receipts triage.
- **Weekly (30 min):** CI health, data cutoffs, trial registry, Factor API
  freshness/deadline status; no grid expansion without pre-registration.
- **Monthly (90 min):** strategy/shadow review, factor validation evidence,
  kill criteria, deployment/revocation drill record.
- **Guardrails:** no live orders, no multi-tenant/SaaS, no new scheduler/second
  registry/second DB, no LLM autonomous promotion, no claims beyond evidence.
