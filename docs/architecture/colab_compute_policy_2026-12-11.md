# Colab-first compute placement — 2026-12-11

Owner direction: place future model work and complex data processing on Colab
where practical. This records execution placement, not a claim that a universal
remote executor is implemented or that model/data/release gates are satisfied.

The local Agent remains the coordinator. It prepares a bounded job, freezes its
inputs, executes the existing code on Colab, retrieves evidence, validates it and
reports the result. The maintained frontend remains a read-only evidence consumer.

| Work | Preferred execution location | Reason |
|---|---|---|
| Code editing, small unit checks, spec validation, sample inspection | Local | Fast feedback without transfer/provisioning overhead |
| Model fitting, tuning, feature selection, walk-forward and multi-model batches | Local for short work, Colab for worthwhile long runs | Compare the entire remaining workload, including session overhead |
| Large historical joins, cleaning, adjustment/lifecycle transforms, factor panels | Colab | Offload CPU/RAM work against a frozen, qualified input snapshot |
| Provider access and initial source capture | Existing authorized adapter location | Keep provider identity and source authority intact; choose cloud capture only when the adapter and credentials boundary support it |
| Small incremental updates and latency-sensitive daily operations | Existing local/CI path | Preserve the current operational loop and delivery cadence |
| Hash/schema checks, scientific review, evidence acceptance, formal publication | Existing local/governed release path | A compute worker produces candidate results; acceptance retains its existing authority |
| Console rendering, current-access policies and monitoring | Existing frontend/service paths | These remain independent of a research worker's lifetime |

### 2026-12-12 execution defaults

On the owner's PC, `colab-plan . --task model --local-seconds 1.89 --remote-seconds 116.45`
keeps the small XGBoost pilot local. The local measurement used a warm environment.
The remote measurement included one cold session. Neither supplies warm US87
throughput. Do not extrapolate these values to another pool or model.

Use the existing planner on a private frozen, revision-pinned batch. For example,
in PowerShell with an approved batch path and measured per-trial times:

```powershell
$batch = .venv/Scripts/python.exe -m src.research.colab_experiment_batch plan --batch-spec $batchSpec | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or !$batch.trial_count) { throw "Invalid batch" }
colab-plan . --task model --items $batch.trial_count --local-each $localEach --remote-each $remoteEach --overhead $setupAndTransfer
```

For resumed work use the validated runner's `pending_trials` instead of the
initial count. Stop at zero. Include checkpoint transfers in warm timings.
Omit both remote flags when unknown. The PC defaults are five minutes of
estimated local work and at least 20% projected savings, adjustable heuristics.
Resource constraints and explicit environment verification can justify offload.
Use one session per compatible bounded group. Run chunks with the existing
`--max-new-trials` and `--max-wall-seconds` start limits, export verified
checkpoints outside the VM and resume from retained trials. The existing v5
batch workflow requires an isolated verified stage. The single-study CLI does
not dispatch a batch. The offline estimator neither validates rights nor
starts a VM. Keep existing CI and operational tasks in place.

For data transforms, preserve raw inputs and return a new manifest-bound derived
artifact. Do not overwrite the canonical dataset on the worker or silently
substitute missing symbols, dates, adjusted-price semantics or unavailable data.

The normal execution sequence is:

1. Freeze the study/transform spec, exact pool, input files and hashes, source
   availability/cutoff, code fingerprint and dependency locks. Dirty development
   work needs an explicit source snapshot; HEAD alone does not identify it.
2. Declare resource and time limits, expected outputs and numerical tolerances.
   Start with CPU for a small job. Select GPU when the actual implementation uses
   it and a representative paired measurement justifies it. GPU allocation alone
   does not accelerate CPU-only feature code or XGBoost settings.
3. Stage only required inputs to Colab scratch disk and verify their identities.
   Reuse verified immutable inputs where practical. For larger packages, support
   bounded transfer chunks, reassembly hashes and retries within the existing
   exchange path. Compute against scratch disk rather than many small Drive reads.
4. Execute through the existing Study Workspace/data modules. Use the existing
   batch and shard executor for eligible studies, with separate output directories
   and one writer per shard. New transform types may need a thin adapter; preserve
   the single calculation authority.
5. Persist completed trial/chunk receipts and checkpoints outside the VM. Resume
   from an explicitly pinned verified checkpoint; preserve failed/incomplete work.
   A trial interrupted before its checkpoint may need recomputation.
6. Retrieve results and logs, verify the complete inventory and expected identities,
   then apply existing data/scientific gates locally. Cloud outputs enter as
   unreviewed candidate evidence and cannot promote a model or release themselves.
7. Release the session in cleanup, including on failure, after preserving the
   necessary evidence. Record elapsed time, memory, effective hardware and observed
   usage where available; do not invent speedups or compute-unit savings.

Already available in this working tree:

- `src/research/cloud_exchange.py`: explicit package/verify/stage contracts.
- `src/research/colab_experiment_batch.py`: existing study execution, bounded
  chunks, checkpoint archives and completed-trial resume.
- `src/research/colab_campaign_shards.py`: frozen shard allocation and verified
  merge, as documented in the 2026-11-12 sharding note.
- Existing feature-cache and resource-planning modules; the resource DAG compiler
  is a dry-run planner, not a deployed general live scheduler.
- Official CLI installed in Ubuntu WSL with a Windows bridge. On 2026-12-11 an
  actual CPU run installed frozen Python/npm dependencies, ran selected backend
  and frontend checks, returned evidence and released the runtime. It also
  reproduced a local study-view defect; see the local assessment artifacts.

The engineering run demonstrates the connection and verification path. It does
not certify all study families, all heavy transforms, a GPU acceleration path,
full model-data readiness, statistical efficacy or uninterrupted long execution.
Historical C0 measurements and their independent-review status retain their own
original evidence; this policy does not replace or rerun them.

2026-12-11 implementation update: the existing `alpha research study run` now
accepts `--executor colab`. It freezes code, input recipe and specification;
preflights the isolated package before allocation; uses bounded chunk uploads;
starts the existing Study Workspace through the official CLI; polls the worker;
retrieves and verifies a durable result; and releases the owned session. Returned
receipts stay `incoming_unreviewed`. Usage and remaining scope are documented in
[Colab study execution](../product/colab_study_execution.md). A universal data
transform dispatcher and a model-training/GPU benchmark are not delivered by this
first study-execution slice.

The original integration acceptance plan was: make the existing research CLI's execution path able to
prepare → dispatch via official CLI → checkpoint → retrieve → verify → clean up
one eligible CPU study with an exact frozen spec and qualified data. Acceptance
should include one controlled interruption/resume and explicit input/result hash
parity. Integrate bounded package transfer into the existing transport module;
the one-off assessment upload scripts remain diagnostics. Only then expand the
same path to additional transform adapters and measured GPU workloads. This is
pending implementation, not an additional scheduler or a second research engine.

For an otherwise authorized bounded job, the local Agent may create/manage the
session using the official CLI. The Owner's 2026-12-11 direction replaces the
older manual-notebook-only placement rule. Notebook/manual Drive login remains
an available fallback. Existing frozen scientific contracts, provider/source
qualifications and formal release permissions remain in force; this policy
does not create new attestations or sign off an experiment.

Colab compute availability, hardware and session lifetimes vary. Keep jobs bounded
and recoverable, and preserve a compatible local fallback where feasible. The
placement policy does not promise continuous or deadline-guaranteed service.
Sources: [Colab resource limits](https://research.google.com/colaboratory/faq.html#resource-limits),
[official Colab CLI](https://github.com/googlecolab/google-colab-cli).

## 2026-12-12 product integration review — proposed next work

The next product outcome is a complete research task: an operator supplies a
study and a qualified data profile/cutoff; the Agent prepares the exact inputs,
dispatches the compute, retrieves verified evidence and makes it locally readable
and comparable. The items below are recommendations, not completed capabilities
or authorization to run a new scientific experiment. Continue under #1373 and
the existing data workstreams; do not add another task registry or scheduler.

Two concrete integration gaps currently limit useful adoption:

- The executor retains results outside the repository in `incoming_unreviewed`,
  while the existing loopback bridge reads `artifacts/research_studies`. A validated
  local research-ingress step is missing. `LocalStudiesPanel.tsx:292` also still
  reads `indexResult.studies` instead of the successful response's `data.studies`.
  Its outstanding working-tree change belongs to the frontend work and was not
  edited by this review.
- Input recipes are explicit/manual. The prior pilot showed why a file list of
  prices alone is insufficient: the governed slice also binds corporate-action
  provenance. Dependency discovery should come from the authoritative reader,
  rather than another hand-maintained source list.

| Order | Integration | Product acceptance |
|---|---|---|
| First | Automatic preparation from an existing study + declared data profile/cutoff | Reuse the data reader's actual dependency inventory to generate the exchange recipe, hashes, qualification report and frozen job. Missing dependencies block before VM allocation. The Agent can execute a routine authorized task without rewriting packaging code. Existing cloud-use qualifications remain evidence-bound, not invented by a recipe generator. |
| First | Verified return → local study review | Add an explicit ingress through the existing immutable study writer/index; retain source/spec/data/job identities and unreviewed status. The original private receipt remains retained. After fixing the local panel's response-field defect, the result can be inspected/compared on localhost with matching dates and identities. Hosted Pages makes no local bridge request and receives no private receipt. |
| Next | Qualified data processing on Colab | Extend the existing data-recipe builders with a finite adapter for one existing factor/panel calculation, then use its original component manifests and readiness gates. First validate a small governed OHLCV transformation against local output. Full Alpha158 materialization under #325 follows only when canonical VWAP/source semantics qualify; missing fields/PIT evidence are data blockers, not compute problems. No arbitrary shell/Python job endpoint. |
| Next | Existing batch/shard runner through the CLI transport | Stage the same frozen source/data/environment once per bounded campaign chunk, execute several distinct eligible trials through `colab_experiment_batch`, and retrieve a verified checkpoint at each chunk boundary. Inject an interruption after a completed trial; resume on a new session without refitting it or losing its receipt. This establishes completed-trial recovery, not generic mid-fit recovery. |
| Alongside the next pilot | Resource and time accounting | Record provision, transfer, environment, feature, fit, evaluation and retrieval times, effective hardware, peak RAM, threads and cache hits. Record observed account CU snapshots with concurrent-use caveats; do not present an account balance delta as guaranteed per-job billing. Compare valid experiments per wall hour and per measured unit, not GPU utilization alone. |
| After measurement | CPU/GPU selection and reuse | Run a small paired CPU/GPU benchmark with frozen inputs and an implementation that explicitly supports the chosen device. Require numerical acceptance and a measured wall-time/cost benefit before choosing GPU by default. Reuse the existing bounded in-memory feature cache within its approved batch identity. Persistent/cross-session feature caching needs a separate identity and parity gate; it is not already provided by the memory-only cache. |

The smallest next implementation slice combines the first two rows: prepare a
qualified existing price-only study from its data profile, execute it through the
existing CPU adapter, ingest its verified candidate into the existing local study
view, and compare it with matched evidence without manual JSON copying. Acceptance
requires the missing-source negative case, a repeat/no-refit case, correct local
empty/success/error states, and zero private-data publication. This delivers an
operator workflow before expanding the executor to additional workloads.

Current-state qualifications: the local readiness snapshot is dated 2026-11-27
and still lists `us_selected_alpha158_v1` and
`us_small_pool_price_plus_fundamentals_v1` as blocked. It is not a freshly recomputed
2026-12-12 readiness claim. GitHub #325 still calls for canonical VWAP completion;
the formula catalog and panel engine already exist. The 2026-12-12 remote run list
also still records a QQQ signal failure and open #1256. Existing operational
reliability, real permission sessions, production recovery and release signoff
remain their own work; more research compute does not close those gates.

Evidence for this review uses original repository paths/lines, not converted text.
All paths below are relative to `D:/Documents/GitHub/alpha_engine`:

| Source | SHA256 |
|---|---|
| `src/research/colab_executor.py:28` and `:263` | `c3665ae83e513611c5c6df48ac3342a3a1d81fa2c822c9e56f8257183019fa74` |
| `src/research/colab_experiment_batch.py:394` | `706a756181aae51a069413794a1299c47f9834ee1ebd045e6a80fd185d1f0180` |
| `src/research/e2_feature_cache.py:1` | `65e7f8c28848400b8ce1168279455a21b6b42826ce346b9294ccd177a07a4091` |
| `qlib-dashboard/scripts/local-research-bridge.mjs:234` | `6e11a502fb51e55db9e5ecaa5a737cd2063a0f36bd9f6cee209443ca1fc68b56` |
| `qlib-dashboard/src/components/research/LocalStudiesPanel.tsx:292` (uncommitted) | `4b2b7dbf51f3b9daad25a91246e92ca088cc27bf4f67bda13a3329c5a452abda` |
| `data/research/model_data_bundle_v1/model-data-readiness.json` (summary keys) | `6e53c7361b7882fdd372d51718ae422331d21a1890d48aa5b79bc24a918dc8c1` |
| `src/data/data_recipe_catalog.py:11` | `fcd563187b9d16a745fc33271c235392dfded13f797183e0f7918358a46414d3` |

Remote references: [#1373](https://github.com/liuh886/alpha_engine/issues/1373),
[#325](https://github.com/liuh886/alpha_engine/issues/325),
[#1256](https://github.com/liuh886/alpha_engine/issues/1256),
[QQQ run 48916481629](https://github.com/liuh886/alpha_engine/actions/runs/48916481629).
This review did not allocate a Colab runtime or change an execution path.
