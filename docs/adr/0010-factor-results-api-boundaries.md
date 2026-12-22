# ADR-0010: Factor Result API v1 — one codebase, three execution boundaries

## Status

Accepted for local implementation (2026-12-22). Personal Go-Live boundary
unchanged: `research_only=true`, `trade_ready=false`. No remote deployment,
publication, new scheduler, second evaluator or second database is authorized
by this ADR.

## Context

The research workspace produces governed data slices, factor definitions and
hash-bound receipts, but external consumers currently need the research
environment. A read-only factor result API is needed so an authorized private
program can query a factor's latest completed-session values, cross-sectional
ranks, coverage and evidence identity by stable IDs. Research definitions,
evidence and publication authority must stay separate.

## Decision

Use one repository with three explicit execution boundaries. Each boundary has
one owner for each authority:

| Boundary | Runs where | Owns | Must not do |
| --- | --- | --- | --- |
| **Research** | local / Colab study workspace | Hypothesis pre-registration, study specs, evidence receipts, validation status; factor definitions remain owned by `configs/factor_catalog.yaml` + `configs/factor_libraries/*.yaml` + `src/factors/library.py` | Publish values, approve its own audience, serve HTTP |
| **Batch publication** | governed local/CI batch after selected-pool data refresh succeeds | Immutable snapshot objects, manifests, revisions, failure receipts, publication pointers; may only read definitions/evidence through the allowlist | Run model search/retraining/full backtests, write factor formulas, change strategy ledgers, bypass coverage/cutoff gates |
| **Read-only API** | private runtime (standalone ASGI route) | Authentication, audience/revocation checks, request-time freshness, whitelisted read responses, pagination/rate limits | Import pandas/Qlib/models/market SDKs or research credentials, compute factors, read strategy holdings, write store objects |

### Authority ownership

- **Definitions**: existing canonical factor library (`configs/factor_libraries/ohlcv.yaml`)
  loaded through `src/factors/library.py`; `implementation_hash` is the immutable
  definition identity. The publication allowlist only references IDs, immutable
  versions, definition hash, market/pool version, research receipt digest,
  audience, update deadline and approval record — it never copies a formula.
- **Evidence**: existing research receipts normalized per `src/factors/evidence.py`
  and `governance.py`. First-sample evidence is an immutable descriptive receipt
  with status `unvalidated_formula`; it is not alpha evidence. Evidence status,
  publication authorization and data freshness are three separate fields.
- **Publication pointer**: `factor_api/publication_allowlist.json` names what is
  allowed to be published and to whom. The batch publisher owns snapshot
  objects/manifests/pointers in a private store; only the publisher writes.
  The API holds read-only credentials to the same store. The strategy operations
  tables/RLS and holdings-read permissions are **not** reused for factor access;
  factor access uses its own audience policy and token hashes.

### Storage and serving boundaries

- Storage uses content-addressed immutable payloads/manifests, per
  factor/version/pool snapshot receipts, atomic latest pointers, failure
  receipts and audit records. Local filesystem is the reference backend; a
  private object-store adapter (S3-compatible, lazy optional client) is provided
  for authorized deployments. No second database or daemon scheduler is added.
- The API is a dependency-free ASGI callable (`src/factor_api/app.py`) with a
  stdlib read-only client and OpenAPI document. Fixed snapshot JSON is sufficient
  for 87/130-name pools; Parquet/DuckDB history is deferred until a measured
  history-query need exists.
- Authentication happens before any cache or store read. Tokens are carried
  only in `Authorization: Bearer …`, never URLs or logs; revoked tokens or
  audiences fail closed with 403; private responses use
  `Cache-Control: private, no-store`.
- Daily updates reuse existing Actions/calendar scheduling and a selected-pool
  refresh-success step; the workflow budget remains 25/25 (no new workflow is
  added in this slice). No remote step is claimed verified until authorized
  evidence exists.

## Consequences

- Adding a factor version requires only an allowlist reference, an approval
  record, a research receipt and, if its implementation family is new, a batch
  implementation adapter; routes and HTTP contracts stay unchanged.
- Research can never publish by itself; the API can never calculate or repair
  data; an old batch task cannot roll back a newer pointer; corrections create
  new revisions and history is filtered by `known_at` publication time.
- Cross-market separation is enforced by pool/market identity in the allowlist,
  snapshot manifest and API lookup; symbols from another market are 404.
- This ADR does not authorize third-party redistribution. External distribution
  requires separate source-license, audience, revocation and quota review.
