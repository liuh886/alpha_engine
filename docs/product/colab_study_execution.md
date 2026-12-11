# Run a frozen study on Colab

The existing `alpha research study run` supports opt-in Colab execution. The
default executor remains local. Colab uses the same Study Workspace evaluators;
it does not create a new model registry, scheduler or source dataset.

Prepare an explicit study specification and an existing `cloud_exchange` recipe
with exact paths/hashes, the selected pool, canonical source manifest and the
required input files. The recipe must match the study ID, market, pool and code
revision. Its cloud-copy permission fields must describe the actual authorized
source; placeholders and missing qualifications fail closed. Include source
dependencies such as a corporate-action component manifest, even if the bars
themselves are already present. Preparation compares the original governed slice
against a newly staged copy of the package before any runtime is allocated.

```powershell
# Inspect and freeze a bounded job without creating a VM.
uv run --frozen alpha research study run --executor colab `
  --spec artifacts/my-study.json --exchange-recipe artifacts/my-exchange-recipe.json `
  --job-dir D:/PrivateResearch/colab-job-001 --timeout-seconds 900 --prepare-only

# Execute that exact prepared job, or recover it after caller interruption.
uv run --frozen alpha research study run --executor colab `
  --job-dir D:/PrivateResearch/colab-job-001 --resume
```

Omit `--prepare-only` on the first command to prepare and execute in one call.
Use a fresh job directory **outside the public repository**. A changed spec,
dataset or code needs a new job; `--resume` uses the exact frozen inputs and
refuses changed archives or plan bytes. A dirty development tree is represented
by its Git base plus a verified source-file snapshot, not by the Git SHA alone.
Source snapshots contain the execution source/configuration and dependency locks;
they do not include Git credentials, environment files or current account data.

The first adapter allocates a CPU runtime. A short kernel call starts a bounded
worker; subsequent progress/result reads use the CLI file API. Repeating an
acknowledgement-lost bootstrap observes its status and does not start another
worker. Input transfer uses 1 MiB parts with whole-archive SHA256 verification and
one bounded retry for failed transfers. An absolute time budget bounds the job.
The owned session is stopped on success or failure; a failed stop is reported as
an error, not silently treated as successful cleanup.

Expected retained files include:

- `job.json`, `job.sha256`, source identity, frozen spec and input/code archives;
- `transport.log`, worker status and `worker.log`;
- `result.zip`: a completed-study checkpoint downloaded before evidence ingress;
- `incoming_unreviewed/study-receipt.json`: a validated research-only candidate;
- `verified-result.json` and `cleanup.json`: validation summary and session cleanup.

The returned receipt can be inspected with existing `alpha research study show`.
Readiness or positive research results do not promote a model or publish it.
Resume revalidates a downloaded completed-study checkpoint without another fit
or VM allocation. A process stopped before a complete study checkpoint may need
to rerun that study. This is not mid-fit/fold recovery; existing batch/shard
checkpoint contracts remain the path for long multi-trial campaigns.

Linux/macOS normally resolve `colab` from PATH. Windows uses the already installed
Python-to-WSL bridge. Machine-local settings may be stored in
`~/.config/alpha-engine/colab-cli.json`:

```json
{
  "command": ["C:/path/to/python.exe", "C:/path/to/windows_bridge.py"],
  "state_dir": "/home/linux-user/.config/colab-cli/alpha-jobs"
}
```

The state directory must be in WSL's private Linux filesystem. A Windows-mounted
job directory is suitable for research archives, but the official CLI may reject
it for private session locks/state. `ALPHA_COLAB_COMMAND_JSON` (JSON argv array)
and `ALPHA_COLAB_STATE_DIR` override the machine-local settings. Session state is
isolated by job ID. Keep the configured state location stable for an active job.
No shell parsing is used for dispatch. Colab authentication stays in the CLI's
existing local credential store; the worker receives only the reviewed inputs.

Current scope: existing Walk-Forward, XGBoost and factor specs can enter package
preflight; acceptance is still specific to the tested study and data. RDI dispatch
is explicitly blocked until its event-source archive adapter is integrated.
GPU selection, arbitrary Python/shell execution, generic data-transform jobs,
formal publication and automatic acceptance of scientific findings are outside
this first slice. Colab capacity and session lifetimes remain variable.
