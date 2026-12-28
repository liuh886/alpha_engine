import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";

import {
  DEFAULT_BUCKET,
  DEFAULT_PREFIX,
  DEFAULT_STORAGE_CLASS,
  WRANGLER_PIN,
  createScopedR2Client,
  isMissingR2ObjectError,
  classifyR2Failure,
  publicationSummary,
  publishSnapshotsToR2,
} from "../scripts/publish-snapshots-to-r2.mjs";

const WORKER_ROOT = resolve(fileURLToPath(new URL("..", import.meta.url)));
const ALLOWLIST_PATH = resolve(WORKER_ROOT, "../../configs/factor_api/publication_allowlist.json");
const ALLOWLIST = JSON.parse(readFileSync(ALLOWLIST_PATH, "utf-8"));
const REPO_ROOT = resolve(WORKER_ROOT, "..", "..");
const POOL_SPEC = readFileSync(join(REPO_ROOT, "configs/research_universes/us_selected_equities_v2.yaml"), "utf8");

function parsePoolSymbols() {
  const symbols = [];
  let inSymbols = false;
  for (const line of POOL_SPEC.split(/\r?\n/)) {
    if (line.trim() === "symbols:") {
      inSymbols = true;
      continue;
    }
    if (inSymbols) {
      const m = line.match(/^\s*-\s*([A-Za-z0-9._-]+)\s*$/);
      if (m) {
        symbols.push(m[1]);
      } else if (line.trim() && !line.trim().startsWith("#")) {
        break;
      }
    }
  }
  assert.equal(symbols.length, 87);
  return symbols;
}

const US87_SYMBOLS = parsePoolSymbols();

function sha256(buf) {
  return createHash("sha256").update(buf).digest("hex");
}

function writeJson(filePath, obj) {
  mkdirSync(join(filePath, ".."), { recursive: true });
  const bytes = Buffer.from(JSON.stringify(obj), "utf-8");
  writeFileSync(filePath, bytes);
  return { bytes, sha: sha256(bytes) };
}

function seedSnapshot(storeRoot, entry, { asOf, revision = 1, computedAt = "2026-12-26T08:30:00Z", valueOffset = 0 }) {
  const base = join(storeRoot, ...DEFAULT_PREFIX.split("/"));
  const rows = US87_SYMBOLS.map((symbol, idx) => ({
    rank_desc: idx + 1,
    reason: null,
    symbol,
    value: Number(((US87_SYMBOLS.length - idx) * 0.001 + valueOffset).toFixed(6)),
  }));
  const payload = {
    as_of: asOf,
    coverage: { eligible: 87, excluded: {}, total: 87, valid: 87 },
    evidence_id: entry.evidence_id,
    evidence_status: entry.evidence_status,
    expected_session: asOf,
    factor_id: entry.factor_id,
    factor_version: entry.factor_version,
    market: entry.market,
    pool: entry.pool_id,
    research_only: true,
    rows,
    trade_ready: false,
    unit: entry.unit,
  };
  const payloadBytes = Buffer.from(JSON.stringify(payload), "utf-8");
  const payloadSha = sha256(payloadBytes);
  const snapshotId = `${entry.factor_id}__${entry.factor_version}__${entry.pool_id}__${asOf}__${payloadSha.slice(0, 12)}`;

  const manifest = {
    approval_record_sha256: entry.approval_record_sha256,
    as_of: asOf,
    compute_time: { computed_at: computedAt },
    definition: {
      factor_id: entry.factor_id,
      factor_version: entry.factor_version,
      implementation_hash: entry.definition_hash,
      library_sha256: entry.library_sha256,
      library_source: entry.library_source,
      status: entry.evidence_status,
    },
    factor_id: entry.factor_id,
    factor_version: entry.factor_version,
    market: entry.market,
    payload_sha256: payloadSha,
    pool: entry.pool_id,
    pool_definition: {
      pool_id: entry.pool_id,
      pool_spec: entry.pool_spec,
      pool_version: entry.pool_version,
      symbol_count: 87,
    },
    research_only: true,
    research_receipt_sha256: entry.research_receipt_sha256,
    revision,
    schema_version: "factor_result_manifest_v1",
    snapshot_id: snapshotId,
    source: { kind: "governed_research_slice", slice_id: "slice_fixture_in_memory" },
    params: { field: "close" },
    known_time: { as_of: asOf },
    code: { generator_version: "fixture" },
    environment: { runtime: "test" },
    trade_ready: false,
  };
  const manifestBytes = Buffer.from(JSON.stringify(manifest), "utf-8");
  const manifestSha = sha256(manifestBytes);

  const receipt = {
    as_of: asOf,
    assembly_identity_sha256: "a".repeat(64),
    available_at: `${asOf}T22:30:00Z`,
    computed_at: computedAt,
    correction_reason: null,
    factor_id: entry.factor_id,
    factor_version: entry.factor_version,
    input_identity_sha256: "b".repeat(64),
    known_at: computedAt,
    manifest_sha256: manifestSha,
    market: entry.market,
    payload_sha256: payloadSha,
    pool: entry.pool_id,
    published_at: computedAt,
    research_only: true,
    revision,
    schema_version: "factor_result_receipt_v1",
    snapshot_id: snapshotId,
    trade_ready: false,
  };
  const receiptBytes = Buffer.from(JSON.stringify(receipt), "utf-8");

  const pointer = {
    as_of: asOf,
    factor_id: entry.factor_id,
    factor_version: entry.factor_version,
    generation: 1,
    manifest_sha256: manifestSha,
    payload_sha256: payloadSha,
    pool: entry.pool_id,
    revision,
    schema_version: "factor_latest_pointer_v1",
    snapshot_id: snapshotId,
    updated_at: computedAt,
  };

  mkdirSync(join(base, "objects", "sha256"), { recursive: true });
  mkdirSync(join(base, "manifests", "sha256"), { recursive: true });
  mkdirSync(join(base, "snapshots", entry.factor_id, entry.factor_version, entry.pool_id), { recursive: true });
  mkdirSync(join(base, "snapshot_index"), { recursive: true });
  mkdirSync(join(base, "latest", entry.factor_id, entry.factor_version), { recursive: true });

  writeFileSync(join(base, "objects", "sha256", `${payloadSha}.json`), payloadBytes);
  writeFileSync(join(base, "manifests", "sha256", `${manifestSha}.json`), manifestBytes);
  writeFileSync(
    join(base, "snapshots", entry.factor_id, entry.factor_version, entry.pool_id, `${snapshotId}.json`),
    receiptBytes,
  );
  writeFileSync(join(base, "snapshot_index", `${snapshotId}.json`), receiptBytes);
  writeJson(join(base, "latest", entry.factor_id, entry.factor_version, entry.pool_id), pointer);

  return { snapshotId, payloadSha, manifestSha, receipt };
}

function createMemoryR2() {
  const objects = new Map();
  const calls = [];
  return {
    objects,
    calls,
    getObject(bucket, key) {
      calls.push({ op: "get", bucket, key });
      return objects.has(`${bucket}/${key}`) ? objects.get(`${bucket}/${key}`) : null;
    },
    putObject(bucket, key, localFile, contentType, storageClass) {
      const data = readFileSync(localFile);
      calls.push({ op: "put", bucket, key, contentType, storageClass, bytes: data });
      objects.set(`${bucket}/${key}`, data);
    },
  };
}

describe("publish-snapshots-to-r2", () => {
  const fakeEnv = {
    CLOUDFLARE_API_TOKEN: "test-placeholder-token-not-real",
    CLOUDFLARE_ACCOUNT_ID: "00000000000000000000000000000000",
  };

  it("skips gracefully when Cloudflare secrets are missing", () => {
    const storeRoot = mkdtempSync(join(tmpdir(), "pub-r2-skip-"));
    try {
      const r2 = createMemoryR2();
      const res = publishSnapshotsToR2({
        storeRoot,
        allowlistPath: ALLOWLIST_PATH,
        env: {},
        skipIfMissingSecrets: true,
        r2Client: r2,
      });
      assert.equal(res.status, "skipped_missing_secrets");
      assert.equal(r2.calls.length, 0);
    } finally {
      rmSync(storeRoot, { recursive: true, force: true });
    }
  });

  it("validates and emits dry-run plan with wrangler pin, Standard storage, and pointer last", () => {
    const storeRoot = mkdtempSync(join(tmpdir(), "pub-r2-dry-"));
    try {
      for (const entry of ALLOWLIST.entries) {
        seedSnapshot(storeRoot, entry, { asOf: "2026-12-24" });
      }
      const res = publishSnapshotsToR2({
        storeRoot,
        allowlistPath: ALLOWLIST_PATH,
        dryRun: true,
        env: {},
      });
      assert.equal(res.status, "dry_run_ok");
      assert.equal(res.results.length, 4);
      for (const item of res.results) {
        assert.equal(item.status, "dry_run_validated");
        assert.deepEqual(
          item.upload_order.map((u) => u.kind),
          ["payload", "manifest", "receipt", "snapshot_index", "latest_pointer"],
        );
        assert.equal(item.upload_order.at(-1).object_key.endsWith(".json"), false);
        assert.ok(item.commands.every((cmd) => cmd.includes(WRANGLER_PIN)));
        assert.ok(item.commands.every((cmd) => cmd.includes(`--storage-class ${DEFAULT_STORAGE_CLASS}`)));
        assert.ok(item.commands.every((cmd) => cmd.includes("--remote")));
      }
    } finally {
      rmSync(storeRoot, { recursive: true, force: true });
    }
  });

  it("uploads strictly in atomic order (payload -> manifest -> receipt -> snapshot_index -> latest last)", () => {
    const storeRoot = mkdtempSync(join(tmpdir(), "pub-r2-order-"));
    try {
      const entry = ALLOWLIST.entries[0];
      seedSnapshot(storeRoot, entry, { asOf: "2026-12-24" });
      const r2 = createMemoryR2();
      const res = publishSnapshotsToR2({
        storeRoot,
        allowlistPath: ALLOWLIST_PATH,
        factorIds: [entry.factor_id],
        env: fakeEnv,
        r2Client: r2,
      });
      assert.equal(res.status, "ok");
      assert.equal(res.results[0].status, "published");
      const puts = r2.calls.filter((c) => c.op === "put");
      assert.equal(puts.length, 5);
      assert.ok(puts[0].key.startsWith(`${DEFAULT_PREFIX}/objects/sha256/`));
      assert.ok(puts[1].key.startsWith(`${DEFAULT_PREFIX}/manifests/sha256/`));
      assert.ok(puts[2].key.startsWith(`${DEFAULT_PREFIX}/snapshots/${entry.factor_id}/`));
      assert.ok(puts[3].key.startsWith(`${DEFAULT_PREFIX}/snapshot_index/`));
      assert.equal(puts[4].key, `${DEFAULT_PREFIX}/latest/${entry.factor_id}/${entry.factor_version}/${entry.pool_id}`);
      assert.ok(puts.every((p) => p.bucket === DEFAULT_BUCKET));
      assert.ok(puts.every((p) => p.storageClass === DEFAULT_STORAGE_CLASS));
      assert.ok(puts.every((p) => p.contentType === "application/json; charset=utf-8"));
      const ptr = JSON.parse(puts[4].bytes.toString("utf-8"));
      assert.equal(ptr.generation, 1);
    } finally {
      rmSync(storeRoot, { recursive: true, force: true });
    }
  });

  it("is idempotent on repeated CI runs with identical payload and newer computed_at", () => {
    const storeDay1 = mkdtempSync(join(tmpdir(), "pub-r2-idem1-"));
    const storeRerun = mkdtempSync(join(tmpdir(), "pub-r2-idem2-"));
    try {
      const entry = ALLOWLIST.entries[0];
      seedSnapshot(storeDay1, entry, { asOf: "2026-12-24", computedAt: "2026-12-24T23:30:00Z" });
      seedSnapshot(storeRerun, entry, { asOf: "2026-12-24", computedAt: "2026-12-25T08:30:00Z" });
      const r2 = createMemoryR2();
      const first = publishSnapshotsToR2({
        storeRoot: storeDay1,
        allowlistPath: ALLOWLIST_PATH,
        factorIds: [entry.factor_id],
        env: fakeEnv,
        r2Client: r2,
      });
      assert.equal(first.results[0].status, "published");
      const putCountAfterFirst = r2.calls.filter((c) => c.op === "put").length;
      const second = publishSnapshotsToR2({
        storeRoot: storeRerun,
        allowlistPath: ALLOWLIST_PATH,
        factorIds: [entry.factor_id],
        env: fakeEnv,
        r2Client: r2,
      });
      assert.equal(second.status, "ok");
      assert.equal(second.results[0].status, "already_published");
      assert.equal(r2.calls.filter((c) => c.op === "put").length, putCountAfterFirst);
    } finally {
      rmSync(storeDay1, { recursive: true, force: true });
      rmSync(storeRerun, { recursive: true, force: true });
    }
  });

  it("increments generation when advancing and never downgrades latest on older backfill", () => {
    const storeDay1 = mkdtempSync(join(tmpdir(), "pub-r2-d1-"));
    const storeDay2 = mkdtempSync(join(tmpdir(), "pub-r2-d2-"));
    const storeBackfill = mkdtempSync(join(tmpdir(), "pub-r2-bf-"));
    try {
      const entry = ALLOWLIST.entries[0];
      seedSnapshot(storeDay1, entry, { asOf: "2026-12-23", valueOffset: 0.001 });
      seedSnapshot(storeDay2, entry, { asOf: "2026-12-24", valueOffset: 0.002 });
      seedSnapshot(storeBackfill, entry, { asOf: "2026-12-22", valueOffset: 0.003 });
      const r2 = createMemoryR2();

      publishSnapshotsToR2({
        storeRoot: storeDay1,
        allowlistPath: ALLOWLIST_PATH,
        factorIds: [entry.factor_id],
        env: fakeEnv,
        r2Client: r2,
      });
      const day2 = publishSnapshotsToR2({
        storeRoot: storeDay2,
        allowlistPath: ALLOWLIST_PATH,
        factorIds: [entry.factor_id],
        env: fakeEnv,
        r2Client: r2,
      });
      assert.equal(day2.results[0].status, "published");
      assert.equal(day2.results[0].pointer.generation, 2);

      const bf = publishSnapshotsToR2({
        storeRoot: storeBackfill,
        allowlistPath: ALLOWLIST_PATH,
        factorIds: [entry.factor_id],
        env: fakeEnv,
        r2Client: r2,
      });
      assert.equal(bf.results[0].status, "published_historical_kept_newer");
      const ptrKey = `${DEFAULT_BUCKET}/${DEFAULT_PREFIX}/latest/${entry.factor_id}/${entry.factor_version}/${entry.pool_id}`;
      const ptr = JSON.parse(r2.objects.get(ptrKey).toString("utf-8"));
      assert.equal(ptr.as_of, "2026-12-24");
      assert.equal(ptr.generation, 2);
    } finally {
      rmSync(storeDay1, { recursive: true, force: true });
      rmSync(storeDay2, { recursive: true, force: true });
      rmSync(storeBackfill, { recursive: true, force: true });
    }
  });

  it("fails closed before moving latest pointer when remote immutable object bytes conflict", () => {
    const storeRoot = mkdtempSync(join(tmpdir(), "pub-r2-conflict-"));
    try {
      const entry = ALLOWLIST.entries[0];
      const seeded = seedSnapshot(storeRoot, entry, { asOf: "2026-12-24" });
      const r2 = createMemoryR2();
      r2.objects.set(
        `${DEFAULT_BUCKET}/${DEFAULT_PREFIX}/objects/sha256/${seeded.payloadSha}.json`,
        Buffer.from('{"corrupt":true}', "utf-8"),
      );
      const res = publishSnapshotsToR2({
        storeRoot,
        allowlistPath: ALLOWLIST_PATH,
        factorIds: [entry.factor_id],
        env: fakeEnv,
        r2Client: r2,
      });
      assert.equal(res.status, "partial_or_failed");
      assert.equal(res.results[0].status, "error");
      assert.match(res.results[0].error, /Immutable object conflict/);
      assert.equal(r2.calls.filter((c) => c.op === "put").length, 0);
    } finally {
      rmSync(storeRoot, { recursive: true, force: true });
    }
  });

  it("repairs a missing index from the original receipt, even after a rebuild", () => {
    const storeRoot = mkdtempSync(join(tmpdir(), "pub-r2-interrupted-"));
    try {
      const entry = ALLOWLIST.entries[0];
      const { snapshotId } = seedSnapshot(storeRoot, entry, { asOf: "2026-12-24" });
      const r2 = createMemoryR2();
      const options = { storeRoot, factorIds: [entry.factor_id], env: {}, wranglerLogin: true, r2Client: r2 };
      assert.equal(publishSnapshotsToR2(options).status, "ok");
      const index = `${DEFAULT_BUCKET}/${DEFAULT_PREFIX}/snapshot_index/${snapshotId}.json`;
      const original = r2.objects.get(index);
      r2.objects.delete(index);
      seedSnapshot(storeRoot, entry, { asOf: "2026-12-24", computedAt: "2026-12-26T10:30:00Z" });
      assert.equal(publishSnapshotsToR2(options).status, "ok");
      assert.deepEqual(r2.objects.get(index), original);
      r2.objects.set(index, Buffer.from("{}"));
      assert.equal(publishSnapshotsToR2(options).status, "partial_or_failed");
    } finally {
      rmSync(storeRoot, { recursive: true, force: true });
    }
  });

  it("refuses to advance if a successful put cannot be verified", () => {
    const storeRoot = mkdtempSync(join(tmpdir(), "pub-r2-readback-"));
    try {
      const entry = ALLOWLIST.entries[0];
      seedSnapshot(storeRoot, entry, { asOf: "2026-12-24" });
      const r2 = createMemoryR2();
      const write = r2.putObject;
      r2.putObject = (...args) => {
        if (!args[1].includes("/manifests/")) write(...args);
      };
      const res = publishSnapshotsToR2({ storeRoot, factorIds: [entry.factor_id], env: fakeEnv, r2Client: r2 });
      assert.equal(res.status, "partial_or_failed");
      assert.match(res.results[0].error, /Missing or corrupt R2 object/);
      assert.equal([...r2.objects.keys()].some(k => k.includes("/latest/")), false);
    } finally {
      rmSync(storeRoot, { recursive: true, force: true });
    }
  });

  it("does not advance when a previous receipt has lost its manifest", () => {
    const storeRoot = mkdtempSync(join(tmpdir(), "pub-r2-lost-"));
    try {
      const entry = ALLOWLIST.entries[0];
      const { manifestSha } = seedSnapshot(storeRoot, entry, { asOf: "2026-12-24" });
      const r2 = createMemoryR2();
      const publish = () => publishSnapshotsToR2({
        storeRoot, env: fakeEnv, r2Client: r2, factorIds: [entry.factor_id],
      });
      assert.equal(publish().status, "ok");
      assert.ok(r2.objects.delete(`${DEFAULT_BUCKET}/${DEFAULT_PREFIX}/manifests/sha256/${manifestSha}.json`));
      r2.calls.length = 0;
      assert.equal(publish().status, "partial_or_failed");
      assert.ok(!r2.calls.some(call => call.op === "put" && call.key.includes("/latest/")));
    } finally {
      rmSync(storeRoot, { recursive: true, force: true });
    }
  });

  it("treats ambiguous 404s as failures and discards potentially sensitive diagnostics", () => {
    const marker = "TEST_PRIVATE_CONTENT";
    for (const [output, expected] of [
      ["HTTP 404 Not Found", "failed"],
      ["npm error code E404", "tool"],
      ["NoSuchBucket", "bucket"],
      ["ECONNRESET", "transport"],
      ["429 Too Many Requests", "rate"],
      ["Authentication error [code: 10000]", "auth"],
      ["403 Forbidden, NoSuchKey", "denied"],
    ]) {
      const err = { stderr: output, stdout: marker, message: marker };
      assert.equal(classifyR2Failure("get", err).message, "r2_read_" + expected);
      assert.equal(classifyR2Failure("put", err).message, "r2_write_" + expected);
    }
    assert.equal(classifyR2Failure("get", { stderr: "The specified key does not exist." }), null);
    assert.equal(classifyR2Failure("put", { stderr: "NoSuchKey" }).message, "r2_write_failed");
  });

  it("only emits fixed categories and counts in a public job summary", () => {
    const marker = "TEST_PRIVATE_CONTENT";
    const report = { status: "partial_or_failed", results: [
      { status: "already_published", snapshot_id: marker },
      { status: "published", factor_id: marker },
      { status: "published", factor_id: marker },
      { status: "error", error: "r2_read_denied" },
      { status: "error", error: "r2_read_denied\n" + marker },
      { status: "error", error: "Missing or corrupt R2 object at " + marker },
      { status: "error", error: "Immutable object conflict at " + marker },
      { status: "error", error: "Pointer conflict at " + marker },
      { status: "missing_local_snapshot", reason: marker },
      { status: marker, error: marker },
    ] };
    assert.deepEqual(publicationSummary(report), {
      status: "partial_or_failed", total: 10,
      counts: { already_published: 1, published: 2, r2_read_denied: 1, contract_or_input: 2,
        readback_failed: 1, immutable_conflict: 1, pointer_conflict: 1, missing_local_snapshot: 1 },
    });
  });

  it("does not attempt a write on read denial and fails a required missing input", () => {
    const storeRoot = mkdtempSync(join(tmpdir(), "pub-r2-denied-"));
    try {
      const [entry, other] = ALLOWLIST.entries;
      seedSnapshot(storeRoot, entry, { asOf: "2026-12-24" });
      const r2 = createMemoryR2();
      r2.getObject = () => { throw classifyR2Failure("get", { stderr: "Forbidden (403)" }); };
      const result = publishSnapshotsToR2({
        storeRoot, factorIds: [entry.factor_id, other.factor_id],
        requireAll: true, env: fakeEnv, r2Client: r2,
      });
      assert.equal(r2.objects.size, 0);
      assert.deepEqual(publicationSummary(result), {
        status: "partial_or_failed", total: 2, counts: { r2_read_denied: 1, missing_local_snapshot: 1 },
      });
    } finally {
      rmSync(storeRoot, { recursive: true, force: true });
    }
  });

  it("distinguishes missing R2 key errors from auth/network failures", () => {
    assert.equal(isMissingR2ObjectError("The specified key does not exist."), true);
    assert.equal(isMissingR2ObjectError("NoSuchKey: missing"), true);
    assert.equal(isMissingR2ObjectError("API error code: 10007"), true);
    assert.equal(isMissingR2ObjectError("HTTP 404 Not Found"), false);
    assert.equal(isMissingR2ObjectError("Authentication error (401)"), false);
    assert.equal(isMissingR2ObjectError("Forbidden (403)"), false);
    assert.equal(isMissingR2ObjectError("ECONNRESET timeout"), false);
  });

  it("rejects unsafe bucket names and unallowlisted factors", () => {
    const storeRoot = mkdtempSync(join(tmpdir(), "pub-r2-reject-"));
    try {
      assert.throws(
        () =>
          publishSnapshotsToR2({
            storeRoot,
            allowlistPath: ALLOWLIST_PATH,
            bucket: "BAD_BUCKET!",
            dryRun: true,
          }),
        /Invalid R2 bucket name/,
      );
      assert.throws(
        () =>
          publishSnapshotsToR2({
            storeRoot,
            allowlistPath: ALLOWLIST_PATH,
            factorIds: ["secret.unallowlisted.factor"],
            dryRun: true,
          }),
        /not in allowlist/,
      );
    } finally {
      rmSync(storeRoot, { recursive: true, force: true });
    }
  });
});

describe("bucket-scoped R2 transport", () => {
  const env = {
    FACTOR_R2_ACCOUNT_ID: "a".repeat(32),
    FACTOR_R2_ACCESS_KEY_ID: "b".repeat(32),
    FACTOR_R2_SECRET_ACCESS_KEY: "c".repeat(64),
  };
  const immutable = DEFAULT_PREFIX + "/objects/sha256/" + "c".repeat(64) + ".json";
  const pointer = DEFAULT_PREFIX + "/latest/factor/1.0/pool";
  const missing = ["404", "<Error><Code>NoSuchKey</Code></Error>"];
  const found = ['200\n"0abc-1"', "original"];
  const file = ALLOWLIST_PATH;
  function transport(...replies) {
    const calls = [];
    const client = createScopedR2Client({ env, invoke(cmd, args, options) {
      calls.push({ cmd, args, options });
      const [response, body] = replies.shift();
      if (response instanceof Error) throw response;
      if (body) writeFileSync(args[args.indexOf("--output") + 1], body);
      return response;
    } });
    return { calls, client };
  }

  it("uses the scoped endpoint, stdin for credentials and create-only immutable puts", () => {
    const { calls, client } = transport(missing, ["200"]);
    assert.equal(client.getObject(DEFAULT_BUCKET, immutable), null);
    client.putObject(DEFAULT_BUCKET, immutable, file);
    assert.equal(calls.length, 2);
    for (const { args, options } of calls) {
      assert.equal(args[0], "-q");
      assert.equal(args.at(-1), `https://${env.FACTOR_R2_ACCOUNT_ID}.r2.cloudflarestorage.com/${DEFAULT_BUCKET}/${immutable}`);
      assert.equal(args[args.indexOf("--config") + 1], "-");
      assert.ok(options.input.includes(env.FACTOR_R2_ACCESS_KEY_ID + ":" + env.FACTOR_R2_SECRET_ACCESS_KEY));
      for (const credential of [env.FACTOR_R2_ACCESS_KEY_ID, env.FACTOR_R2_SECRET_ACCESS_KEY]) {
        assert.ok(!JSON.stringify([args.slice(0, -1), options.env]).includes(credential));
      }
    }
    assert.ok(calls[1].args.includes("If-None-Match: *"));
    assert.ok(calls[1].args.includes("x-amz-content-sha256: " + sha256(readFileSync(file))));
    assert.throws(() => client.putObject(DEFAULT_BUCKET, immutable, file), /r2_write_precondition/);
  });

  it("requires the exact last ETag and never retries a failed conditional pointer update", () => {
    const { client, calls } = transport(found, ["412", "<Code>PreconditionFailed</Code>"]);
    assert.throws(() => client.putObject(DEFAULT_BUCKET, pointer, file), /r2_write_precondition/);
    assert.equal(client.getObject(DEFAULT_BUCKET, pointer).toString(), "original");
    assert.throws(() => client.putObject(DEFAULT_BUCKET, pointer, file), /r2_write_precondition/);
    assert.ok(calls[1].args.includes('If-Match: "0abc-1"'));
    assert.ok(!calls[1].args.includes("--retry"));
    assert.throws(() => client.putObject(DEFAULT_BUCKET, pointer, file), /r2_write_precondition/);
    assert.equal(calls.length, 2);
  });

  it("does not replace an immutable object even when its ETag is known", () => {
    const { client, calls } = transport(found);
    client.getObject(DEFAULT_BUCKET, immutable);
    assert.throws(() => client.putObject(DEFAULT_BUCKET, immutable, file), /r2_write_precondition/);
    assert.equal(calls.length, 1);
  });

  it("forgets previous read state on errors and returns only a classified error", () => {
    for (const [reply, reason] of [
      [["404", "missing"], "failed"],
      [["404", "<Code>NoSuchBucket</Code>"], "bucket"],
      [["403", "<Code>NoSuchKey</Code>"], "denied"],
      [["403", "<Code>SignatureDoesNotMatch</Code>"], "auth"],
      [["200\ninvalid", "x"], "failed"],
      [["429"], "rate"],
      [["502"], "transport"],
      [[new Error(env.FACTOR_R2_SECRET_ACCESS_KEY)], "transport"],
    ]) {
      const { client, calls } = transport(missing, reply);
      client.getObject(DEFAULT_BUCKET, pointer);
      assert.throws(() => client.getObject(DEFAULT_BUCKET, pointer), { message: "r2_read_" + reason });
      assert.throws(() => client.putObject(DEFAULT_BUCKET, pointer, file), /r2_write_precondition/);
      assert.equal(calls.length, 2);
    }
  });

  it("refuses ambiguous credentials, traversal and bucket overrides", () => {
    assert.throws(() => createScopedR2Client({ env: { ...env, FACTOR_R2_SECRET_ACCESS_KEY: "invalid\n" } }), /Invalid scoped/);
    assert.throws(() => publishSnapshotsToR2({
      storeRoot: REPO_ROOT, scopedR2: true, wranglerLogin: true, env,
    }), /single R2 transport/);
    const { client, calls } = transport();
    assert.throws(() => client.getObject("other", pointer), /canonical bucket/);
    for (const key of ["secret", pointer + "/../elsewhere", pointer + "?q=0", pointer + "/./x", pointer + "//x"]) {
      assert.throws(() => client.getObject(DEFAULT_BUCKET, key), /key/);
    }
    assert.equal(calls.length, 0);
  });
});
