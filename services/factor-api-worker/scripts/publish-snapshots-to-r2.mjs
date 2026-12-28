#!/usr/bin/env node
/**
 * Atomic, idempotent R2 uploader for validated Factor API v1 snapshots.
 *
 * - Node stdlib with a scoped curl/SigV4 transport or interactive Wrangler.
 * - Reuses validateAndBuildUploadPlan() from ./validate-and-pack-snapshot.mjs
 *   (raw-byte SHA-256, strict finite JSON, allowlist identity, coverage gate).
 * - Uploads strictly in atomic order:
 *     payload -> manifest -> receipt -> snapshot_index -> latest_pointer LAST.
 * - Idempotent across fresh CI runners: skips already-uploaded immutable
 *   objects/manifests/receipts/snapshot_index when bytes match, fails closed on
 *   any immutable byte mismatch, and never downgrades latest_pointer.
 * - Legacy Wrangler mode skips (exit 0) when --skip-if-missing-secrets is set and
 *   CLOUDFLARE_API_TOKEN or CLOUDFLARE_ACCOUNT_ID is absent.
 * - Never prints secret values and only uploads allowlisted factor keys under
 *   <prefix>/{objects/sha256,manifests/sha256,snapshots,snapshot_index,latest}/.
 */

import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";

import {
  isPlainObject, normalizeStorePrefix, parseStrictJsonBytes, validateAllowlist, validatePointer,
  validateReceipt, validateSnapshotBindings,
} from "../src/contracts.ts";
import { DEFAULT_ALLOWLIST_PATH, validateAndBuildUploadPlan } from "./validate-and-pack-snapshot.mjs";

export const WRANGLER_PIN = "wrangler@4.177.0";
export const DEFAULT_BUCKET = "alpha-engine-factor-snapshots";
export const DEFAULT_PREFIX = "factor_results/v1";
export const DEFAULT_STORAGE_CLASS = "Standard";
const JSON_CONTENT_TYPE = "application/json; charset=utf-8";

const BUCKET_RE = /^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/;
const EXPECTED_IMMUTABLE_ORDER = ["payload", "manifest", "receipt", "snapshot_index"];
const ALLOWED_KEY_SEGMENTS = new Set([
  "objects",
  "manifests",
  "snapshots",
  "snapshot_index",
  "latest",
]);
// A generic 404 can be an account, bucket, npm registry or proxy error.
// Only an explicit missing *object* allows the caller to attempt a write.
const MISSING_OBJECT_RE = /specified key does not exist|\bNoSuchKey\b|code[:\s"]*10007\b|object not found/i;
const R2_FAILURES = [
  ["tool", /\bnpm (?:error|err!)|cannot find module|could not determine executable|spawnSync .* ENOENT/i],
  ["auth", /\b(?:401|9109|10000|10001)\b|authentication error|invalid (?:api )?token|not authenticated|invalid request headers/i],
  ["denied", /\b403\b|permission denied|unauthorized|forbidden|access denied/i],
  ["bucket", /NoSuchBucket|bucket .*does not exist|unknown bucket/i],
  ["rate", /\b429\b|rate limit|too many requests/i],
  ["transport", /\b(?:5\d\d|ECONNRESET|EAI_AGAIN|ETIMEDOUT|ENOTFOUND|ECONNREFUSED)\b|network|fetch failed|timed? ?out/i],
];

export function classifyR2Failure(operation, err) {
  const out = [err?.stderr, err?.stdout, err?.message].join("\n");
  const kind = R2_FAILURES.find(([, re]) => re.test(out))?.[0];
  if (!kind && operation === "get" && isMissingR2ObjectError(out)) return null;
  // Never return or log Wrangler's output. It may contain headers or identifiers.
  return new Error("r2_" + (operation === "get" ? "read_" : "write_") + (kind ?? "failed"));
}

function publicFailureCode(message) {
  if (/^r2_(read|write)_(auth|denied|bucket|rate|tool|transport|precondition|failed)$/.test(message)) return message;
  if (/^Pointer conflict/.test(message)) return "pointer_conflict";
  if (/^(Immutable object|Receipt) conflict/.test(message)) return "immutable_conflict";
  if (/^Missing or corrupt R2 object/.test(message)) return "readback_failed";
  return "contract_or_input";
}

// Explicit allowlist. Do not copy arbitrary fields from a private report into public CI.
export function publicationSummary(report) {
  const counts = {};
  for (const row of report.results) {
    const code = ["published", "already_published", "published_historical_kept_newer",
      "dry_run_validated", "missing_local_snapshot"].includes(row.status)
      ? row.status : publicFailureCode(String(row.error ?? ""));
    counts[code] = (counts[code] ?? 0) + 1;
  }
  const status = ["ok", "dry_run_ok", "skipped_missing_secrets"].includes(report.status)
    ? report.status : "partial_or_failed";
  return { status, total: report.results.length, counts };
}

function sha256Hex(buffer) {
  return createHash("sha256").update(buffer).digest("hex");
}

function assertValidBucket(bucket) {
  if (typeof bucket !== "string" || !BUCKET_RE.test(bucket)) {
    throw new Error(`Invalid R2 bucket name: ${String(bucket)}`);
  }
  return bucket;
}

function assertAllowedObjectKey(objectKey, prefix) {
  const normalizedPrefix = `${prefix.replace(/^\/+|\/+$/g, "")}/`;
  if (
    typeof objectKey !== "string" ||
    !objectKey.startsWith(normalizedPrefix) ||
    objectKey.includes("..") ||
    objectKey.includes("\\") ||
    objectKey.includes("\0")
  ) {
    throw new Error(`Refusing disallowed R2 object key: ${String(objectKey)}`);
  }
  const rest = objectKey.slice(normalizedPrefix.length);
  const parts = rest.split("/");
  if (!ALLOWED_KEY_SEGMENTS.has(parts[0])) {
    throw new Error(`Refusing R2 key outside Factor API store layout: ${objectKey}`);
  }
  if (parts[0] === "latest" && objectKey.endsWith(".json")) {
    throw new Error(`Latest pointer key must not end with .json: ${objectKey}`);
  }
  if (parts[0] === "objects" && parts[1] !== "sha256") {
    throw new Error(`Invalid objects key layout: ${objectKey}`);
  }
  if (parts[0] === "manifests" && parts[1] !== "sha256") {
    throw new Error(`Invalid manifests key layout: ${objectKey}`);
  }
  return objectKey;
}

function assertAtomicUploadPlan(plan, prefix) {
  if (!isPlainObject(plan) || !Array.isArray(plan.uploads) || plan.uploads.length < 4) {
    throw new Error("Invalid upload plan: expected at least 4 ordered steps");
  }
  if (plan.research_only !== true || plan.trade_ready !== false) {
    throw new Error("Upload plan violates research_only=true / trade_ready=false boundary");
  }
  for (let i = 0; i < EXPECTED_IMMUTABLE_ORDER.length; i += 1) {
    const step = plan.uploads[i];
    if (
      !isPlainObject(step) ||
      step.step !== i + 1 ||
      step.kind !== EXPECTED_IMMUTABLE_ORDER[i] ||
      step.immutable !== true
    ) {
      throw new Error(
        `Atomic upload order violation at index ${i}: expected immutable ${EXPECTED_IMMUTABLE_ORDER[i]}`,
      );
    }
    assertAllowedObjectKey(step.object_key, prefix);
  }
  if (plan.uploads.length === 5) {
    const last = plan.uploads[4];
    if (!isPlainObject(last) || last.step !== 5 || last.kind !== "latest_pointer" || last.immutable !== false) {
      throw new Error("Atomic upload order violation: step 5 must be mutable latest_pointer");
    }
    assertAllowedObjectKey(last.object_key, prefix);
  } else if (plan.uploads.length !== 4) {
    throw new Error(`Unexpected upload plan step count: ${plan.uploads.length}`);
  }
}

export function isMissingR2ObjectError(outputText) {
  return MISSING_OBJECT_RE.test(String(outputText ?? ""));
}

function compareSessionRevision(a, b) {
  const asOfA = String(a.as_of ?? "");
  const asOfB = String(b.as_of ?? "");
  if (asOfA !== asOfB) {
    return asOfA < asOfB ? -1 : 1;
  }
  const revA = Number(a.revision ?? 0);
  const revB = Number(b.revision ?? 0);
  if (revA !== revB) {
    return revA < revB ? -1 : 1;
  }
  return 0;
}

function buildWranglerPutArgs(bucket, objectKey, localFile, contentType, storageClass) {
  return [
    "--yes",
    WRANGLER_PIN,
    "r2",
    "object",
    "put",
    `${bucket}/${objectKey}`,
    "--file",
    localFile,
    "--content-type",
    contentType,
    "--storage-class",
    storageClass,
    "--remote",
  ];
}

function resolveNpxInvocation() {
  if (process.platform === "win32") {
    const bundled = join(dirname(process.execPath), "node_modules", "npm", "bin", "npx-cli.js");
    if (existsSync(bundled)) {
      return { cmd: process.execPath, prefixArgs: [bundled] };
    }
    return { cmd: "npx.cmd", prefixArgs: [] };
  }
  return { cmd: "npx", prefixArgs: [] };
}

export function createWranglerR2Client({ env = process.env, cwd = process.cwd() } = {}) {
  const { cmd, prefixArgs } = resolveNpxInvocation();

  return {
    getObject(bucket, objectKey) {
      const tempDir = mkdtempSync(join(tmpdir(), "factor-r2-get-"));
      const tempFile = join(tempDir, "object.json");
      try {
        execFileSync(
          cmd,
          [
            ...prefixArgs,
            "--yes",
            WRANGLER_PIN,
            "r2",
            "object",
            "get",
            `${bucket}/${objectKey}`,
            "--file",
            tempFile,
            "--remote",
          ],
          {
            cwd,
            env,
            stdio: ["ignore", "pipe", "pipe"],
            encoding: "utf-8",
          },
        );
        return readFileSync(tempFile);
      } catch (err) {
        const failure = classifyR2Failure("get", err);
        if (failure === null) return null;
        throw failure;
      } finally {
        rmSync(tempDir, { recursive: true, force: true });
      }
    },

    putObject(bucket, objectKey, localFile, contentType = JSON_CONTENT_TYPE, storageClass = DEFAULT_STORAGE_CLASS) {
      try {
        execFileSync(
          cmd,
          [
            ...prefixArgs,
            ...buildWranglerPutArgs(bucket, objectKey, localFile, contentType, storageClass),
          ],
          {
            cwd,
            env,
            stdio: ["ignore", "pipe", "pipe"],
            encoding: "utf-8",
          },
        );
      } catch (err) {
        throw classifyR2Failure("put", err);
      }
    },
  };
}

/**
 * The bucket-only token works on the S3 endpoint. Use curl's built-in SigV4
 * with credentials on stdin. Do not hand secrets to npm, argv or log output.
 * Every put is conditional on the exact preceding read.
 */
export function createScopedR2Client({ env = process.env, invoke = execFileSync } = {}) {
  const { FACTOR_R2_ACCOUNT_ID: account, FACTOR_R2_ACCESS_KEY_ID: id,
    FACTOR_R2_SECRET_ACCESS_KEY: secret } = env;
  if (!/^[a-f0-9]{32}$/.test(account) || !/^[a-f0-9]{32}$/.test(id)
      || !/^[a-f0-9]{64}$/.test(secret)) throw new Error("Invalid scoped R2 configuration");
  const endpoint = `https://${account}.r2.cloudflarestorage.com/${DEFAULT_BUCKET}/`;
  const tags = new Map();
  function request(bucket, key, file) {
    if (bucket !== DEFAULT_BUCKET || !/^[a-zA-Z0-9._/-]+$/.test(key)
        || key.split("/").some((part) => !part || part === ".")) {
      throw new Error("Scoped writer requires the canonical bucket and key");
    }
    assertAllowedObjectKey(key, DEFAULT_PREFIX);
    const writing = file !== undefined;
    const op = writing ? "write" : "read";
    if (writing && !tags.has(key)) throw new Error("r2_write_precondition");
    const prior = tags.get(key);
    tags.delete(key);
    const dir = mkdtempSync(join(tmpdir(), "factor-scoped-"));
    try {
      const out = join(dir, "body");
      const args = [
        "-q", "--silent", "--proto", "=https", "--connect-timeout", "12", "--max-time", "60",
        "--aws-sigv4", "aws:amz:auto:s3", "--config", "-", "--output", out,
        "--write-out", "%{response_code}\\n%header{etag}",
        "--header", "x-amz-content-sha256: " + sha256Hex(writing ? readFileSync(file) : Buffer.alloc(0)),
      ];
      if (writing) {
        const mutable = key.startsWith(DEFAULT_PREFIX + "/latest/");
        if (!mutable && prior !== null) throw new Error("r2_write_precondition");
        args.push("--upload-file", file, "--header", "Content-Type: " + JSON_CONTENT_TYPE,
          "--header", prior === null ? "If-None-Match: *" : "If-Match: " + prior);
      } else {
        args.push("--retry", "2");
      }
      let response;
      try {
        response = invoke(process.platform === "win32" ? "curl.exe" : "curl", [...args, endpoint + key], {
          encoding: "utf8", timeout: 200000, windowsHide: true,
          input: 'user = "' + id + ':' + secret + '"\n',
          env: { PATH: process.env.PATH, ...(process.platform === "win32" ? { SystemRoot: process.env.SystemRoot } : {}) },
          stdio: ["pipe", "pipe", "pipe"],
        });
      } catch (err) {
        throw new Error("r2_" + op + (err?.code === "ENOENT" ? "_tool" : "_transport"));
      }
      const [status, tag] = response.trim().split(/\r?\n/);
      if (status === "200") {
        if (writing) return;
        if (!/^"[a-fA-F0-9-]+"$/.test(tag)) throw new Error("r2_read_failed");
        const bytes = readFileSync(out);
        tags.set(key, tag);
        return bytes;
      }
      // Generic HTTP 404, NoSuchBucket and denied access never authorize creation.
      const code = /<Code>([A-Za-z0-9]+)<\/Code>/.exec(existsSync(out) ? readFileSync(out, "utf8") : "")?.[1];
      if (!writing && status === "404" && code === "NoSuchKey") {
        tags.set(key, null);
        return null;
      }
      const kind = code === "NoSuchBucket" ? "bucket"
        : ["InvalidAccessKeyId", "SignatureDoesNotMatch"].includes(code) || status === "401" ? "auth"
        : status === "403" ? "denied" : status === "412" ? "precondition"
        : status === "429" ? "rate" : status.startsWith("5") ? "transport" : "failed";
      throw new Error("r2_" + op + "_" + kind);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  }
  return {
    getObject: (bucket, key) => request(bucket, key),
    putObject: (bucket, key, file) => request(bucket, key, file),
  };
}

function loadAllowlistEntries(allowlistPath, factorIds) {
  const raw = readFileSync(resolve(allowlistPath));
  const allowlist = validateAllowlist(parseStrictJsonBytes(raw));
  const filterSet = factorIds && factorIds.length > 0 ? new Set(factorIds) : null;
  const entries = allowlist.entries.filter(
    (entry) =>
      isPlainObject(entry) &&
      (!filterSet || filterSet.has(entry.factor_id)),
  );
  if (filterSet) {
    for (const id of filterSet) {
      if (!entries.some((entry) => entry.factor_id === id)) {
        throw new Error(`Requested factor_id is not in allowlist: ${id}`);
      }
    }
  }
  return entries;
}

function buildPointerPayload(receipt, generation, updatedAt) {
  return {
    schema_version: "factor_latest_pointer_v1",
    factor_id: receipt.factor_id,
    factor_version: receipt.factor_version,
    pool: receipt.pool,
    snapshot_id: receipt.snapshot_id,
    revision: receipt.revision,
    as_of: receipt.as_of,
    payload_sha256: receipt.payload_sha256,
    manifest_sha256: receipt.manifest_sha256,
    generation,
    updated_at: updatedAt,
  };
}

function publishPointerIfAdvancing({
  r2Client,
  bucket,
  pointerKey,
  targetReceipt,
  nowIso,
}) {
  const remotePointerBytes = r2Client.getObject(bucket, pointerKey);
  let remotePointer = null;
  if (remotePointerBytes !== null) {
    remotePointer = validatePointer(parseStrictJsonBytes(remotePointerBytes), targetReceipt.factor_id,
      targetReceipt.factor_version, targetReceipt.pool);
    const cmp = compareSessionRevision(targetReceipt, remotePointer);
    if (cmp < 0) {
      return { action: "kept_newer", generation: remotePointer.generation, as_of: remotePointer.as_of };
    }
    if (cmp === 0) {
      if (remotePointer.snapshot_id === targetReceipt.snapshot_id &&
          remotePointer.payload_sha256 === targetReceipt.payload_sha256 &&
          remotePointer.manifest_sha256 === targetReceipt.manifest_sha256) {
        return { action: "already_current", generation: remotePointer.generation, as_of: remotePointer.as_of };
      }
      throw new Error(
        `Pointer conflict at ${pointerKey}: same (as_of=${targetReceipt.as_of}, revision=${targetReceipt.revision}) with different snapshot_id`,
      );
    }
  }

  const nextGeneration = remotePointer ? Number(remotePointer.generation) + 1 : 1;
  if (!Number.isInteger(nextGeneration) || nextGeneration < 1) {
    throw new Error(`Invalid remote pointer generation at ${pointerKey}`);
  }
  const pointerDoc = buildPointerPayload(
    targetReceipt,
    nextGeneration,
    nowIso ?? targetReceipt.published_at,
  );
  const pointerBytes = Buffer.from(`${JSON.stringify(pointerDoc)}\n`, "utf-8");
  const tempDir = mkdtempSync(join(tmpdir(), "factor-r2-ptr-"));
  const tempFile = join(tempDir, "latest-pointer.json");
  try {
    writeFileSync(tempFile, pointerBytes);
    r2Client.putObject(bucket, pointerKey, tempFile, JSON_CONTENT_TYPE, DEFAULT_STORAGE_CLASS);
    verifyBytes(r2Client, bucket, pointerKey, sha256Hex(pointerBytes));
  } finally {
    rmSync(tempDir, { recursive: true, force: true });
  }
  return { action: "advanced", generation: nextGeneration, as_of: targetReceipt.as_of };
}

function verifyBytes(client, bucket, key, expected) {
  const bytes = client.getObject(bucket, key);
  if (bytes === null || sha256Hex(bytes) !== expected) {
    throw new Error(`Missing or corrupt R2 object at ${key}`);
  }
  return bytes;
}

function uploadImmutableStep({ r2Client, bucket, step, checkExisting }) {
  if (checkExisting) {
    const existingBytes = r2Client.getObject(bucket, step.object_key);
    if (existingBytes !== null) {
      const existingSha = sha256Hex(existingBytes);
      if (existingSha !== step.sha256) {
        throw new Error(
          `Immutable object conflict at ${step.object_key}: remote sha256=${existingSha} != local sha256=${step.sha256}`,
        );
      }
      return "skipped_existing_immutable";
    }
  }
  r2Client.putObject(bucket, step.object_key, step.local_file, step.content_type, DEFAULT_STORAGE_CLASS);
  verifyBytes(r2Client, bucket, step.object_key, step.sha256);
  return "uploaded";
}

export function publishSnapshotsToR2(opts) {
  const storeRoot = resolve(opts.storeRoot);
  const prefix = normalizeStorePrefix(opts.prefix ?? DEFAULT_PREFIX);
  const bucket = assertValidBucket(opts.bucket ?? DEFAULT_BUCKET);
  const dryRun = Boolean(opts.dryRun);
  const skipIfMissingSecrets = Boolean(opts.skipIfMissingSecrets);
  const requireAll = Boolean(opts.requireAll);
  const env = opts.env ?? process.env;
  const nowIso = opts.nowIso ?? null;

  const allowlistPath = resolve(opts.allowlistPath ?? DEFAULT_ALLOWLIST_PATH);

  if (opts.scopedR2 && opts.wranglerLogin) throw new Error("Choose a single R2 transport");
  if (!dryRun && !opts.scopedR2 && !opts.wranglerLogin && (!String(env.CLOUDFLARE_API_TOKEN ?? "").trim() || !String(env.CLOUDFLARE_ACCOUNT_ID ?? "").trim())) {
    if (skipIfMissingSecrets) {
      return {
        status: "skipped_missing_secrets",
        bucket,
        prefix,
        dry_run: false,
        reason: "CLOUDFLARE_API_TOKEN or CLOUDFLARE_ACCOUNT_ID is not set",
        results: [],
      };
    }
    throw new Error("Missing CLOUDFLARE_API_TOKEN or CLOUDFLARE_ACCOUNT_ID");
  }

  const entries = loadAllowlistEntries(allowlistPath, opts.factorIds);
  const r2Client = dryRun ? null : (opts.r2Client ?? (opts.scopedR2
    ? createScopedR2Client({ env }) : createWranglerR2Client({ env, cwd: opts.cwd })));
  const results = [];
  let hasError = false;

  for (const entry of entries) {
    const label = `${entry.factor_id}@${entry.factor_version}/${entry.pool_id}`;
    const pointerFile = join(
      storeRoot,
      ...prefix.split("/"),
      "latest",
      entry.factor_id,
      entry.factor_version,
      entry.pool_id,
    );
    if (!existsSync(pointerFile)) {
      if (requireAll) {
        hasError = true;
      }
      results.push({
        factor_id: entry.factor_id,
        factor_version: entry.factor_version,
        pool: entry.pool_id,
        status: "missing_local_snapshot",
        reason: `pointer not found: ${pointerFile}`,
      });
      continue;
    }

    try {
      const plan = validateAndBuildUploadPlan({
        storeRoot,
        factorId: entry.factor_id,
        version: entry.factor_version,
        poolId: entry.pool_id,
        prefix,
        allowlistPath,
        bucket,
        includePointer: true,
        production: !dryRun,
      });
      assertAtomicUploadPlan(plan, prefix);
      if (plan.uploads.length !== 5) {
        throw new Error(`Expected latest_pointer step in upload plan for ${label}`);
      }

      if (dryRun) {
        results.push({
          factor_id: entry.factor_id,
          factor_version: entry.factor_version,
          pool: entry.pool_id,
          snapshot_id: plan.snapshot_id,
          as_of: plan.as_of,
          revision: plan.revision,
          coverage: plan.coverage,
          status: "dry_run_validated",
          upload_order: plan.uploads.map((u) => ({
            step: u.step,
            kind: u.kind,
            immutable: u.immutable,
            object_key: u.object_key,
            sha256: u.sha256,
            storage_class: DEFAULT_STORAGE_CLASS,
          })),
          commands: plan.uploads.map((u) =>
            `npx ${buildWranglerPutArgs(bucket, u.object_key, u.local_file, u.content_type, DEFAULT_STORAGE_CLASS)
              .map((arg) => (/[\s;]/.test(arg) ? `"${arg}"` : arg))
              .join(" ")}`,
          ),
        });
        continue;
      }

      const [payloadStep, manifestStep, receiptStep, indexStep, pointerStep] = plan.uploads;
      const localReceipt = validateReceipt(parseStrictJsonBytes(readFileSync(receiptStep.local_file)));
      const stepOutcomes = {};

      // Check canonical receipt first so repeated CI runs for the same as_of/payload
      // never overwrite immutable receipt/manifest metadata generated with a new timestamp.
      const remoteReceiptBytes = r2Client.getObject(bucket, receiptStep.object_key);
      let targetReceipt = localReceipt;
      if (remoteReceiptBytes !== null) {
        const remoteReceipt = validateReceipt(parseStrictJsonBytes(remoteReceiptBytes));
        if (remoteReceipt.snapshot_id !== localReceipt.snapshot_id ||
            remoteReceipt.payload_sha256 !== localReceipt.payload_sha256 ||
            remoteReceipt.as_of !== localReceipt.as_of || remoteReceipt.revision !== localReceipt.revision) {
          throw new Error(`Receipt conflict at ${receiptStep.object_key}`);
        }
        // A receipt may survive an interruption before snapshot_index was written.
        // Verify the original binding, then restore only its missing index verbatim.
        const payload = verifyBytes(r2Client, bucket, payloadStep.object_key, remoteReceipt.payload_sha256);
        const manifest = verifyBytes(r2Client, bucket,
          `${prefix}/manifests/sha256/${remoteReceipt.manifest_sha256}.json`, remoteReceipt.manifest_sha256);
        const binding = validateSnapshotBindings(
          parseStrictJsonBytes(payload), parseStrictJsonBytes(manifest), entry, remoteReceipt);
        if (binding.manifest.source.kind !== "governed_research_slice") {
          throw new Error("Remote receipt does not reference a governed research slice");
        }
        for (const step of [payloadStep, manifestStep, receiptStep]) {
          stepOutcomes[step.kind] = "skipped_existing_snapshot";
        }
        const dir = mkdtempSync(join(tmpdir(), "factor-r2-index-"));
        try {
          const file = join(dir, "receipt.json");
          writeFileSync(file, remoteReceiptBytes);
          stepOutcomes.snapshot_index = uploadImmutableStep({
            r2Client, bucket, checkExisting: true,
            step: { ...indexStep, local_file: file, sha256: sha256Hex(remoteReceiptBytes) },
          });
        } finally {
          rmSync(dir, { recursive: true, force: true });
        }
        targetReceipt = remoteReceipt;
      } else {
        stepOutcomes.payload = uploadImmutableStep({
          r2Client,
          bucket,
          step: payloadStep,
          checkExisting: true,
        });
        stepOutcomes.manifest = uploadImmutableStep({
          r2Client,
          bucket,
          step: manifestStep,
          checkExisting: true,
        });
        stepOutcomes.receipt = uploadImmutableStep({
          r2Client,
          bucket,
          step: receiptStep,
          checkExisting: false,
        });
        stepOutcomes.snapshot_index = uploadImmutableStep({
          r2Client,
          bucket,
          step: indexStep,
          checkExisting: true,
        });
      }

      // Mutable latest pointer is ALWAYS handled LAST.
      const pointerOutcome = publishPointerIfAdvancing({
        r2Client,
        bucket,
        pointerKey: pointerStep.object_key,
        targetReceipt,
        nowIso,
      });
      stepOutcomes.latest_pointer = pointerOutcome.action;

      results.push({
        factor_id: entry.factor_id,
        factor_version: entry.factor_version,
        pool: entry.pool_id,
        snapshot_id: targetReceipt.snapshot_id,
        as_of: targetReceipt.as_of,
        revision: targetReceipt.revision,
        coverage: plan.coverage,
        status:
          pointerOutcome.action === "advanced"
            ? "published"
            : pointerOutcome.action === "already_current"
              ? "already_published"
              : "published_historical_kept_newer",
        pointer: pointerOutcome,
        steps: stepOutcomes,
      });
    } catch (err) {
      hasError = true;
      results.push({
        factor_id: entry.factor_id,
        factor_version: entry.factor_version,
        pool: entry.pool_id,
        status: "error",
        error: err instanceof Error ? err.message : String(err),
      });
    }
  }

  return {
    status: hasError ? "partial_or_failed" : dryRun ? "dry_run_ok" : "ok",
    bucket,
    prefix,
    dry_run: dryRun,
    research_only: true,
    trade_ready: false,
    results,
  };
}

function parseCliArgs(argv) {
  const args = { factorIds: [] };
  for (let i = 0; i < argv.length; i += 1) {
    const flag = argv[i];
    if (flag === "--scoped-r2") {
      args.scopedR2 = true;
      continue;
    }
    if (flag === "--wrangler-login") {
      args.wranglerLogin = true;
      continue;
    }
    if (flag === "--dry-run") {
      args.dryRun = true;
      continue;
    }
    if (flag === "--skip-if-missing-secrets") {
      args.skipIfMissingSecrets = true;
      continue;
    }
    if (flag === "--summary-only") {
      args.summaryOnly = true;
      continue;
    }
    if (flag === "--require-all") {
      args.requireAll = true;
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
      case "--allowlist":
        args.allowlistPath = next;
        break;
      case "--prefix":
        args.prefix = next;
        break;
      case "--bucket":
        args.bucket = next;
        break;
      case "--factor-id":
        args.factorIds.push(next);
        break;
      case "--now":
        args.nowIso = next;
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
    if (!args.storeRoot) {
      throw new Error("Missing required argument: --store-root");
    }
    const summary = publishSnapshotsToR2(args);
    const output = args.summaryOnly ? publicationSummary(summary) : summary;
    process.stdout.write(`${JSON.stringify(output, null, 2)}\n`);
    if (summary.status === "partial_or_failed") process.exitCode = 1;
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    process.stderr.write(`ERROR: ${process.argv.includes("--summary-only") ? publicFailureCode(message) : message}\n`);
    process.exitCode = 1;
  }
}
