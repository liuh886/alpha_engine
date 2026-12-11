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
| Model fitting, tuning, feature selection, walk-forward and multi-model batches | Colab | Batch compute with explicit CPU/RAM/GPU selection |
| Large historical joins, cleaning, adjustment/lifecycle transforms, factor panels | Colab | Offload CPU/RAM work against a frozen, qualified input snapshot |
| Provider access and initial source capture | Existing authorized adapter location | Keep provider identity and source authority intact; choose cloud capture only when the adapter and credentials boundary support it |
| Small incremental updates and latency-sensitive daily operations | Existing local/CI path | Preserve the current operational loop and delivery cadence |
| Hash/schema checks, scientific review, evidence acceptance, formal publication | Existing local/governed release path | A compute worker produces candidate results; acceptance retains its existing authority |
| Console rendering, current-access policies and monitoring | Existing frontend/service paths | These remain independent of a research worker's lifetime |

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
