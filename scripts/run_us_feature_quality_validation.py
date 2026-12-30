"""Run the canonical US fixed-10D spec through the spec-bound Qlib adapter.

This script is intentionally a thin CLI. Research semantics live in the YAML
contract and in ``src.research.us_qlib_execution_adapter``; the shared flow
lives in ``scripts.feature_quality_validation_common``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scripts.feature_quality_validation_common import (
    validation_cli,
    run_feature_quality_validation,
)

DEFAULT_SPEC = Path("configs/research_paradigms/us_10d_qqq_baseline.yaml")


def run(
    root: Path,
    *,
    spec_path: str | Path = DEFAULT_SPEC,
    output_dir: str | Path | None = None,
    provider_uri: str | Path | None = None,
) -> dict[str, Any]:
    """Prepare and execute one US research spec without CLI-owned semantics."""
    return run_feature_quality_validation(
        root,
        market="us",
        script_name="run_us_feature_quality_validation",
        spec_path=spec_path,
        output_dir=output_dir,
        provider_uri=provider_uri,
    )


def main() -> None:
    validation_cli(run, DEFAULT_SPEC, __doc__)


if __name__ == "__main__":
    main()
