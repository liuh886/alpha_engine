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
 *     [--allowlist src/config/publication_allowlist.json] \
 *     [--bucket alpha-engine-factor-snapshots] \
 *     [--out-plan <path.upload-plan.json>]
 */

import { createHash } from "node:crypto";
import { existsSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const SHA256_RE = /^[0-9a-f]{64}$/;
const SAFE_COMPONENT_RE = /^[A-Za-z0-9._-]+$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const ROW_REASONS = new Set([
  "not_listed",
  "suspended",
  "insufficient_history",
  "missing_data",
  "not_applicable",
]);
const EXCLUDED_FROM_ELIGIBLE = new Set([
  "not_listed",
  "suspended",
  "not_applicable",
]);

function isPlainObject(value) {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function sha256Hex(buffer) {
  return createHash("sha256").update(buffer).digest("hex");
}

function assertSafeComponent(value, label) {
  if (
    typeof value !== "string" ||
    !value ||
    value.length > 220 ||
    value === "." ||
    value === ".." ||
    value.includes("..") ||
    !SAFE_COMPONENT_RE.test(value)
  ) {
    throw new Error(`Invalid ${label}: ${String(value)}`);
  }
  return value;
}

function assertSafePrefix(prefix) {
  const normalized = String(prefix).trim().replace(/^\/+|\/+$/g, "");
  if (!normalized) {
    throw new Error("Store prefix must be non-empty");
  }
  for (const part of normalized.split("/")) {
    assertSafeComponent(part, "prefix segment");
  }
  return normalized;
}

function assertFiniteJson(value, path = "$") {
  if (value === null || typeof value === "string" || typeof value === "boolean") {
    return;
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) {
      throw new Error(`Non-finite number at ${path}`);
    }
    return;
  }
  if (Array.isArray(value)) {
    for (let i = 0; i < value.length; i += 1) {
      assertFiniteJson(value[i], `${path}[${i}]`);
    }
    return;
  }
  if (isPlainObject(value)) {
    for (const [k, v] of Object.entries(value)) {
      assertFiniteJson(v, `${path}.${k}`);
    }
    return;
  }
  throw new Error(`Unsupported JSON type at ${path}`);
}

function readStrictJsonFile(filePath, label) {
  if (!existsSync(filePath) || !statSync(filePath).isFile()) {
    throw new Error(`Missing ${label}: ${filePath}`);
  }
  const bytes = readFileSync(filePath);
  const text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  let parsed;
  try {
    parsed = JSON.parse(text);
  } catch (err) {
    throw new Error(`Malformed JSON in ${label} (${filePath}): ${err.message}`);
  }
  assertFiniteJson(parsed, label);
  return { bytes, parsed, sha256: sha256Hex(bytes), sizeBytes: bytes.byteLength };
}

function findAllowlistEntry(allowlist, factorId, version, poolId) {
  if (
    !isPlainObject(allowlist) ||
    allowlist.schema_version !== "factor_publication_allowlist_v1" ||
    allowlist.api_version !== "v1" ||
    allowlist.research_only !== true ||
    allowlist.trade_ready !== false ||
    !Array.isArray(allowlist.entries)
  ) {
    throw new Error("Invalid publication allowlist document");
  }
  const match = allowlist.entries.find(
    (entry) =>
      isPlainObject(entry) &&
      entry.factor_id === factorId &&
      entry.factor_version === version &&
      entry.pool_id === poolId,
  );
  if (!match) {
    throw new Error(`Identity not found in allowlist: ${factorId}@${version}/${poolId}`);
  }
  return match;
}

function validatePayloadAndCoverage(payload, entry, receipt) {
  const required = [
    "factor_id",
    "factor_version",
    "pool",
    "market",
    "as_of",
    "expected_session",
    "evidence_status",
    "evidence_id",
    "coverage",
    "unit",
    "rows",
    "research_only",
    "trade_ready",
  ];
  for (const field of required) {
    if (!(field in payload)) {
      throw new Error(`Payload missing required field: ${field}`);
    }
  }
  if (payload.research_only !== true || payload.trade_ready !== false) {
    throw new Error("Payload violates research_only=true / trade_ready=false boundary");
  }
  if (
    payload.factor_id !== entry.factor_id ||
    payload.factor_version !== entry.factor_version ||
    payload.pool !== entry.pool_id ||
    payload.market !== entry.market ||
    payload.evidence_status !== entry.evidence_status ||
    payload.evidence_id !== entry.evidence_id ||
    payload.unit !== entry.unit
  ) {
    throw new Error("Payload identity/evidence differs from allowlist");
  }
  if (payload.as_of !== receipt.as_of) {
    throw new Error("Payload as_of differs from receipt");
  }
  const cov = payload.coverage;
  if (!isPlainObject(cov)) {
    throw new Error("Payload coverage must be an object");
  }
  if (
    !Number.isInteger(cov.total) ||
    cov.total < 1 ||
    !Number.isInteger(cov.eligible) ||
    cov.eligible < 1 ||
    !Number.isInteger(cov.valid) ||
    cov.valid < 0 ||
    !(cov.valid <= cov.eligible && cov.eligible <= cov.total)
  ) {
    throw new Error("Payload coverage ordering invalid");
  }
  if (!Array.isArray(payload.rows) || payload.rows.length !== cov.total) {
    throw new Error("Payload rows length must equal coverage.total");
  }
  const seen = new Set();
  let countedValid = 0;
  let countedEligible = 0;
  const excludedCounts = {};
  for (let i = 0; i < payload.rows.length; i += 1) {
    const row = payload.rows[i];
    if (!isPlainObject(row)) {
      throw new Error(`Row ${i} must be an object`);
    }
    const keys = Object.keys(row).sort().join(",");
    if (keys !== "rank_desc,reason,symbol,value") {
      throw new Error(`Row ${i} must have exactly symbol/value/rank_desc/reason`);
    }
    if (typeof row.symbol !== "string" || !row.symbol.trim() || seen.has(row.symbol)) {
      throw new Error(`Row ${i} symbol invalid or duplicated`);
    }
    seen.add(row.symbol);
    if (row.value === null) {
      if (row.rank_desc !== null || typeof row.reason !== "string" || !ROW_REASONS.has(row.reason)) {
        throw new Error(`Row ${i} invalid null row`);
      }
      excludedCounts[row.reason] = (excludedCounts[row.reason] ?? 0) + 1;
      if (!EXCLUDED_FROM_ELIGIBLE.has(row.reason)) {
        countedEligible += 1;
      }
    } else {
      if (
        typeof row.value !== "number" ||
        !Number.isFinite(row.value) ||
        row.reason !== null ||
        typeof row.rank_desc !== "number" ||
        !Number.isFinite(row.rank_desc) ||
        row.rank_desc < 1
      ) {
        throw new Error(`Row ${i} invalid numeric row`);
      }
      countedValid += 1;
      countedEligible += 1;
    }
  }
  if (countedValid !== cov.valid || countedEligible !== cov.eligible) {
    throw new Error("Payload coverage counts do not reconcile with rows");
  }
  if (cov.excluded !== undefined) {
    if (!isPlainObject(cov.excluded)) {
      throw new Error("Payload coverage.excluded must be an object");
    }
    const a = Object.keys(cov.excluded).sort();
    const b = Object.keys(excludedCounts).sort();
    if (a.length !== b.length || a.some((k, idx) => k !== b[idx] || cov.excluded[k] !== excludedCounts[k])) {
      throw new Error("Payload coverage.excluded does not reconcile with rows");
    }
  }
  const ratio = cov.valid / cov.eligible;
  if (ratio < entry.min_coverage_ratio) {
    throw new Error(`Coverage ratio ${ratio.toFixed(6)} below allowlist threshold ${entry.min_coverage_ratio}`);
  }
}

export function validateAndBuildUploadPlan(opts) {
  const storeRoot = resolve(opts.storeRoot);
  const prefix = assertSafePrefix(opts.prefix ?? "factor_results/v1");
  const factorId = assertSafeComponent(opts.factorId, "factor-id");
  const version = assertSafeComponent(opts.version, "version");
  const poolId = assertSafeComponent(opts.poolId, "pool");
  const bucketName = opts.bucket ?? "alpha-engine-factor-snapshots";
  const includePointer = opts.includePointer !== false;

  const allowlistPath = resolve(
    opts.allowlistPath ??
      join(fileURLToPath(new URL(".", import.meta.url)), "..", "src", "config", "publication_allowlist.json"),
  );
  const { parsed: allowlist } = readStrictJsonFile(allowlistPath, "allowlist");
  const entry = findAllowlistEntry(allowlist, factorId, version, poolId);

  const prefixParts = prefix.split("/");
  const baseDir = join(storeRoot, ...prefixParts);

  // Canonical latest pointer path matches src/factor_api/store.py:437 (no .json suffix).
  const pointerRelKey = `${prefix}/latest/${factorId}/${version}/${poolId}`;
  const pointerFile = join(baseDir, "latest", factorId, version, poolId);

  let pointerInfo = null;
  let snapshotId = opts.snapshotId ? assertSafeComponent(opts.snapshotId, "snapshot-id") : null;
  if (includePointer && existsSync(pointerFile)) {
    pointerInfo = readStrictJsonFile(pointerFile, "latest pointer");
    const ptr = pointerInfo.parsed;
    if (
      !isPlainObject(ptr) ||
      ptr.factor_id !== factorId ||
      ptr.factor_version !== version ||
      ptr.pool !== poolId ||
      !DATE_RE.test(String(ptr.as_of ?? "")) ||
      !Number.isInteger(ptr.revision) ||
      ptr.revision < 1 ||
      !Number.isInteger(ptr.generation) ||
      ptr.generation < 1
    ) {
      throw new Error("Invalid latest pointer schema or identity");
    }
    assertSafeComponent(ptr.snapshot_id, "pointer.snapshot_id");
    if (!snapshotId) {
      snapshotId = ptr.snapshot_id;
    }
  } else if (!snapshotId) {
    throw new Error(`No --snapshot-id provided and latest pointer not found at ${pointerFile}`);
  }

  const receiptRelKey = `${prefix}/snapshots/${factorId}/${version}/${poolId}/${snapshotId}.json`;
  const receiptFile = join(baseDir, "snapshots", factorId, version, poolId, `${snapshotId}.json`);
  const receiptInfo = readStrictJsonFile(receiptFile, "receipt");
  const receipt = receiptInfo.parsed;

  if (
    !isPlainObject(receipt) ||
    receipt.schema_version !== "factor_result_receipt_v1" ||
    receipt.research_only !== true ||
    receipt.trade_ready !== false ||
    receipt.snapshot_id !== snapshotId ||
    receipt.factor_id !== factorId ||
    receipt.factor_version !== version ||
    receipt.pool !== poolId ||
    receipt.market !== entry.market ||
    !DATE_RE.test(String(receipt.as_of ?? "")) ||
    !SHA256_RE.test(String(receipt.payload_sha256 ?? "")) ||
    !SHA256_RE.test(String(receipt.manifest_sha256 ?? "")) ||
    !SHA256_RE.test(String(receipt.input_identity_sha256 ?? "")) ||
    !SHA256_RE.test(String(receipt.assembly_identity_sha256 ?? ""))
  ) {
    throw new Error("Receipt schema, identity, or SHA-256 fields invalid");
  }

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
  validatePayloadAndCoverage(payloadInfo.parsed, entry, receipt);

  const manifestRelKey = `${prefix}/manifests/sha256/${receipt.manifest_sha256}.json`;
  const manifestFile = join(baseDir, "manifests", "sha256", `${receipt.manifest_sha256}.json`);
  const manifestInfo = readStrictJsonFile(manifestFile, "manifest");
  if (manifestInfo.sha256 !== receipt.manifest_sha256) {
    throw new Error(
      `Manifest SHA-256 mismatch: expected ${receipt.manifest_sha256}, got ${manifestInfo.sha256}`,
    );
  }
  const manifest = manifestInfo.parsed;
  if (
    !isPlainObject(manifest) ||
    manifest.schema_version !== "factor_result_manifest_v1" ||
    manifest.snapshot_id !== snapshotId ||
    manifest.payload_sha256 !== receipt.payload_sha256 ||
    manifest.factor_id !== entry.factor_id ||
    manifest.factor_version !== entry.factor_version ||
    manifest.pool !== entry.pool_id ||
    manifest.market !== entry.market ||
    manifest.research_only !== true ||
    manifest.trade_ready !== false ||
    !isPlainObject(manifest.definition) ||
    manifest.definition.implementation_hash !== entry.definition_hash ||
    !isPlainObject(manifest.pool_definition) ||
    manifest.pool_definition.pool_version !== entry.pool_version ||
    manifest.research_receipt_sha256 !== entry.research_receipt_sha256 ||
    manifest.approval_record_sha256 !== entry.approval_record_sha256
  ) {
    throw new Error("Manifest identity does not match allowlist/receipt");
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

if (process.argv[1] && resolve(process.argv[1]) === resolve(fileURLToPath(import.meta.url))) {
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
