"""Prepare a private, retrospective diagnostic. No publication or holdout access."""

import hashlib
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

import exchange_calendars as xc
import numpy as np
import pandas as pd
import yaml

from src.data.research_slice import DataSliceRequest, get_research_data_slice
from src.research.research_protocol import validate_research_protocol, protocol_sha256

PROTOCOL = Path("configs/research_protocols/us87_risk_adjusted_momentum_v1_20261223.json")
POOL = Path("configs/research_universes/us_selected_equities_v2.yaml")
OUT = Path("artifacts/research_studies/us87_momentum_diagnostic/full")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare():
    if (OUT / "result.json").exists() or (OUT / "input.zip").exists():
        raise FileExistsError(
            "Preserve the existing diagnostic and its input. Check the trial registry."
        )
    protocol = validate_research_protocol(json.loads(PROTOCOL.read_text()))
    if digest(PROTOCOL) != "6205c7a577d95d48f06c9e4fbd4ccf866d238833a9c47a32e8f1c9dce8a9f617":
        raise ValueError("Review changed protocol before running")
    pool = yaml.safe_load(POOL.read_text())
    sample = protocol["sample"]
    names = sorted(pool["symbols"])
    if not (
        pool["pool_id"] == sample["pool_id"]
        and len(names) == len(set(names)) == 87
        and "QQQ" not in names
    ):
        raise ValueError("Invalid US87 membership")
    end = sample["end"]
    days = xc.get_calendar("XNYS").sessions_in_range(sample["start"], end).strftime("%Y-%m-%d")
    data, receipts = {}, {}
    for role, symbols in (("pool", names), ("reference", ["QQQ"])):
        request = DataSliceRequest(
            market="us",
            pool_id=pool["pool_id"],
            symbols=tuple(symbols),
            start_date=sample["start"],
            end_date=end,
            as_of_cutoff=end,
            required_fields=("open", "close"),
            lifecycle_mask_mode="governed_panel",
        )
        result = get_research_data_slice(request, root=Path.cwd())
        receipt = result.receipt
        if receipt["status"] != "ready" or receipt["as_of_cutoff"] != end:
            raise ValueError(f"Blocked {role}: {receipt.get('blocked_reasons')}")
        receipts[role] = {
            k: receipt[k]
            for k in ("request_hash", "data_hash", "source_manifest_hashes", "pit_certified")
        }
        df = result.data
        for symbol in symbols:
            frame = df.loc[(df.symbol == symbol) & df.is_eligible].set_index("time")[
                ["open", "close"]
            ]
            frame.index = frame.index.astype(str).str[:10]
            frame = frame.reindex(days)
            if frame.dropna().empty or ((frame <= 0) | np.isinf(frame)).any().any():
                raise ValueError(f"Bad price {symbol}")
            data[str(len(data))] = frame / frame.close.dropna().iloc[0]
    bindings = {
        p.as_posix(): digest(p)
        for p in (
            POOL,
            Path("configs/factor_libraries/ohlcv.yaml"),
            Path("src/research/factor_validation.py"),
            Path("src/factor_api/contracts.py"),
            Path("scripts/us87_diagnostic_worker.py"),
            Path(__file__).relative_to(Path.cwd()),
        )
    }
    bindings.update(protocol=protocol_sha256(protocol), slices=receipts)
    OUT.mkdir(parents=True, exist_ok=True)
    with ZipFile(OUT / "input.zip", "x", ZIP_DEFLATED) as z:
        for field in ["open", "close"]:
            z.writestr(
                field + ".csv", pd.DataFrame({k: v[field] for k, v in data.items()}).to_csv()
            )
        z.writestr("spec.json", json.dumps(dict(bindings=bindings, cutoff=end, protocol=protocol)))
        for path in ("src/research/factor_validation.py", "src/factor_api/contracts.py"):
            z.write(path)
        for package in ("src", "src/research", "src/factor_api"):
            z.writestr(package + "/__init__.py", "")
    print(len(days), end, digest(OUT / "input.zip"))


if __name__ == "__main__":
    prepare()
