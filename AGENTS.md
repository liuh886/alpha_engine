# Alpha Engine: Agent Architecture

Start here: [current product and local Agent handoff](docs/product/strategy_console.md#local-agent-start-here).
The maintained product combines governed local CLI research with the read-only
four-strategy Console for one operator (accepted ADR-0003). Older task boards,
Research Studio route lists and capability matrices are historical records;
they do not authorize restoring retired runtime paths. Direction A release
acceptance work is tracked in #1278, #1277, #1279, #1282 and #1281; merged
architecture PR #1276 defines the A0–A7 proposal but does not establish a
completed release or A7 approval.

## 2026-12-16 Owner direction: Personal Go-Live & Dual-Track Alpha Mining

Owner approved **Personal Go-Live** on 2026-12-16:
- Freeze multi-role commercialization release gates (multi-tier A4 auth matrices, manual 20-day A1 signoff rituals) and freeze non-core frontend expansion (Racetrack/RDI/UI polish).
- Maintain the single-operator Personal Go-Live loop: 3 active daily strategies (`QQQ Rotation v4.3`, `US x1.3`, `BYD v1.3`; `CN_27 V1.3` remains contract-frozen) running on existing GitHub Actions + read-only Pages Console, preserving `research_only=true` and `trade_ready=false`.
- Focus active research & Colab capacity on **parallel dual-track alpha factor & model discovery** using already-ready profiles:
  - **Track A (US87)**: `us_selected_price_plus_fundamentals_v1` + `us_selected_ohlcv_factors_v1` to challenge and iterate `US x1.3`.
  - **Track B (CN130)**: `cn_selected_alpha158_v1` + `cn_selected_price_plus_fundamentals_v1` to screen orthogonalized OOS factors and cross-sectional models.

Record: [Personal Go-Live decision record](docs/product/personal_go_live_2026-12-16.md).

## 2026-11-02 frontend Owner decision (PR #1357)

Owner selected **A: Decision-first Investment Research Workspace**.
PR #1357 (merged 2026-11-03) implements the concrete frontend
architecture: Today default (`/app`),
Formal Strategies comparison (`/strategies`), independent Research Lab (`/research`
for Racetrack + RDI), and operations-only System (`/system`). The older *two
primary navigation destinations* guideline below records the prior product scope;
it is superseded by the four task-based destinations established by PR #1357.
Existing formal strategy evidence, current-operations entitlement, and
localhost-only Racetrack boundaries remain unchanged; this architecture does
not authorize trade execution, RDI forecast release, or publication of
private research artifacts.

Handoff: [A-first frontend architecture](docs/product/frontend_reference_first_architecture_handoff_2026-11-02.md).

## Lightweight operating governance

### 2026-12-11 Owner direction: Colab-first heavy computation

2026-12-12 refinement. Keep small studies and fast checks local. Assess the
remaining compatible trials together, including setup, transfer, checkpoint and
cleanup time. Prefer one bounded session for a worthwhile batch, reusing the
environment and frozen inputs. Skip verified completed trials. Use the existing
batch runner for eligible batches, never one fresh VM per parameter combination.
See the placement policy below for the offline estimate.

For future authorized model development and complex data processing, prefer
Colab as the execution location. Keep the local Agent responsible for development,
lightweight checks, task/spec and source freezing, evidence validation and review.
Model fitting/tuning, large factor materialization, historical panel transforms
and batch research replays should use the existing Colab execution path when
inputs are qualified and the workload fits the runtime. Keep latency-sensitive
daily operations and the read-only console on their existing operating paths.

Use the existing Study Workspace, cloud exchange, batch/shard and checkpoint
contracts; do not create a second evaluator, registry or permanent scheduler.
An authorized bounded job may use the official Colab CLI from this computer
instead of requiring a manually opened notebook. This supersedes the
manual-notebook-only execution-location restriction in the 2026-11-12 sharding
note; its source, research, checkpoint and independent-review gates still apply.
Choose CPU/GPU from actual implementation support, a small representative
measurement and the job's resource budget. Preserve completed work outside the
ephemeral VM, validate returned results, and release the session when done.

See [Colab compute placement policy](docs/architecture/colab_compute_policy_2026-12-11.md)
for workload placement, implementation status and the next integration slice.

User-directed priority (2026-10-03): keep Alpha Engine simple, responsive and
useful for research decisions. Optimize for a reliable existing operating loop
before expanding models, factors, dashboards or infrastructure.

User-directed scope reduction (2026-10-21): make the existing four-strategy
research and monitoring loop the product. The maintained console has only
Overview, strategy detail and Operating Status; Overview and Status are its two
navigation destinations. New features must directly serve that loop and replace
an existing path when possible. Marketing, referrals, PWA/offline, local
ZIP/preview browsing, standalone research exploration and browser policy editing
are retired. Historical evidence and server-enforced current-operations access
remain. Do not reactivate retired paths as fallback readers.

User-directed correction (2026-10-24): instrument detail and historical model
buy/sell markers are maintained strategy-explanation features. Restore linked
instrument drill-down from formal holdings/trades/attribution, using governed
price evidence and exact formal model identities. This exception does not
restore a standalone research explorer, retired models, or public current signals.

User-directed RDI product work (2026-10-24): expose the dated RDI research
readiness and source-bound descriptive evidence within Operating Status.
Keep its data blockers separate from active strategy health; no new navigation,
uncalibrated score, live signal or strategy registration is authorized by this view.

User-directed Racetrack frontend (2026-10-28): expose precomputed NAV,
published Top 10 and Runner details within the existing Overview. Keep the
two primary navigation destinations and the four-strategy monitor. Local
research projections use a loopback-only read boundary on the existing Vite
server; they are not copied to public Pages or treated as current strategy
operations. Opening the view never evaluates a runner or refreshes a provider.
Racetrack publication contracts remain the calculation and evidence authority.
User-directed #1312 Phase A adds an explicit US87 pool-index racer opt-in under
the [first-season v2 contract](docs/architecture/racetrack_first_season_v2.md).
It shares one replay with the internal benchmark and retains private hash-bound
Q evidence. It does not admit formal-derived variants, enable CN racers, settle
a month, change formal identities or certify source/PIT readiness.

- Core value: refresh required data, evaluate due strategies, explain the
  evidence-bound result and expose freshness/blockers in one current view.
- The active strategy registry, selected-pool/reference registries, frozen
  contracts and existing evidence stores remain the authorities. Reuse them;
  do not add a parallel registry, evaluator, scheduler or state database.
- Separate daily observation from heavy research. Retraining, full-history
  replay and broad factor scans run only when their declared contract requires
  them; a status read or unchanged decision must not initiate them.
- Refresh incrementally and reuse verified inputs at an exact cutoff and
  identity. Load provider/model dependencies only when that operation needs them.
- Prefer existing commands and fewer permanent workflows. The workflow budget
  in `.github/ci-policy.json` is a ceiling, not a target; retire a replaced path
  rather than add wrappers or compatibility routes.
- Scope a blocker to its affected contract. Keep independent valid evidence
  readable with its actual cutoff. Preserve the existing atomic formal release
  boundary; never label retained or stale evidence as freshly published.
- Keep compact manifests, decisions and failure memory durable. Treat indexes,
  consumer projections and caches as disposable; avoid copying full datasets
  into each consumer or run when verified source references suffice.
- Simplify only after checking callers and evidence dependencies. Remove unused
  runtime paths with affected tests; preserve sealed evidence and failed research.
- Assess changes by decision usefulness, manual interventions, elapsed runtime
  and permanent complexity. Passing isolated tests alone is not operating closure.

Implementation and acceptance rules live in
[`docs/architecture/repository_data_convergence.md`](docs/architecture/repository_data_convergence.md#lightweight-operating-contract).
This priority does not weaken the selected-pool readiness gates or the
`research_only=true`, `trade_ready=false` boundary below. Independently scoped
research remains permitted under the parallel work policy.

## 0. Current Active Program

Alpha Engine is research-only. The current active program is to complete the
model-ready data plane for the user-approved selected universes:

- US candidate pool: `configs/research_universes/us_selected_equities_v2.yaml`
  with 87 equities;
- CN candidate pool: `configs/research_universes/cn_selected_equities_v3.yaml`
  with 130 equities;
- selected-pool governance:
  `configs/pools/selected_pool_registry_v1.yaml`;
- reference instruments:
  `configs/pools/reference_instrument_registry_v1.yaml`.

The next model cycle may train and evaluate specifically on these fixed selected
pools. Full historical index-membership reconstruction is not a prerequisite for
this contract. Listing, delisting, suspension, tradability, data availability and
execution-time boundaries remain mandatory.

Approved ETFs and indices may provide benchmark, regime, risk-budget, relative
factor or explicitly authorized portfolio context. They remain separate from the
candidate cross-section. An index and an ETF tracking that index are distinct
instruments, and an executable ETF requires explicit strategy authorization.

The active data workstreams are:

1. reusable point-in-time fundamental coverage for US 87 and CN 130;
2. reusable corporate-action, adjustment and lifecycle coverage;
3. a governed proprietary and public formula-factor library;
4. machine-readable readiness gates before model training.

The former 23-name US daily-bar fundamental path remains a valid
strategy-specific narrow contract. It is no longer the only permissible research
path and must not silently replace the selected US 87 model pool.

Complexity and truth controls:

1. Build reusable provider adapters, event stores and incremental scripts rather
   than company-specific spreadsheets or one-off parsers.
2. Do not silently drop a selected candidate, substitute another security,
   forward-fill unavailable statements, or mix raw and adjusted prices.
3. Keep candidate and reference instruments role-separated and market-isolated.
4. Bind pool, reference, provider, fundamental, corporate-action and factor
   identities into every authoritative run manifest.
5. Imported public factors begin as unvalidated formulas; they are not bulk
   promoted or assumed effective.
6. Preserve failed factors and data blockers as cumulative research memory.
7. Do not tune model parameters, factor definitions, costs or pool membership
   after observing the same evaluation evidence.

Older OHLCV rankers, state machines, factor scanners and dashboard workflows are
retained as historical or diagnostic capabilities. They are not automatically
reactivated by the data-plane program.

The former low-turnover Decision Desk, focus-watchlist and hierarchical/small-pool
rotation runtimes and their dedicated workflows are retired. Their historical
contracts, results and failed evidence remain; removed source revisions are
recorded in `scripts/archive/ARCHIVE_MANIFEST.json`. Shared data adapters,
selected-pool gates and active decision/publication paths remain maintained.
Historical documentation does not authorize restoring retired code.

### Parallel work policy

The active program sets the authority for model-readiness claims; it is not an
exclusive repository lock. Independently scoped strategy experiments,
diagnostics and frontend improvements may continue in parallel when they:

1. use their own frozen contract and artifact namespace;
2. remain path-scoped and do not rewrite active-program evidence;
3. preserve `research_only=true` and `trade_ready=false`;
4. do not claim to satisfy a selected-pool readiness gate without the required
   manifest-bound evidence; and
5. coordinate changes to shared contracts or runtime modules through their
   existing tests and governance checks.

Parallel work does not need to pause merely because the active data-plane
program has an open blocker. A blocker limits the claims and promotion path of
the affected workstream, not unrelated research or product work.

## 1. Agent Runtime

The agent system uses a single unified **ResearchAssistant**. An **AgentRouter**
provides a thin dispatch facade.

| Component | Role | Location |
| :--- | :--- | :--- |
| **ResearchAssistant** | Unified research, risk, governance, and architecture assistant | `src/agents/research_assistant.py` |
| **AgentRouter** | Thin task-dispatch facade | `src/agents/agent_router.py` |

The former Alpha, Risk, Governance, and Developer agents are conceptual roles,
not separate runtime agents.

## 2. Operating Protocol

For the current program:

1. **Identity resolution**: load the exact selected pool and reference registry,
   verify hashes, aliases, lifecycle boundaries and market isolation.
2. **Source build**: refresh source-bound price, fundamental and
   corporate-action data through reusable incremental adapters.
3. **Coverage audit**: report every selected symbol, missing field, conflict,
   availability boundary and factor applicability status.
4. **Factor build**: compute only versioned catalog factors whose required fields
   and lags are satisfied.
5. **Training gate**: open a model experiment only when its declared coverage,
   label, benchmark, cost and evidence contracts pass.
6. **Evidence run**: execute the frozen model and portfolio contract without
   post-result membership, factor or parameter substitution.
7. **Decision**: write a manifest-bound supported/not-supported result and retain
   the full failure record.

All outputs remain `research_only=true` and `trade_ready=false`. No agent may
send orders or describe diagnostic outputs as live trading recommendations.

## 3. Documentation Authority

- `AGENTS.md`: current operating route and complexity limits.
- `DESIGN.md`: long-lived design and historical decision record.
- `configs/pools/selected_pool_registry_v1.yaml`: default candidate-pool
  governance.
- `configs/pools/reference_instrument_registry_v1.yaml`: ETF/index identity and
  role governance.
- frozen YAML contracts: authoritative factor, source, pool, portfolio and
  evidence definitions.
- Issue #282: completed model-ready data-plane foundation and scope record.
- Issue #324: current selected-pool event population and coverage evidence.
- Issue #325: current canonical VWAP and Alpha158 materialization evidence.
- `docs/ci-governance.md`: path-scoped parallel-work and workflow-tier rules.

Historical claims in older files do not override the current research-only
boundary or the active-program rules above.
