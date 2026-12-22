# Bounded brief — frontend decision-first payload and route optimization

Date: 2026-12-23. Status: **brief only — non-core frontend expansion remains
frozen by Owner direction (2026-12-16)**. This document is decision input; it
authorizes no UI implementation, publication change or new runtime path.
Boundary: `research_only=true`, `trade_ready=false`.

## 1. Current baseline

- PR #1357 established four task destinations: Today default (`/app`), Formal
  Strategies (`/strategies`), Research Lab (`/research`), and operations-only
  System (`/system`). The public site remains a read-only static Pages build;
  protected current-operations data stays on the existing private runtime
  access plane and is not copied into public Pages.
- Formal strategy evidence, freshness/blocker display and historical
  projection identities remain authoritative; public strategy-operations shells
  intentionally omit private holdings/targets/decision provenance.
- The 2026-12-22 diagnostic blueprint suggests decision-first Today content,
  lazy sections, route-level code splitting and demoting frozen surfaces. These
  are performance/usability proposals, not a change to the research-only
  boundary.

## 2. Problem to solve (measurable)

1. Today view should surface the current brief/strategy freshness/blockers
   before secondary detail, without requiring new backend endpoints.
2. Initial payload/JS may include sections or routes not needed for the first
   decision; measure bundle sizes and route chunking before changing layout.
3. Frozen/non-core surfaces should stay visually secondary and must not be
   reactivated as parallel product paths.

## 3. Bounded implementation proposal (only after Owner lifts freeze)

| Step | Deliverable | Acceptance gate |
| --- | --- | --- |
| 0. Measure | Record route bundle sizes, first-load payload, render timing, section sizes and mobile-width behavior on the current static build | Baseline metrics attached; no code change |
| 1. Today decision-first order | Reorder existing Today sections so brief/freshness/blockers precede detail; keep exact evidence links/Cutoff labels | Existing route tests + visual/browser checks; no new data source |
| 2. Lazy/secondary sections | Load non-critical detail sections on demand within existing routes; preserve static export/Pages constraints | Build/type tests; route chunks measured; no private payload leakage |
| 3. Frozen surfaces demotion | Reduce visual prominence of Racetrack/RDI or non-core links without removing required existing exceptions | Frontend contract tests; research/private boundaries intact |

## 4. Non-goals and guardrails

- No public exposure of private holdings, target weights, trades, decision
  reasons or Factor API private results.
- No new navigation destination, backend endpoint, scheduler, database, live
  signal, order path, multi-tenant auth or Pages deployment path.
- No change to active strategy identities, formal release atomicity or
  `research_only=true`/`trade_ready=false` labels.
- No reactivation of retired Research Studio, standalone research explorer or
  historical runtime paths.

## 5. Owner decisions requested

1. Keep the current frontend freeze, or approve Step 0 measurement only?
2. If unfrozen, approve Step 1–2 (performance/decision-first Today) as one
   bounded PR, with Racetrack/RDI demotion handled separately only on request.
3. Confirm which existing frontend checks constitute acceptance (static build,
   route/payload budgets, browser evidence, zero-leakage check).
