#!/usr/bin/env node
/**
 * Local snapshot validator and R2 upload-plan generator for Factor API v1.
 *
 * - Pure Node.js stdlib (zero dependencies, zero hardcoded secrets/tokens).
 * - Hashes EXACT raw file bytes (never re-serializes before verifying SHA-256,
 *   avoiding Python `100.0` vs JS `100` serialization drift).
 * - Validates strict finite JSON, allowlist identity, coverage reconciliation,
 *   min_coverage_ratio, research_only=true, trade_ready=false, and pointer binding.
 * - Emits an upload plan ordered safely: immutable objects FIRST, latest pointer LAST.
 *
 * Usage:
 *   node scripts/validate-and-pack-snapshot.mjs \
 *     --store-root <path-to-artifacts/factor_results> \
 *     --factor-id ohlcv.momentum.ret_5d \
 *     --version 1.0 \
 *     --pool us_selected_equities_v2 \
 *     [--snapshot-id <id>] \
 *     [--prefix factor_results/v1] \
 *     [--allowlist ../../configs/factor_api/publication_allowlist.json] \
 *     [--bucket alpha-engine-factor-snapshots] \
 *     [--out-plan <path.upload-plan.json>]
 */

import { createHash } from "node:crypto";
import { existsSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import {
  isPlainObject, isSafeComponent, MAX_SNAPSHOT_BYTES, normalizeStorePrefix, parseStrictJsonBytes,
  validateAllowlist, validatePointer, validateReceipt, validateSnapshotBindings,
} from "../src/contracts.ts";

export const DEFAULT_ALLOWLIST_PATH = fileURLToPath(
  new URL("../../../configs/factor_api/publication_allowlist.json", import.meta.url),
);

function assertSafeComponent(value, label) {
  if (typeof value !== "string" || !isSafeComponent(value)) {
    throw new Error(`Invalid ${label}: ${String(value)}`);
  }
  return value;
}

function readStrictJsonFile(filePath, label) {
  const stat = statSync(filePath, { throwIfNoEntry: false });
  if (!stat?.isFile() || stat.size > MAX_SNAPSHOT_BYTES) {
    throw new Error(`Missing or oversized ${label}: ${filePath}`);
  }
  const bytes = readFileSync(filePath);
  const parsed = parseStrictJsonBytes(bytes);
  return { parsed, sha256: createHash("sha256").update(bytes).digest("hex"), sizeBytes: bytes.byteLength };
}

export function validateAndBuildUploadPlan(opts) {
  const storeRoot = resolve(opts.storeRoot);
  const prefix = normalizeStorePrefix(opts.prefix);
  const factorId = assertSafeComponent(opts.factorId, "factor-id");
  const version = assertSafeComponent(opts.version, "version");
  const poolId = assertSafeComponent(opts.poolId, "pool");
  const bucketName = opts.bucket ?? "alpha-engine-factor-snapshots";
  const includePointer = opts.includePointer !== false;

  const { parsed } = readStrictJsonFile(opts.allowlistPath ?? DEFAULT_ALLOWLIST_PATH, "allowlist");
  const entry = validateAllowlist(parsed).entries.find(e =>
    e.factor_id === factorId && e.factor_version === version && e.pool_id === poolId);
  if (!entry) throw new Error("Snapshot identity not found in allowlist");

  const prefixParts = prefix.split("/");
  const baseDir = join(storeRoot, ...prefixParts);

  // Canonical latest pointer path matches src/factor_api/store.py:437 (no .json suffix).
  const pointerRelKey = `${prefix}/latest/${factorId}/${version}/${poolId}`;
  const pointerFile = join(baseDir, "latest", factorId, version, poolId);

  let pointerInfo = null;
  let snapshotId = opts.snapshotId ? assertSafeComponent(opts.snapshotId, "snapshot-id") : null;
  if (includePointer && existsSync(pointerFile)) {
    pointerInfo = readStrictJsonFile(pointerFile, "latest pointer");
    const ptr = validatePointer(pointerInfo.parsed, factorId, version, poolId);
    if (!snapshotId) {
      snapshotId = ptr.snapshot_id;
    }
  } else if (!snapshotId) {
    throw new Error(`No --snapshot-id provided and latest pointer not found at ${pointerFile}`);
  }

  const receiptRelKey = `${prefix}/snapshots/${factorId}/${version}/${poolId}/${snapshotId}.json`;
  const receiptFile = join(baseDir, "snapshots", factorId, version, poolId, `${snapshotId}.json`);
  const receiptInfo = readStrictJsonFile(receiptFile, "receipt");
  const receipt = validateReceipt(receiptInfo.parsed);
  if (receipt.snapshot_id !== snapshotId) throw new Error("Receipt snapshot ID mismatch");

  const indexRelKey = `${prefix}/snapshot_index/${snapshotId}.json`;
  const indexFile = join(baseDir, "snapshot_index", `${snapshotId}.json`);
  const indexInfo = readStrictJsonFile(indexFile, "snapshot_index");
  if (indexInfo.sha256 !== receiptInfo.sha256) {
    throw new Error("snapshot_index bytes differ from canonical snapshot receipt");
  }

  const payloadRelKey = `${prefix}/objects/sha256/${receipt.payload_sha256}.json`;
  const payloadFile = join(baseDir, "objects", "sha256", `${receipt.payload_sha256}.json`);
  const payloadInfo = readStrictJsonFile(payloadFile, "payload");
  if (payloadInfo.sha256 !== receipt.payload_sha256) {
    throw new Error(
      `Payload SHA-256 mismatch: expected ${receipt.payload_sha256}, got ${payloadInfo.sha256}`,
    );
  }


  const manifestRelKey = `${prefix}/manifests/sha256/${receipt.manifest_sha256}.json`;
  const manifestFile = join(baseDir, "manifests", "sha256", `${receipt.manifest_sha256}.json`);
  const manifestInfo = readStrictJsonFile(manifestFile, "manifest");
  if (manifestInfo.sha256 !== receipt.manifest_sha256) {
    throw new Error(
      `Manifest SHA-256 mismatch: expected ${receipt.manifest_sha256}, got ${manifestInfo.sha256}`,
    );
  }
  const { manifest } = validateSnapshotBindings(payloadInfo.parsed, manifestInfo.parsed, entry, receipt);
  if (opts.production && (manifest.source.kind !== "governed_research_slice" ||
      !manifest.source.slice_id?.startsWith("slice_"))) {
    throw new Error("Production requires a governed research slice");
  }

  // Ordered upload steps: immutable objects FIRST, mutable latest pointer LAST.
  const uploads = [
    {
      step: 1,
      kind: "payload",
      immutable: true,
      object_key: payloadRelKey,
      local_file: payloadFile,
      sha256: payloadInfo.sha256,
      size_bytes: payloadInfo.sizeBytes,
      content_type: "application/json; charset=utf-8",
    },
    {
      step: 2,
      kind: "manifest",
      immutable: true,
      object_key: manifestRelKey,
      local_file: manifestFile,
      sha256: manifestInfo.sha256,
      size_bytes: manifestInfo.sizeBytes,
      content_type: "application/json; charset=utf-8",
    },
    {
      step: 3,
      kind: "receipt",
      immutable: true,
      object_key: receiptRelKey,
      local_file: receiptFile,
      sha256: receiptInfo.sha256,
      size_bytes: receiptInfo.sizeBytes,
      content_type: "application/json; charset=utf-8",
    },
    {
      step: 4,
      kind: "snapshot_index",
      immutable: true,
      object_key: indexRelKey,
      local_file: indexFile,
      sha256: indexInfo.sha256,
      size_bytes: indexInfo.sizeBytes,
      content_type: "application/json; charset=utf-8",
    },
  ];

  const shouldUploadPointer =
    includePointer && pointerInfo !== null && pointerInfo.parsed.snapshot_id === snapshotId;
  if (shouldUploadPointer) {
    const ptr = pointerInfo.parsed;
    if (
      ptr.payload_sha256 !== receipt.payload_sha256 ||
      ptr.manifest_sha256 !== receipt.manifest_sha256 ||
      ptr.revision !== receipt.revision ||
      ptr.as_of !== receipt.as_of
    ) {
      throw new Error("Latest pointer binding does not match receipt");
    }
    uploads.push({
      step: 5,
      kind: "latest_pointer",
      immutable: false,
      object_key: pointerRelKey,
      local_file: pointerFile,
      sha256: pointerInfo.sha256,
      size_bytes: pointerInfo.sizeBytes,
      content_type: "application/json; charset=utf-8",
    });
  }

  const sliceId =
    isPlainObject(manifest.source) && typeof manifest.source.slice_id === "string"
      ? manifest.source.slice_id
      : null;
  const warnings = [];
  if (sliceId && sliceId.startsWith("synthetic:")) {
    warnings.push("Snapshot source is synthetic_fixture (contract testing only, not market data).");
  }

  return {
    schema_version: "factor_api_r2_upload_plan_v1",
    bucket: bucketName,
    prefix,
    factor_id: factorId,
    factor_version: version,
    pool: poolId,
    snapshot_id: snapshotId,
    as_of: receipt.as_of,
    revision: receipt.revision,
    coverage: payloadInfo.parsed.coverage,
    research_only: true,
    trade_ready: false,
    warnings,
    uploads,
    commands_template: uploads.map(
      (u) =>
        `npx wrangler r2 object put "${bucketName}/${u.object_key}" --file "${u.local_file}" --content-type "${u.content_type}" --remote`,
    ),
  };
}

function parseCliArgs(argv) {
  const args = {};
  for (let i = 0; i < argv.length; i += 1) {
    const flag = argv[i];
    if (flag === "--no-pointer") {
      args.includePointer = false;
      continue;
    }
    const next = argv[i + 1];
    if (next === undefined) {
      throw new Error(`Missing value for flag ${flag}`);
    }
    switch (flag) {
      case "--store-root":
        args.storeRoot = next;
        break;
      case "--factor-id":
        args.factorId = next;
        break;
      case "--version":
        args.version = next;
        break;
      case "--pool":
        args.poolId = next;
        break;
      case "--snapshot-id":
        args.snapshotId = next;
        break;
      case "--prefix":
        args.prefix = next;
        break;
      case "--allowlist":
        args.allowlistPath = next;
        break;
      case "--bucket":
        args.bucket = next;
        break;
      case "--out-plan":
        args.outPlan = next;
        break;
      default:
        throw new Error(`Unknown flag: ${flag}`);
    }
    i += 1;
  }
  return args;
}

if (import.meta.main) {
  try {
    const args = parseCliArgs(process.argv.slice(2));
    for (const required of ["storeRoot", "factorId", "version", "poolId"]) {
      if (!args[required]) {
        throw new Error(`Missing required argument for ${required}`);
      }
    }
    const plan = validateAndBuildUploadPlan(args);
    const json = JSON.stringify(plan, null, 2) + "\n";
    if (args.outPlan) {
      writeFileSync(resolve(args.outPlan), json, "utf-8");
    }
    process.stdout.write(json);
  } catch (err) {
    process.stderr.write(`ERROR: ${err instanceof Error ? err.message : String(err)}\n`);
    process.exit(1);
  }
}
