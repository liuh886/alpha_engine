# Alpha Engine Strategy Console

Status: active focused-core product contract, effective 2026-10-21 by user direction.

2026-11-02 Owner decision: **A / Decision-first Investment Research Workspace** as the primary frontend architecture.
PR #1357 implements the four task-oriented destinations: Today (`/app`), Strategies (`/strategies`),
Research Lab (`/research`), and System (`/system`), alongside Instrument Detail (`/securities/:market/:symbol`).
The older two-destination notes below are historical records superseded by this architecture. Source,
permission, model registration, data cutoffs, and release gates are strictly unchanged.
This frontend workspace does not constitute Gate A7 GO, live execution capability, or uncertified signal release.
See frontend_reference_first_architecture_handoff_2026-11-02.md.

2026-10-24 user direction: retire CN x1.2 from the active registry, publication
catalogs and scheduled evaluation adapters. The maintained fleet now has four
strategies. Frozen contracts, historical bundles and failure evidence remain
available for audit and do not authorize reactivation.

Chart presentation follows [Strategy chart quality](chart_quality.md).

## Local Agent start here

### Research allocation from 2026-12-26

Plan ten engineering days as follows. Review actual time and receipts weekly.
These are targets, not measured usage.

| Days | Work | Exit evidence |
| --- | --- | --- |
| 7 | US87 and CN130 hypothesis testing on Colab | Pre-registered comparison, dated return receipt, cost-matched baselines and a recorded rejection or independent validation |
| 2 | Incremental data and read-only API | Exact cutoff, lifecycle exclusions, fresh authenticated read and failure isolation |
| 1 | Console | Explain an existing result with dates, benchmark and uncertainty. No browser-triggered experiments |

### Decision review · 2026-12-29

For the next ten engineering days, prioritize one question. Does the existing
US x1.3 selection add value over simple 20-session momentum when both portfolios
can be formed at signal time and measured at the next open? Keep CN130 as the
unchanged replication track. Keep daily operations running. Defer new feature
sweeps, model tuning and additional Console views.

* Research (7 days). Start with an eligibility audit. On the 2026-11-19
  US x1.3 archive, 37 of 67 mature signal dates from 2024-01-31 through
  2026-10-23 contain a positive target without a reference price. The
  2026-12-24 archive has 39 such dates on the same grid. Inspect each vintage
  separately. The historical evaluator redistributes missing forward returns
  across surviving names while charging turnover on intended weights. Preserve
  those traces. Do not use them to certify executable performance.
* First deliverable is a separately identified, frozen comparison. Require
  signal-time lifecycle, valid lookback and sector eligibility before ranking.
  Never use future quote availability to choose replacements. Fail an
  unfillable rebalance, record missing exits and gaps, and explain every
  difference between charged and held weights. Compare with the same 15-name,
  four-per-sector mandate, the same opening prices and symmetric costs. Keep
  QQQ separate. Stop if coverage or reconstruction fails. A retrospective
  survivor only earns consideration for a new prospective test.
* Operations (2 days). Record time of availability, missed observations and
  the market affected. Prioritize issues that lose prospective evidence or
  misrepresent results. No backdated credit.
* Console (1 day). Identify the limitations of the affected trace wherever
  compared. Avoid new performance claims. Review time spent, usable paired
  windows and the decision changed at the end of this cycle.

The reserved US87 interval contains at most three non-overlapping 20-session
open-to-open outcomes with both signal and exit inside the interval, and at
most two with a signal on or after protocol registration. These are calendar
bounds. Keep the seal and all rejection rules intact. Do not count overlapping
observations as independent confirmations.

Today compares historical results over one month, three months or one year.
Require full horizon coverage and a benchmark wealth observation on every
strategy date. Exclude frozen traces from this comparison and retain them in
Strategies. Keep the Research Lab as the only Racetrack renderer.

Keep the US87 risk-adjusted momentum holdout sealed through 2027-02-26.
The CN130 residual and US87 filing protocols use previously observed history.
The two-market volatility study measures the ordering of future risk. It has
no return target. None of these historical screens certifies an untouched
sample or authorizes a publication. A fresh descriptive snapshot can still
have unknown predictive value. Use the existing private allowlist and require
evidence review and explicit approval for any change in status.

### Reproduce a frozen research screen

Read the existing private study receipt before launching any compute. Inspect
the append-only trial registry under `artifacts/research_studies` and the
protocol under `configs/research_protocols`. Do not re-run completed trials
or change their thresholds. Only prepare a missing, approved private exchange
from a clean checkout with the governed slices at the exact cutoff.

```sh
uv run python -m scripts.prepare_residual_study "$EXCHANGE" --approved-private-copy --study "$STUDY"
```

Use `cn130_residual_quality_v1_20261227` or `us87_filing_changes_v1_20261227`.
Choose an empty exchange directory outside the checkout. Keep both printed
digests on the operator machine. In a bounded Colab CPU session use
`colab-operator` to upload only the two reviewed archives to `/content`.
Pass the locally recorded digests to the worker.

```sh
colab exec -s "$SESSION" -f scripts/residual_study_worker.py --env AE_INPUT_SHA256="$INPUT_HASH" --env AE_RUNTIME_SHA256="$RUNTIME_HASH"
```

The cross-sectional delay study tests lagged market, sector and own
returns on the same previously observed history. Its two markets are
separate replication checks. The pre-registered exchange hashes are fixed.
Keep the original verified archives as `us.zip` and `cn.zip`. To package
only the reviewable code and pinned protocols for a missing paired run,
choose a new directory outside the checkout and use

```sh
uv run python -m scripts.prepare_residual_study "$EXCHANGE" --approved-private-copy --study paired_runtime
```

Upload `runtime.zip` and only the sealed files required for the chosen study.
Each uploaded file has an independent local SHA-256 passed to the worker.
Use `AE_RUNTIME_SHA256` for the runtime, `AE_US_SHA256` for `us.zip`,
`AE_CN_SHA256` for `cn.zip`, and `AE_CASH_SHA256` for `cash.json`.
Each original exchange is also pinned by the frozen study protocol.
Set `AE_STUDY` according to the table. The standalone original residual
worker still uses `AE_INPUT_SHA256` and writes `result.json`.

| AE_STUDY | Sealed inputs | Result in /content |
| --- | --- | --- |
| volatility_transfer | US, CN | volatility.json |
| delay_transfer | US, CN | delay-results.json |
| volume_surprise | US, CN | volume-results.json |
| gap_reversal | US, CN | gap-results.json |
| market_asymmetry | US, CN | asymmetry-results.json |
| volatility_state | US, CN | state-results.json |
| filing_timeliness | US | timing-results.json |
| peer_profit | US | peer-results.json |
| annual_cash | US, cash | cash-results.json |
| joint_cash | US, cash | joint-results.json |

The worker's `paired_studies()` drives both local packaging and Colab dispatch.
The two cash studies additionally require the exact private SEC extract identified
by `sample.cash_sha256`. Do not reconstruct it from a newer feed. The joint
study compares two expanding fits on identical names and dates. Report the
paired change in rank IC and the paired net return after double costs. The price
control cannot replace a rejected challenger. Incomplete opens at a shared
turnover boundary can invalidate both adjoining labels. The fixed pools and
historically reconstructed company filings limit all claims. A positive
historical test would still need independent confirmation.

On a connection loss check for the result before retrying.
Compare remote and local digests, verify the protocol, cutoffs, complete
variant set and flags, then record each outcome with
`src.research.trial_registry.record_trial_attempt`. Keep inputs, ledgers,
failed tests and reports in private storage. Release the session. Never
copy these files to Pages or the public repository.

### Operating boundary

The product serves one operator in two complementary modes: governed local CLI
research and this read-only four-strategy Console. The accepted
[single-user ADR](../adr/0003-single-user-local-quant-research-platform.md)
does not relax existing account entitlements or server-enforced current-data
access. Local research is supported; the retired browser research IDE is not.

Read these authorities before changing code:

1. [AGENTS.md](../../AGENTS.md): current scope, selected-pool gates and research-only boundary.
2. This contract and [actual routes](../../qlib-dashboard/src/routes.ts): maintained browser journeys.
3. [Strategy registry](../../configs/strategies/registry.json) and
   [formal catalog](../../data/research/formal_model_runs/catalog.json): exact active identities;
   selected-pool/reference registries and frozen contracts remain their own authorities.
4. [Lightweight operating contract](../architecture/repository_data_convergence.md#lightweight-operating-contract),
   [recovery runbook](../operations/decision_loop_recovery_2026-10-03.md) and
   [access boundary](../architecture/frontend_access_control.md): freshness, failures and protected reads.
5. [Local setup and verification](../../README.md#本地运行) and
   [CI governance](../ci-governance.md): existing CLI and release checks; no extra scheduler or state store.

Current delivery order and task disposition live in the
[maintained execution plan](next_stage_execution_plan.md#11-2026-11-01-远端任务收敛).
For an implementation handoff, use the [scoped work packages and acceptance
commands](next_stage_execution_plan.md#12-接手-agent-的执行细则2026-11-01).

Direction A acceptance is tracked by W0 [#1278](https://github.com/liuh886/alpha_engine/issues/1278),
W1 [#1277](https://github.com/liuh886/alpha_engine/issues/1277), W1b/W2
[#1279](https://github.com/liuh886/alpha_engine/issues/1279), W3
[#1282](https://github.com/liuh886/alpha_engine/issues/1282), then W4
[#1281](https://github.com/liuh886/alpha_engine/issues/1281). Work one scoped Issue
per branch/PR from current main. Attach positive and negative evidence, exact
SHA/cutoffs and PASS/FAIL/BLOCKED/NOT_TESTED results. Actual operating sessions,
live permission tests, independent research replay and owner release approval
cannot be replaced by fixtures or green CI. The detailed A0–A7 proposal is recorded in merged [PR #1276](https://github.com/liuh886/alpha_engine/pull/1276).

[TASKS.md](../../TASKS.md), [old product vision](../product_vision.md) and
[Research Studio capability matrix](RUNTIME_CAPABILITY_MATRIX.md) retain
historical decisions. Their retired routes, models, connected browser APIs,
local ZIP readers and offline support are not implementation requirements.

2026-10-24 user correction: instrument price detail and model buy/sell markers
are useful maintained strategy-explanation features. Formal holdings, trade and
attribution instruments link to the detail page.

2026-11-02 architecture update (PR #1357): the primary navigation destinations
are Today (`/app`), Strategies (`/strategies`), Research Lab (`/research`), and
System (`/system`).

## Purpose

Provide one daily research view of existing formal strategies: current
observation, target/change, reason, next evaluation, cutoff and blockers. Python
pipelines retain data, evaluation and publication authority. The console reads
evidence; it does not execute research or orders.

## Maintained surfaces

| Route | Purpose |
| --- | --- |
| `/app` (also the root destination) | Today: daily research brief, top 3 priorities, formal strategy fleet quick access |
| `/strategies` | Strategies: formal fleet comparison, operations read status, and links to details |
| `/strategies/:strategyId` | Strategy detail: task-oriented subsections (Summary, Decisions, Risk, Evidence), period sync |
| `/securities/:market/:symbol` | Instrument detail: TradingView Lightweight Charts POC + Recharts dual-engine OHLCV, volume and model events |
| `/research` | Research Lab: Racetrack local projections & RDI historical descriptive evidence |
| `/system` | Operating Status: source publication, health diagnosis, recovery and workflow actions |

Primary navigation links Today, Strategies, Research Lab, and System. Strategy details open
from the brief or fleet; instrument details open from formal holdings/trades/attribution.
Retired routes show an unavailable view with a return to Today; they do not select a fallback data source.

Racetrack research is accessible in Research Lab (`/research?section=racetrack`) and also preserved
via existing `/app?view=racetrack` bookmarks. It displays already published local NAV series,
cumulative Top 10 rankings and Runner detail. It does not alter current operations access.
Its loopback-only data boundary, evidence validation and partial-period limitations are
specified in [Racetrack frontend](racetrack_frontend.md).

The product no longer includes standalone research, run comparison, standalone
security exploration, factors/reports/library pages, local ZIP/preview loading, marketing,
referrals, PWA/offline installation, analytics or browser access-policy editing.
Historical contracts and sealed evidence remain. The worker URL is retained only
as an unregister/cache-retirement response for existing installs.

Instrument detail is a linked historical drill-down, not an alternate current
operations reader. The existing formal sync publishes compact disposable views
of the governed market catalog: OHLCV and exact active formal model/run events,
without copying factor panels. Original source hashes are retained, projected
files are hash-verified, and formal bundle identities are checked against the
loaded catalog. Price evidence can remain readable when a model's event binding
is unavailable. Event dates and target changes are not relabeled as live fills;
an event with no matching price bar stays in the ledger and is never moved to
another date. CN x1.2 remains retired and has no current model toggle or markers.

## One evidence path

The active strategy registry binds stable strategies to accepted model versions.
Formal Model Run Bundle v2 is the historical source. Current observations use
the existing authorized Strategy Operations reader and append-only Decision
Ledger. Public files and browser state are disposable projections. No browser
view reconstructs current holdings from formal historical portfolios.

Formal history stays readable when current observations are unavailable. Static
operations contain only a protected shell with public formal identity and
cadence. Current dates, holdings, targets, explanations, drivers and ledger
provenance use the existing runtime access plane. Server policies and account
entitlement govern access. Pre-upload and live-release checks enforce the same
public-shell contract.

## Reading and recovery

Overview, strategy detail and Operating Status share one in-memory observation
reader in the existing workspace. Route navigation reuses its verified results;
explicit refresh and returning to a visible tab recheck operations. Account,
permission and formal-identity changes invalidate the previous read immediately,
including late responses. Same-identity refreshes retain the last verified
observations at their original dates, explicitly labeled as a previous read;
failed runtime authorization or identity validation removes the affected private
values. Previous reads never establish a fresh observation or operating-session
credit. A read issue retains its affected model identity so a
failure elsewhere does not become the selected strategy's blocker. Static source
health is read on Operating Status only. No additional cache, database or
scheduler is introduced. Access required, pending reads, failures, unavailable sources,
unchanged decisions and cadence-retained targets remain distinct. Observation,
target and formal evidence dates are shown separately.

Operating Status separates current observations from the static source snapshot,
showing generation time and actual provider/formal cutoffs. A static health
summary does not claim successful current runtime delivery. Refresh status
retries reads only; recovery opens existing workflows.

Details preserve the reading order: current state, performance/risk,
holdings/trades/attribution, drivers and evidence. Mobile keeps the daily brief
before filters and historical depth. Missing/stale evidence stays explicit.

## Acceptance

- Accepted strategies come from the existing formal catalog, with verified manifests and sections.
- Status and detail preserve account restrictions while formal history remains public.
- Desktop, tablet and mobile retain readable navigation and core evidence access.
- Existing installs retire only this application's worker and cache namespace.
- No retired catalog, preview or local-bundle reader is requested by the core flow.
- Reliability is judged by eligible sessions, cutoff lag, failures and manual interventions; browser tests alone do not establish it.

The system remains `research_only=true` and `trade_ready=false`.
