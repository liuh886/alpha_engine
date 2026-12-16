"""Hash-bound source snapshots for isolated workers without Git metadata."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import zipfile

MANIFEST = ".alpha-code-snapshot.json"
EXTRA_SOURCE = ("src/research/code_snapshot.py", "src/research/colab_executor.py",
                "src/research/colab_worker.py")


def digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def source_path(name: str) -> bool:
    if not isinstance(name, str):
        return False
    path = PurePosixPath(name)
    return (isinstance(name, str) and not path.is_absolute() and "\\" not in name
            and not any(p in {"", ".", "..", ".git", "__pycache__"} or p.startswith(".env")
                        for p in name.split("/"))
            and (name.startswith(("src/", "configs/", "schemas/"))
                 or name in {"pyproject.toml", "uv.lock", ".python-version", "README.md"})
            and "/archive/" not in name)


def identity(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify_snapshot(root: Path) -> dict:
    payload = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
    if (not isinstance(payload, dict) or payload.get("schema") != "alpha_code_snapshot_v1"
            or not re.fullmatch(r"[0-9a-f]{40}", payload.get("revision", ""))
            or not isinstance(payload.get("files"), dict) or not payload["files"]):
        raise ValueError("invalid research code snapshot")
    for name, expected in payload["files"].items():
        path = root / name
        if (not source_path(name) or path.is_symlink()
                or not path.resolve().is_relative_to(root.resolve())
                or not path.is_file() or digest(path) != expected):
            raise ValueError(f"code snapshot hash mismatch: {name}")
    return payload


def resolve_revision(root: Path, fallback: Path | None = None) -> str:
    for candidate in dict.fromkeys(p.resolve() for p in [root, fallback] if p is not None):
        # An explicit source snapshot takes precedence; never ignore a tampered one.
        if (candidate / MANIFEST).exists():
            return verify_snapshot(candidate)["revision"]
        result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=candidate,
                                capture_output=True, text=True, check=False)
        if result.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", result.stdout.strip()):
            return result.stdout.strip()
    raise RuntimeError("git_commit_unavailable: no Git revision or verified source snapshot")


def freeze_code(root: Path, output: Path) -> dict:
    names = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "src", "configs", "schemas", "pyproject.toml",
         "uv.lock", ".python-version", "README.md"], cwd=root).decode().split("\0")
    files = {}
    for name in sorted(set(names) | set(EXTRA_SOURCE)):
        if not name or not source_path(name):
            continue
        path = root / name
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"missing or escaping execution source: {name}")
        files[name] = digest(path)
    payload = {"schema": "alpha_code_snapshot_v1", "revision": resolve_revision(root), "files": files}
    with zipfile.ZipFile(output, "x", zipfile.ZIP_DEFLATED) as archive:
        for name in [*files, MANIFEST]:
            content = (root / name).read_bytes() if name != MANIFEST else json.dumps(payload, sort_keys=True).encode()
            if name != MANIFEST and hashlib.sha256(content).hexdigest() != files[name]:
                raise ValueError(f"source changed while freezing: {name}")
            item = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            item.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(item, content)
    return {"sha256": digest(output), "snapshot_identity": identity(payload), **payload}
