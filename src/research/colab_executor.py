"""Bounded official-CLI transport for existing Study Workspace evaluations."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import signal
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile

from src.research.cloud_exchange import ExchangeError, pack, stage, verify
from src.research.code_snapshot import digest, freeze_code, identity

CHUNK_BYTES = 1024 * 1024


def _write(path: Path, payload: dict) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, sort_keys=True, indent=2, allow_nan=False)


def input_proof(root: Path, spec: Path) -> dict:
    """Fingerprint the governed slice; the evaluator retains its per-fold gates."""
    from src.data.research_slice import DataSliceRequest, get_research_data_slice
    from src.research.study_workspace import AShareRDIConfig, load_study_spec
    cfg = load_study_spec(spec)
    if isinstance(cfg, AShareRDIConfig):
        raise ExchangeError("RDI cloud dispatch requires its event-archive adapter; not supported yet")
    if hasattr(cfg, "folds"):
        start = min(f.train_start for f in cfg.folds)
        end = max(f.test_end for f in cfg.folds)
        cutoff = max(f.test_cutoff for f in cfg.folds)
    else:
        start = getattr(cfg, "train_start", getattr(cfg, "start_date", None))
        end = getattr(cfg, "test_end", getattr(cfg, "end_date", None))
        cutoff = cfg.as_of_cutoff
    request = DataSliceRequest(market=cfg.market, pool_id=cfg.pool_id,
        symbols=tuple(dict.fromkeys([*cfg.symbols, cfg.benchmark])),
        start_date=start, end_date=end, as_of_cutoff=cutoff, price_mode=cfg.price_mode)
    result = get_research_data_slice(request, root=root)
    if not result.is_ready:
        raise ExchangeError("cloud input preflight blocked: " + json.dumps(result.receipt['blocked_reasons']))
    return {"request": request.to_dict(), "data_hash": result.receipt["data_hash"],
            "source_manifest_hashes": result.receipt["source_manifest_hashes"]}


def prepare(root: Path, spec: Path, recipe: Path, job_dir: Path, timeout: int) -> dict:
    from src.research.study_workspace import load_study_spec
    root, job_dir = root.resolve(), job_dir.resolve()
    if job_dir.is_relative_to(root) or job_dir.exists():
        raise ExchangeError("use a fresh private --job-dir outside the repository")
    if type(timeout) is not int or not 30 <= timeout <= 7200:
        raise ExchangeError("Colab time budget must be within 30..7200 seconds")
    cfg = load_study_spec(spec)
    proof = input_proof(root, spec)
    job_dir.mkdir(parents=True)
    _write(job_dir / "study-spec.json", cfg.to_dict())
    data = pack(root, recipe, job_dir / "inputs.zip")
    manifest = data["manifest"]
    if any(manifest[key] != value for key, value in
           [("study_id", cfg.study_id), ("market", cfg.market), ("pool_id", cfg.pool_id)]):
        raise ExchangeError("exchange recipe does not match the requested study")
    if manifest["data_cutoff"] < proof["request"]["as_of_cutoff"]:
        raise ExchangeError("exchange cutoff precedes the study cutoff")
    code = freeze_code(root, job_dir / "code.zip")
    if code["revision"] != manifest["repo_revision"]:
        raise ExchangeError("source changed while freezing the job")
    # Prove that the package is dependency-complete before paying for a runtime.
    with tempfile.TemporaryDirectory(prefix="staged-preflight-", dir=job_dir) as directory:
        isolated = Path(directory) / "code"
        with zipfile.ZipFile(job_dir / "code.zip") as archive:
            archive.extractall(isolated)
        stage(job_dir / "inputs.zip", isolated)
        if input_proof(isolated, job_dir / "study-spec.json") != proof:
            raise ExchangeError("exchange package omits or changes governed slice dependencies; no VM allocated")
    plan = {"schema": "alpha_colab_study_job_v1", "job_id": uuid.uuid4().hex,
            "revision": code["revision"], "source_identity": code["snapshot_identity"],
            "code_sha256": code["sha256"], "inputs_sha256": data["sha256"],
            "spec_sha256": digest(job_dir / "study-spec.json"),
            "study_id": cfg.study_id, "input_proof": proof, "timeout_seconds": timeout,
            "research_only": True, "trade_ready": False}
    _write(job_dir / "source-identity.json", code)
    _write(job_dir / "job.json", plan)
    (job_dir / "job.sha256").write_text(digest(job_dir / "job.json"))
    return plan


def check_job(job_dir: Path) -> dict:
    if digest(job_dir / "job.json") != (job_dir / "job.sha256").read_text().strip():
        raise ExchangeError("frozen job plan changed")
    plan = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    if (plan.get("schema") != "alpha_colab_study_job_v1"
            or not re.fullmatch(r"[a-f0-9]{32}", plan.get("job_id", ""))
            or plan.get("research_only") is not True or plan.get("trade_ready") is not False
            or type(plan.get("timeout_seconds")) is not int or not 30 <= plan["timeout_seconds"] <= 7200):
        raise ExchangeError("invalid frozen Colab job")
    for name, key in [("code.zip", "code_sha256"), ("inputs.zip", "inputs_sha256"),
                      ("study-spec.json", "spec_sha256")]:
        if digest(job_dir / name) != plan[key]:
            raise ExchangeError(f"frozen job input changed: {name}")
    source = json.loads((job_dir / "source-identity.json").read_text(encoding="utf-8"))
    if identity({k: source[k] for k in ("schema", "revision", "files")}) != plan["source_identity"]:
        raise ExchangeError("source identity differs from frozen plan")
    verify(job_dir / "inputs.zip")
    return plan


class ColabCLI:
    def __init__(self, job_dir: Path, timeout: int):
        settings_path = Path.home() / ".config/alpha-engine/colab-cli.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8")) if settings_path.exists() else {}
        if not isinstance(settings, dict):
            raise ExchangeError("colab-cli.json must be a configuration object")
        configured = os.environ.get("ALPHA_COLAB_COMMAND_JSON")
        self.command = (json.loads(configured) if configured else
                        settings.get("command", [shutil.which("colab") or "colab"]))
        if (not isinstance(self.command, list) or not self.command
                or not all(isinstance(x, str) and x for x in self.command)):
            raise ExchangeError("ALPHA_COLAB_COMMAND_JSON must be a JSON argv list")
        if os.name == "nt" and self.command[0].lower().endswith((".cmd", ".bat")):
            raise ExchangeError("set ALPHA_COLAB_COMMAND_JSON to the Python/WSL bridge argv; no shell execution")
        self.job_dir = job_dir
        job_id = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))["job_id"]
        self.session = "alpha-" + job_id[:16]
        state_root = os.environ.get("ALPHA_COLAB_STATE_DIR") or settings.get("state_dir")
        if state_root is not None and (not isinstance(state_root, str) or not state_root):
            raise ExchangeError("Colab state_dir must be a non-empty path")
        if os.name == "nt" and not state_root:
            raise ExchangeError("Windows/WSL requires ALPHA_COLAB_STATE_DIR in the private Linux filesystem")
        state_root = state_root or str(Path.home() / ".config/colab-cli/alpha-jobs")
        self.config = state_root.rstrip("/\\") + "/" + job_id + "/sessions.json"
        self.deadline = time.monotonic() + timeout

    def call(self, *args: str, cleanup: bool = False) -> None:
        limit = 45 if cleanup else min(180, self.deadline - time.monotonic())
        if limit <= 0:
            raise ExchangeError("Colab job exceeded its wall-time budget")
        with (self.job_dir / "transport.log").open("a", encoding="utf-8") as log:
            code = self.invoke([*self.command, "--config", self.config, *args], log, limit)
        if code:
            raise ExchangeError(f"Colab {args[0]} failed; see {self.job_dir / 'transport.log'}")

    @staticmethod
    def invoke(argv: list[str], log, timeout: float) -> int:
        env = dict(os.environ)
        env.setdefault("COLAB_CLI_REQUEST_TIMEOUT", str(min(60, max(1, int(timeout) - 5))))
        if os.name == "nt":
            exported = env.get("WSLENV", "").split(":")
            if not any(item.split("/")[0] == "COLAB_CLI_REQUEST_TIMEOUT" for item in exported):
                env["WSLENV"] = ":".join(filter(None, [*exported, "COLAB_CLI_REQUEST_TIMEOUT"]))
        proc = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=os.name != "nt", env=env)
        try:
            return proc.wait(timeout=timeout)
        except BaseException:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               stdout=log, stderr=subprocess.STDOUT, check=False, timeout=15)
            else:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=15)
            raise

    def upload(self, local: Path, remote: str) -> None:
        self.transfer("upload", str(local), remote)

    def download(self, remote: str, local: Path) -> None:
        self.transfer("download", remote, str(local))

    def transfer(self, operation: str, source: str, target: str) -> None:
        for attempt in range(2):
            try:
                self.call(operation, "-s", self.session, source, target)
                return
            except (ExchangeError, subprocess.TimeoutExpired):
                if attempt:
                    raise

    def execute(self, script: Path) -> None:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise ExchangeError("Colab job exceeded its wall-time budget before execution")
        with (self.job_dir / "transport.log").open("a", encoding="utf-8") as log:
            code = self.invoke([*self.command, "--config", self.config,
                "exec", "-s", self.session, "-f", str(script), "--timeout", "60"],
                log, min(120, remaining))
        if code:
            raise ExchangeError("Colab control connection failed")

    def wait_result(self, remote: str) -> None:
        last_phase = None
        while time.monotonic() < self.deadline:
            self.download(remote + "/status.json", self.job_dir / "worker-status.json")
            status = json.loads((self.job_dir / "worker-status.json").read_text(encoding="utf-8"))
            if status.get("phase") != last_phase:
                print(f"[alpha] Colab worker: {status.get('phase')}", file=sys.stderr, flush=True)
                last_phase = status.get("phase")
            if status.get("state") in {"complete", "failed"}:
                self.download(remote + "/worker.log", self.job_dir / "worker.log")
                if status["state"] == "failed":
                    raise ExchangeError("Colab worker failed; inspect the retained worker.log")
                return
            time.sleep(min(3, max(0, self.deadline - time.monotonic())))
        raise ExchangeError("Colab worker exceeded the wall-time budget")


def bootstrap(plan: dict, parts: dict[str, list[str]]) -> str:
    """Only JSON literals enter Python source; no shell command interpolation."""
    driver = '''import json, pathlib, subprocess, time, traceback
job = pathlib.Path(__file__).parent
plan = json.loads((job / 'job.json').read_text())
root = job / 'code'
deadline = time.monotonic() + plan['timeout_seconds']
def status(state, phase):
    tmp = job / 'status.tmp'
    tmp.write_text(json.dumps({'state':state,'phase':phase}))
    tmp.replace(job / 'status.json')
try:
    status('running', 'installing_locked_environment')
    subprocess.run(['uv','sync','--frozen','--python','3.12'], cwd=root, check=True,
                   timeout=max(1, deadline-time.monotonic()))
    status('running', 'executing_study_workspace')
    subprocess.run([str(root / '.venv/bin/python'), '-m', 'src.research.colab_worker', str(job)],
                   cwd=root, check=True, timeout=max(1, deadline-time.monotonic()))
    status('complete', 'receipt_checkpoint_ready')
except BaseException:
    traceback.print_exc()
    status('failed', 'worker_error')
'''
    return f'''import hashlib, json, pathlib, subprocess, zipfile
plan = json.loads({json.dumps(json.dumps(plan))})
parts = json.loads({json.dumps(json.dumps(parts))})
job = pathlib.Path('/content') / ('alpha-' + plan['job_id'])
if not (job / 'status.json').exists():
 job.mkdir(exist_ok=True)
'''+ "\n".join(" " + line for line in f'''
for name, members in parts.items():
    target = job / name
    with target.open('wb') as stream:
        for member in members:
            stream.write((pathlib.Path('/content') / member).read_bytes())
    key = {{'code.zip':'code_sha256', 'inputs.zip':'inputs_sha256', 'study-spec.json':'spec_sha256'}}[name]
    assert hashlib.sha256(target.read_bytes()).hexdigest() == plan[key], 'transfer hash mismatch'
root = job / 'code'
with zipfile.ZipFile(job / 'code.zip') as archive:
    for name in archive.namelist():
        assert not name.startswith('/') and '..' not in name.split('/') and '\\\\' not in name
    archive.extractall(root)
(job / 'job.json').write_text(json.dumps(plan))
(job / 'driver.py').write_text({driver!r})
(job / 'status.json').write_text(json.dumps({{'state':'running','phase':'starting'}}))
with (job / 'worker.log').open('a') as log:
 subprocess.Popen(['python3',str(job/'driver.py')], stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
'''.splitlines()) + "\nprint('Bounded worker started or already running', flush=True)\n"


def accept_result(job_dir: Path, plan: dict) -> dict:
    from src.research.study_workspace import inspect_study, save_receipt_exclusive
    with zipfile.ZipFile(job_dir / "result.zip") as archive:
        if set(archive.namelist()) != {"manifest.json", "study-receipt.json"} or len(archive.namelist()) != 2:
            raise ExchangeError("unexpected worker result members")
        if sum(item.file_size for item in archive.infolist()) > 20 * 1024**2:
            raise ExchangeError("worker result exceeds bounded receipt budget")
        meta = json.loads(archive.read("manifest.json"))
        raw = archive.read("study-receipt.json")
        import hashlib
        if (meta.get("job_identity") != identity(plan)
                or meta.get("receipt_sha256") != hashlib.sha256(raw).hexdigest()
                or meta.get("input_proof") != plan["input_proof"]):
            raise ExchangeError("worker job, data or receipt hash mismatch")
    receipt = json.loads(raw)
    source = json.loads((job_dir / "source-identity.json").read_text(encoding="utf-8"))
    if (receipt.get("study_id") != plan["study_id"] or receipt.get("git_commit") != plan["revision"]
            or not re.fullmatch(r"[a-f0-9]{64}", receipt.get("study_hash", ""))
            or receipt.get("status") not in {"ready", "blocked"}
            or receipt.get("experiment_receipt") != json.loads((job_dir / "study-spec.json").read_text(encoding="utf-8"))
            or not receipt.get("code_source_sha256")
            or not set(receipt["code_source_sha256"].values()).issubset(set(source["files"].values()))
            or receipt.get("research_only") is not True or receipt.get("trade_ready") is not False):
        raise ExchangeError("worker study identity or research boundary mismatch")
    candidate = job_dir / "incoming_unreviewed" / "study-receipt.json"
    with tempfile.TemporaryDirectory(prefix="verify-result-", dir=job_dir) as directory:
        temporary = Path(directory) / "receipt.json"
        _write(temporary, receipt)
        payload = inspect_study(temporary)
    save_receipt_exclusive(candidate, receipt)
    payload.update(receipt_path=str(candidate), job_dir=str(job_dir), executor="colab",
                   evidence_review="unreviewed", source_identity=plan["source_identity"])
    save_receipt_exclusive(job_dir / "verified-result.json", payload)
    return payload


def ingest_colab_result(job_dir: Path, root: Path) -> dict:
    """Ingest a verified Colab study receipt into the local loopback study store.

    Preserves the private incoming_unreviewed receipt untouched, enforces the
    research-only / trade-ready boundary and exact study_hash identity, and
    never writes into public/ or dist/.
    """
    from src.research.study_workspace import save_receipt_exclusive

    job_dir, root = job_dir.resolve(), root.resolve()
    plan = check_job(job_dir)
    verified_path = job_dir / "verified-result.json"
    candidate_path = job_dir / "incoming_unreviewed" / "study-receipt.json"
    if not verified_path.is_file() or not candidate_path.is_file():
        raise ExchangeError("Colab result is not verified yet; run accept_result first")
    verified = json.loads(verified_path.read_text(encoding="utf-8"))
    receipt = json.loads(candidate_path.read_text(encoding="utf-8"))
    study_id = receipt.get("study_id")
    study_hash = receipt.get("study_hash")
    if (
        study_id != plan["study_id"]
        or not isinstance(study_id, str)
        or not re.fullmatch(r"[a-zA-Z0-9._-]+", study_id)
        or not isinstance(study_hash, str)
        or not re.fullmatch(r"[a-f0-9]{64}", study_hash)
        or receipt.get("research_only") is not True
        or receipt.get("trade_ready") is not False
        or verified.get("executor") != "colab"
        or verified.get("source_identity") != plan["source_identity"]
    ):
        raise ExchangeError("verified Colab receipt failed local ingress identity checks")

    local_target = root / "artifacts" / "research_studies" / study_id / f"{study_hash}.json"
    already_present = False
    if local_target.exists():
        existing = json.loads(local_target.read_text(encoding="utf-8"))
        if existing.get("study_hash") != study_hash or existing.get("study_id") != study_id:
            raise ExchangeError(f"conflicting local study receipt at {local_target}")
        already_present = True
    else:
        save_receipt_exclusive(local_target, receipt)

    return {
        "status": "already_ingested" if already_present else "ingested",
        "study_id": study_id,
        "study_hash": study_hash,
        "local_receipt_path": str(local_target),
        "private_receipt_path": str(candidate_path),
        "evidence_review": "unreviewed",
        "executor": "colab",
        "source_identity": plan["source_identity"],
        "research_only": True,
        "trade_ready": False,
    }


def run_colab_study(*, root: Path, job_dir: Path, spec: Path | None = None,
                    recipe: Path | None = None, resume: bool = False,
                    prepare_only: bool = False, timeout: int = 900,
                    ingest_local: bool = False) -> dict:
    job_dir = job_dir.resolve()
    if not resume and (spec is None or recipe is None):
        raise ExchangeError("Colab requires --spec and --exchange-recipe, or --resume")
    plan = check_job(job_dir) if resume else prepare(root, spec, recipe, job_dir, timeout)
    if prepare_only:
        return {"status": "prepared", "job_dir": str(job_dir), "job_identity": identity(plan),
                "research_only": True, "trade_ready": False}
    cleanup_path = job_dir / "cleanup.json"
    if (job_dir / "result.zip").exists() and cleanup_path.exists():
        cleanup = json.loads(cleanup_path.read_text(encoding="utf-8"))
        if cleanup.get("status") == "terminated" and cleanup.get("session") == "alpha-" + plan["job_id"][:16]:
            payload = accept_result(job_dir, plan)
            if ingest_local:
                payload["local_ingress"] = ingest_colab_result(job_dir, root)
            return payload
    cli = ColabCLI(job_dir, plan["timeout_seconds"])
    created = False
    try:
        if not (job_dir / "result.zip").exists():
            # Initialize the private CLI store before allocating a VM. WSL cannot
            # secure a state store on a Windows mount through chmod alone.
            cli.call("sessions")
            # Persist ownership before provisioning so an interrupted caller can clean up.
            if not (job_dir / "session-owner.json").exists():
                _write(job_dir / "session-owner.json", {"session": cli.session})
            created = True
            print(f"[alpha] Creating Colab CPU session {cli.session}", file=sys.stderr, flush=True)
            cli.call("new", "-s", cli.session)
            parts = {}
            with tempfile.TemporaryDirectory(prefix="colab-parts-", dir=job_dir) as directory:
                for name in ("code.zip", "inputs.zip", "study-spec.json"):
                    parts[name] = []
                    with (job_dir / name).open("rb") as stream:
                        while chunk := stream.read(CHUNK_BYTES):
                            part_name = f"{plan['job_id']}-{name}-{len(parts[name]):04d}"
                            path = Path(directory) / part_name
                            path.write_bytes(chunk)
                            cli.upload(path, "/content/" + part_name)
                            parts[name].append(part_name)
            script = job_dir / "bootstrap.py"
            script.write_text(bootstrap(plan, parts), encoding="utf-8")
            # exec's timeout is inactivity; the bootstrap also enforces an absolute deadline.
            # Bootstrap is idempotent: a retried control call observes the status
            # file instead of starting another fit after a lost acknowledgement.
            for attempt in range(2):
                try:
                    cli.execute(script)
                    break
                except (ExchangeError, subprocess.TimeoutExpired):
                    if attempt:
                        raise
            cli.wait_result(f"/content/alpha-{plan['job_id']}")
            cli.download(f"/content/alpha-{plan['job_id']}/result.zip", job_dir / "result.partial")
            (job_dir / "result.partial").rename(job_dir / "result.zip")
            print("[alpha] Durable result checkpoint saved", file=sys.stderr, flush=True)
        payload = accept_result(job_dir, plan)
        if ingest_local:
            payload["local_ingress"] = ingest_colab_result(job_dir, root)
        return payload
    finally:
        if created or (job_dir / "session-owner.json").exists():
            try:
                cli.call("stop", "-s", cli.session, cleanup=True)
                (job_dir / "cleanup.json").write_text(json.dumps({"status": "terminated", "session": cli.session}))
            except Exception as error:
                (job_dir / "cleanup.json").write_text(json.dumps({"status": "cleanup_failed", "error": str(error)}))
                print(f"[alpha] Cleanup needs retry: {error}", file=sys.stderr)
                raise ExchangeError("Colab session cleanup failed; retry the owned session stop") from error
