"""Worker entrypoint; delegates all research calculations to Study Workspace."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import zipfile

from src.research.cloud_exchange import stage
from src.research.code_snapshot import digest, identity, verify_snapshot
from src.research.colab_executor import input_proof
from src.research.study_workspace import run_study


def execute(job: Path) -> None:
    plan = json.loads((job / "job.json").read_text(encoding="utf-8"))
    root = job / "code"
    source = verify_snapshot(root)
    if identity(source) != plan["source_identity"]:
        raise ValueError("worker source snapshot differs from frozen job")
    stage(job / "inputs.zip", root)
    proof = input_proof(root, job / "study-spec.json")
    if proof != plan["input_proof"]:
        raise ValueError("worker data slice differs from local frozen input")
    output = job / "study-receipt.json"
    run_study(job / "study-spec.json", root, output=output)
    verify_snapshot(root)
    meta = {"job_identity": identity(plan), "receipt_sha256": digest(output), "input_proof": proof}
    with zipfile.ZipFile(job / "result.zip", "x", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(meta))
        archive.write(output, "study-receipt.json")
    print("Study receipt retained; ready for local validation", flush=True)


if __name__ == "__main__":
    execute(Path(sys.argv[1]))
