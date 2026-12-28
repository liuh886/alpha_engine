"""Bind the frozen CN130 or US87 retrospective to a private exchange and a minimal Colab runtime."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import exchange_calendars as xc
import yaml

from src.data.research_slice import DataSliceRequest, get_research_data_slice
from src.research import cloud_exchange
from src.research.research_protocol import protocol_sha256, validate_research_protocol
from src.research.trial_registry import list_trial_attempts

from scripts.residual_study_worker import PROTOCOL_PINS
from scripts.volatility_transfer import PIN as RISK_PIN
from scripts.delay_transfer import (
    PIN as DELAY_PIN,
    VOLUME_PIN,
    ASYMMETRY_PIN,
    TIMING_PIN,
    PEER_PIN,
    STATE_PIN,
    CASH_PIN,
)

CASH_PROTOCOL = Path("configs/research_protocols/annual_cash_v1_20261228.json")
STATE_PROTOCOL = Path("configs/research_protocols/volatility_state_v1_20261228.json")
PEER_PROTOCOL = Path("configs/research_protocols/peer_profit_v1_20261228.json")
TIMING_PROTOCOL = Path("configs/research_protocols/filing_timeliness_v1_20261228.json")
ASYMMETRY_PROTOCOL = Path("configs/research_protocols/market_asymmetry_v1_20261228.json")
VOLUME_PROTOCOL = Path("configs/research_protocols/volume_surprise_v1_20261228.json")
DELAY_PROTOCOL = Path("configs/research_protocols/cross_sectional_delay_v1_20261228.json")
REFERENCE = Path("configs/pools/reference_instrument_registry_v1.yaml")
WORKER = Path("scripts/residual_study_worker.py")
RISK_PROTOCOL = Path("configs/research_protocols/volatility_persistence_20d_v1_20261227.json")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        h = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
        return h.hexdigest()


def runtime_modules() -> list[Path]:
    modules = [
        Path(f"src/{module}.py")
        for module in (
            "research/factor_validation",
            "factor_api/contracts",
            "research/cloud_exchange",
            "research/research_protocol",
        )
    ]
    modules += [
        WORKER,
        Path("scripts/volatility_transfer.py"),
        Path("scripts/delay_transfer.py"),
        Path("scripts/annual_cash.py"),
    ]
    return modules


def pinned_protocols() -> dict[str, dict]:
    risk = validate_research_protocol(json.loads(RISK_PROTOCOL.read_bytes()))
    library = Path(risk["library"])
    if protocol_sha256(risk) != RISK_PIN or digest(library) != risk["library_sha256"]:
        raise ValueError("Risk protocol or factor library mismatch")
    protocols = {"risk": risk}
    for name, path, pin in (
        ("delay", DELAY_PROTOCOL, DELAY_PIN),
        ("volume", VOLUME_PROTOCOL, VOLUME_PIN),
        ("asymmetry", ASYMMETRY_PROTOCOL, ASYMMETRY_PIN),
        ("timing", TIMING_PROTOCOL, TIMING_PIN),
        ("peer", PEER_PROTOCOL, PEER_PIN),
        ("state", STATE_PROTOCOL, STATE_PIN),
        ("cash", CASH_PROTOCOL, CASH_PIN),
    ):
        cfg = validate_research_protocol(json.loads(path.read_bytes()))
        if protocol_sha256(cfg) != pin:
            raise ValueError(f"{name.title()} protocol mismatch")
        protocols[name] = cfg
    return protocols


def pack_runtime(destination: Path) -> Path:
    # No data access. The paired studies must retain their original sealed inputs.
    modules = runtime_modules()
    protocols = pinned_protocols()
    destination.mkdir(parents=True, exist_ok=True)
    runtime = destination / "runtime.zip"
    with ZipFile(runtime, "x", ZIP_DEFLATED) as z:
        for name, protocol in protocols.items():
            z.writestr(
                f"{name}_protocol.json", json.dumps(protocol, sort_keys=True, allow_nan=False)
            )
        for package in ("src", "src/research", "src/factor_api", "scripts"):
            z.writestr(package + "/__init__.py", "")
        for path in modules:
            z.write(path)
    return runtime


def prepare(destination: Path, protocol_id: str) -> None:
    if protocol_id == "paired_runtime":
        if destination.resolve().is_relative_to(Path.cwd().resolve()):
            raise ValueError("Choose an exchange outside the checkout")
        tracked = [
            *runtime_modules(),
            DELAY_PROTOCOL,
            RISK_PROTOCOL,
            VOLUME_PROTOCOL,
            ASYMMETRY_PROTOCOL,
            TIMING_PROTOCOL,
            PEER_PROTOCOL,
            STATE_PROTOCOL,
            CASH_PROTOCOL,
            Path(__file__),
        ]
        if subprocess.check_output(["git", "status", "--porcelain", "--", *tracked]):
            raise ValueError("Commit the reviewed study code before packaging")
        print("AE_RUNTIME_SHA256=" + digest(pack_runtime(destination)))
        return
    if protocol_id not in PROTOCOL_PINS:
        raise ValueError("Unsupported study")
    protocol_path = Path("configs/research_protocols") / (protocol_id + ".json")
    expected = PROTOCOL_PINS[protocol_id]
    root = Path.cwd()
    protocol = validate_research_protocol(json.loads(protocol_path.read_text()))
    if protocol_sha256(protocol) != expected or protocol["protocol_id"] != protocol_id:
        raise ValueError("Unexpected study protocol")
    if destination.resolve().is_relative_to(root.resolve()):
        raise ValueError("Choose an exchange outside the checkout")
    if any(
        (destination / name).exists() for name in ("input.zip", "runtime.zip")
    ) or list_trial_attempts(root, protocol["trial_family"]):
        raise FileExistsError("Inspect existing study attempts and preserve the frozen exchange")
    destination.mkdir(parents=True, exist_ok=True)
    market = protocol["sample"]["market"]
    pool_path = Path("configs/research_universes") / (protocol["sample"]["pool_id"] + ".yaml")
    study = Path("artifacts/research_studies") / protocol_id
    if study.exists():
        raise FileExistsError("Review the existing study directory before preparing any inputs")
    risk = pinned_protocols()["risk"]
    library = Path(risk["library"])
    count, benchmark, calendar, group = (
        (130, "000300", "XSHG", "symbols") if market == "cn" else (87, "QQQ", "XNYS", "records")
    )
    sample = protocol["sample"]
    pool = yaml.safe_load(pool_path.read_text())
    names = sorted(pool["symbols"])
    taxonomy = Path(protocol["taxonomy"])
    classes = yaml.safe_load(taxonomy.read_text())[group]
    if not (
        pool["pool_id"] == sample["pool_id"]
        and len(set(names)) == len(names) == count
        and set(names) == set(classes)
        and benchmark not in names
    ):
        raise ValueError("Selected pool identity mismatch")
    end = sample["as_of_cutoff"]
    days = (
        xc.get_calendar(calendar)
        .sessions_in_range(sample["start"], end)
        .strftime("%Y-%m-%d")
        .tolist()
    )
    config = Path(protocol["source_config"])
    sources = yaml.safe_load(config.read_text())["sources"]
    remote = {}
    for key in protocol["source_ids"]:
        source = sources[key]
        if (
            source["pool_id"],
            source["market"],
            source["evidence_cutoff"],
            source["expected_symbol_count"],
        ) != (pool["pool_id"], market, end, count):
            raise ValueError(f"Unbound {key}")
        remote[key] = {
            k: source[k]
            for k in (
                "durable_release",
                "component_manifests",
                "max_uncompressed_bytes",
                "max_member_count",
            )
        }
    modules = runtime_modules()
    tracked = [
        pool_path,
        REFERENCE,
        protocol_path,
        taxonomy,
        config,
        RISK_PROTOCOL,
        DELAY_PROTOCOL,
        VOLUME_PROTOCOL,
        ASYMMETRY_PROTOCOL,
        TIMING_PROTOCOL,
        PEER_PROTOCOL,
        STATE_PROTOCOL,
        CASH_PROTOCOL,
        library,
        Path("scripts/prepare_residual_study.py"),
        *modules,
    ]
    if subprocess.check_output(["git", "status", "--porcelain", "--", *tracked]):
        raise ValueError("Commit the reviewed study code before packaging")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()

    entries = []

    def add(path: Path, role: str) -> None:
        entries.append(dict(path=path.as_posix(), role=role, sha256=digest(path)))

    study.mkdir(parents=True, exist_ok=False)
    add(pool_path, "pool_spec")
    slices = {}
    for role, symbols in [("reference", [benchmark]), ("candidates", names)]:
        req = DataSliceRequest(
            market=market,
            pool_id=pool["pool_id"],
            symbols=tuple(symbols),
            start_date=sample["start"],
            end_date=end,
            as_of_cutoff=end,
            required_fields=("open", "close", "volume"),
            lifecycle_mask_mode="governed_panel",
        )
        res = get_research_data_slice(req, root=root)
        if not res.is_ready or res.data is None or res.receipt["as_of_cutoff"] != end:
            raise ValueError(f"{role} blocked: {res.receipt.get('blocked_reasons')}")
        data = res.data
        observed = set(data.time.astype(str))
        if (
            observed != set(days)
            or set(data.symbol) != set(symbols)
            or data.duplicated(["symbol", "time"]).any()
        ):
            raise ValueError(f"{role} calendar or symbol mismatch")
        slices[role] = {
            k: res.receipt[k]
            for k in (
                "request_hash",
                "data_hash",
                "source_manifest_hashes",
                "pit_certified",
                "total_rows",
            )
        }
        path = study / f"{role}.csv"
        data[["symbol", "time", "open", "close", "volume", "is_eligible"]].to_csv(path, index=False)
        add(path, "data")

    runtime = pack_runtime(destination)
    manifest = study / "bindings.json"
    manifest.write_text(
        json.dumps(
            dict(
                protocol=protocol,
                protocol_sha256=expected,
                slices=slices,
                sessions=days,
                sectors={s: classes[s]["sector"] for s in names},
                assets=remote,
                hashes={p.as_posix(): digest(p) for p in tracked},
                runtime_sha256=digest(runtime),
            ),
            sort_keys=True,
            allow_nan=False,
        )
    )
    add(manifest, "source_manifest")
    recipe = study / "recipe.json"
    recipe.write_text(
        json.dumps(
            dict(
                schema_version=cloud_exchange.VERSION,
                study_id=protocol["protocol_id"],
                market=market,
                pool_id=pool["pool_id"],
                data_cutoff=end,
                repo_revision=revision,
                source_manifest_path=manifest.as_posix(),
                source_manifest_sha256=digest(manifest),
                owner_approved_private_cloud_copy=True,
                rights_class="private_cloud_research_allowed",
                inputs=entries,
            )
        )
    )
    archive = destination / "input.zip"
    cloud_exchange.pack(root, recipe, archive)
    print("Verified exchange", len(days), archive.stat().st_size)
    print("AE_INPUT_SHA256=" + digest(archive))
    print("AE_RUNTIME_SHA256=" + digest(runtime))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--approved-private-copy", action="store_true", required=True)
    parser.add_argument(
        "--study", required=True, choices=sorted([*PROTOCOL_PINS, "paired_runtime"])
    )
    args = parser.parse_args()
    prepare(args.destination, args.study)
