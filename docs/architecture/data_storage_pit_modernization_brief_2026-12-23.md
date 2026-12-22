# Bounded brief — data/storage modernization (Parquet/DuckDB + bitemporal PIT)

Date: 2026-12-23. Status: **brief only — implementation not authorized**.
Boundary: `research_only=true`, `trade_ready=false`. This document requests an
Owner decision and a bounded implementation slice; it changes no registry,
data, evidence, workflow or deployment state.

## 1. Current baseline and why this is deferred

- The repository remains the governed evidence and contract store; ignored
  private `artifacts/factor_results/` holds local Factor API snapshots.
- Factor API v1 intentionally uses fixed precomputed JSON snapshots first
  (87/130 symbols per daily snapshot); Parquet/DuckDB is not yet justified by a
  measured history-query bottleneck.
- Local data-plane workstreams already require observation-cutoff PIT and
  disclose static curated-pool survivorship bias; historical PIT cannot be
  retroactively certified by adding fields later (`ResearchDataSlice` receipts,
  `pit_certified=false` where applicable).

## 2. Problem to solve (measurable)

1. Historical range queries and cross-factor analytics currently scale poorly
   if served from repeated JSON snapshots.
2. Bulk market/event data and derived read models need an external, versioned
   private store with cheaper random access and reproducible rebuilds.
3. Knowledge-time lineage (announced / available / collected / restated) is
   incomplete for historical rows; downstream research must not conflate
   observation cutoff with certified bitemporal PIT.

## 3. Recommended bounded path (owner approval required per phase)

| Phase | Deliverable | Acceptance gate |
| --- | --- | --- |
| 0. Measure | Record current data footprint, query patterns, history range latency and file counts; confirm whether Parquet/DuckDB is needed now | Measured p95 and storage baseline; explicit go/no-go for columnar store |
| 1. Contracts | Freeze a snapshot/event columnar schema and manifest binding (source hashes, schema version, row counts, partition keys, code identity); define dual-read parity contract | Contract fixture + parity tests; no change to existing contracts/registries |
| 2. External snapshot store | Write immutable Parquet snapshots + manifests outside Git through an existing governed batch boundary; read-only adapter for research/API history; keep JSON snapshots as compatibility reference | Byte/row parity against JSON reference; atomic manifest/latest pointer; rollback and corruption tests |
| 3. Bitemporal PIT | Add event-time and knowledge-time fields with explicit availability and restatement lineage; point-in-time resolver fails closed when knowledge time is unknown | Replay test: as-known-at queries reproduce historical slices; no retrospective certification |
| 4. Repository hygiene | Move bulk binary/derived files out of Git through a governed archive manifest, retaining sealed evidence references and history; no deletion of historical contracts/evidence | Archive manifest + checksum verification + restore drill; repository size/checkout-time improvement |

## 4. Non-goals and guardrails

- No new permanent database service, scheduler, registry or evaluator; reuse
  existing governed storage/publication boundaries and the 16/16 workflow budget.
- No bulk rewrite of models, strategy registry or Factor API contracts in one
  step; no deleting sealed historical evidence or rewriting past receipts.
- No private data into public Git/Pages/CI artifacts; no vendor redistribution
  without source-license and audience review.
- No claim that adding timestamps today certifies historical PIT.

## 5. Owner decisions requested

1. Approve Phase 0 measurement only, or Phase 0–2 bounded pilot?
2. Select private storage target (existing private object store vs private host
   filesystem) and retention/backup policy.
3. Confirm whether CN130/US87 event history may be migrated first, and whether
   bulk Git cleanup is in scope for the same slice.
