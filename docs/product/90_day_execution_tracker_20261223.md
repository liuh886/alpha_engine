# Alpha Engine 90-day execution tracker — PM update 2026-12-23

> Working coordination record. Baseline: branch `feat/factor-api-v1-20261222`
> from `main` `ffc4c34c`; source direction: 2026-12-22 diagnostic blueprint
> (local `artifacts/reviews/alpha-engine-blueprint-2026-12-22.html`) and the
> Factor API v1 implementation plan. Boundary: `research_only=true`,
> `trade_ready=false`. This record changes no registry, workflow, evidence or
> production state; remote observations are marked explicitly.

## 1. 90-day workstream status

| Workstream | 90-day target from blueprint | Status on this branch | Evidence / next gate |
| --- | --- | --- | --- |
| **P0 Daily publication recovery** | Formal refresh green ≥30 days; cutoff lag ≤1 session; weekly health green; workflow surface clean | **Local code fix only; remote NOT verified.** Root cause found and preview calendar aligned to XNYS; E741 + snapshot consumer test fixed; 25/25 workflow budget unchanged; Dependabot diagnosed separately | Formal refresh separate commit `506c9784`; issue #1256 still requires real refresh run + 3 consecutive green days + Pages verification; weekly health #1520 needs remote run; owner must authorize PR/merge and secret rename (`TEWLVEDATA_API_TOKEN` typo exists in GitHub secrets; no value read) |
| **Research integrity (CIO/shadow)** | No hard-coded verdict; qualified shadow only receipt-bound; veto provenance enforced; historical artifacts corrected append-only | **Local implementation complete; local artifacts corrected.** 11 brief/shadow governance tests; errata appended to 2026-12-16 local brief/ledgers (originals preserved; idempotent) | Merge after review; run `scripts/append_cio_errata.py` if artifacts are restored elsewhere; no backfill of old records |
| **Factor Results API v1** | Local formula→snapshot→API, daily batch, private deployment prep | **Local API PASS**; synthetic six-session `AAPL=0.025` rank 2; governed 2026-11-19 slice 87 total/86 eligible/86 valid/1 not_applicable; live loopback HTTP smoke 50 GET median 17.0 ms/p95 32.4 ms; no pandas/Qlib in online import graph; 100 GETs read-only | Batches B/C/D committed; remote deployment, workflow attachment and external-client test **NOT EXECUTED**; S3 adapter not tested against real bucket; third-party distribution NOT AUTHORIZED |
| **Research quality standard** | Pre-registration, trial registry, DSR/PBO/CPCV/FDR/block bootstrap, no auto promotion | **Module + tests complete.** Study/Colab specs accept/require `research_protocol_v1`; trial registry records ready/blocked/screened/reused; factor validation report and US x1.3 close-vs-next-open paired reconciliation implemented | Apply protocol to the next real Colab campaign; current L1/L2 outputs remain exploratory; no factor has predictive evidence (`unvalidated_formula`) |
| **Data/storage modernization** | Parquet/DuckDB/Polars + bitemporal PIT; remove binary data from Git | **Not started** (blueprint P2; deferred behind Factor API local slice) | Needs separate bounded brief; current Factor API intentionally uses fixed JSON snapshots first (no new storage engine) |
| **Frontend decision-first & payload** | Today brief first/all strategies; lazy sections; route chunks; frozen surfaces demoted | **Not started** (blueprint P2/P3; owner froze non-core UI expansion) | Separate frontend brief; preserve read-only static Pages boundary |
| **Research code simplification** | Archive one-off modules; single evaluation core; ≤15 workflows; complexity budget | **Partially advanced** (Factor API add is isolated; no new workflow; new modules documented). Archive/consolidation not executed | Needs owner-approved archive manifest; do not delete sealed evidence memory |

## 2. Health metrics snapshot (local evidence vs remote)

| KPI | Baseline 2026-12-22 | This branch (local) | Next 30-day gate |
| --- | --- | --- | --- |
| Formal refresh consecutive success | 0 days (28 failures) | 0 remote (code fix only) | 7 consecutive remote trading days after authorized merge |
| Weekly health gate | failing (#1520) | targeted local: **153 passed** + ruff green | Remote weekly run green (4 shards, 0 failed) |
| Workflow count | 25/25 | 25/25 (no workflow changed) | No new workflow; retire/merge only with owner review |
| Factor API | absent | local read-only API PASS; 3 fault/daily test suites; 100-GET no-compute proof | Owner authorization for private deploy; 2 unattended update days with machine off |
| Research attempts | ad hoc, gitignored | append-only trial registry + protocol required for new Colab batches | First pre-registered campaign receipt; no auto promotion |
| Probationary factor evidence | unvalidated | `unvalidated_formula`; descriptive validation module; US x1.3 close-vs-next-open reconciliation 30 usable periods (39 skipped, no imputation) | Untouched holdout/prospective shadow + owner sign-off before any promotion |
| Repository hygiene | 2.09 GiB pack, 13.6k files | no data/evidence committed; private outputs in ignored `artifacts/factor_results` | Separate data-out-of-Git migration brief |

## 3. Decisions requested from the Owner

1. **Review/merge this branch** (or cherry-pick commits A/formal/B/C/D separately)
   through the normal PR/CI path; nothing has been pushed or merged.
2. **Approve P0 recovery run**: merge calendar fix, dispatch formal refresh,
   verify 3 consecutive trading days + Pages, close #1256 only with real evidence;
   fix weekly health #1520 remotely; rename the misspelled Twelve Data secret
   externally and verify Dependabot separately.
3. **Decide Factor API scope**: keep local-only, or authorize a private loopback/
   intranet deployment with separate reader/writer identities, TLS gateway,
   private object store and an existing-workflow step (budget 25/25 means a
   workflow must be modified, not added).
4. **Decide next 90-day priority**: data/Parquet+PIT migration and frontend
   decision-first work require separate bounded briefs; do not mix them into
   the Factor API/ops recovery PR.

## 4. Operating cadence

- **Daily (3 min):** `doctor` / daily brief / freshness; failure receipts triage.
- **Weekly (30 min):** CI health, data cutoffs, trial registry, Factor API
  freshness/deadline status; no grid expansion without pre-registration.
- **Monthly (90 min):** strategy/shadow review, factor validation evidence,
  kill criteria, deployment/revocation drill record.
- **Guardrails:** no live orders, no multi-tenant/SaaS, no new scheduler/second
  registry/second DB, no LLM autonomous promotion, no claims beyond evidence.
