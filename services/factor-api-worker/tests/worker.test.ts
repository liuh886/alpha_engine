/**
 * Comprehensive unit tests for the Alpha Engine Factor API v1 Worker.
 * Runs natively on Node 22+/24+ via `node --test tests/worker.test.ts`.
 * Zero external dependencies, zero live Cloudflare calls, zero secrets.
 */

import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";

import {
  handleRequest,
  type FactorApiEnv,
  type R2ListResultLike,
  type R2ObjectLike,
  type R2ReadOnlyBucket,
} from "../src/handler.ts";
import allowlistJson from "../../../configs/factor_api/publication_allowlist.json" with { type: "json" };
import { validateAndBuildUploadPlan } from "../scripts/validate-and-pack-snapshot.mjs";

const TEST_DIR = dirname(fileURLToPath(import.meta.url));
const WORKER_ROOT = resolve(TEST_DIR, "..");
const REPO_ROOT = resolve(WORKER_ROOT, "..", "..");

const TEST_TOKEN = "unit-test-bearer-token-value-only-not-real";
const PREFIX = "factor_results/v1";
const FACTOR_5D = "ohlcv.momentum.ret_5d";
const FACTOR_3D = "ohlcv.momentum.ret_3d";
const POOL = "us_selected_equities_v2";
const VERSION = "1.0";

const ENTRY_5D = allowlistJson.entries.find((e) => e.factor_id === FACTOR_5D)!;
const ENTRY_3D = allowlistJson.entries.find((e) => e.factor_id === FACTOR_3D)!;
const SYNTHETIC_FIXTURE = JSON.parse(
  readFileSync(join(REPO_ROOT, "tests/fixtures/factor_api/synthetic_ret5d_us_pool.json"), "utf-8"),
) as { pool_symbols: string[] };

const US87_SYMBOLS = [...SYNTHETIC_FIXTURE.pool_symbols].sort();

function sha256(data: Uint8Array | string): string {
  return createHash("sha256").update(data).digest("hex");
}

function toBytes(obj: unknown): Uint8Array {
  return new TextEncoder().encode(JSON.stringify(obj));
}

class MemoryR2Bucket implements R2ReadOnlyBucket {
  readonly objects = new Map<string, Uint8Array>();
  readonly uploaded = new Map<string, Date>();
  readonly getCalls: string[] = [];
  readonly listCalls: string[] = [];
  readonly pageSize: number;

  constructor(pageSize = 1000) {
    this.pageSize = pageSize;
  }

  seed(key: string, value: Uint8Array | string | Record<string, unknown>): void {
    if (value instanceof Uint8Array) {
      this.objects.set(key, value);
    } else if (typeof value === "string") {
      this.objects.set(key, new TextEncoder().encode(value));
    } else {
      this.objects.set(key, toBytes(value));
    }
  }

  async get(key: string): Promise<R2ObjectLike | null> {
    this.getCalls.push(key);
    const data = this.objects.get(key);
    if (!data) {
      return null;
    }
    return {
      size: data.byteLength,
      uploaded: this.uploaded.get(key) ?? new Date(0),
      async arrayBuffer() {
        return data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength) as ArrayBuffer;
      },
    };
  }

  async list(options?: { prefix?: string; cursor?: string; limit?: number }): Promise<R2ListResultLike> {
    const prefix = options?.prefix ?? "";
    this.listCalls.push(prefix);
    const matching = [...this.objects.keys()].filter((k) => k.startsWith(prefix)).sort();
    const start = options?.cursor ? Number(options.cursor) : 0;
    const effectiveLimit = Math.min(options?.limit ?? 1000, this.pageSize);
    const slice = matching.slice(start, start + effectiveLimit);
    const nextIdx = start + slice.length;
    const truncated = nextIdx < matching.length;
    return {
      objects: slice.map((key) => ({ key })),
      truncated,
      cursor: truncated ? String(nextIdx) : undefined,
    };
  }

  // Runtime guard proving the Worker never attempts mutations.
  async put(): Promise<never> {
    throw new Error("MUTATION_FORBIDDEN: put must never be called");
  }
  async delete(): Promise<never> {
    throw new Error("MUTATION_FORBIDDEN: delete must never be called");
  }
}

interface SeededSnapshot {
  snapshotId: string;
  payloadBytes: Uint8Array;
  manifestBytes: Uint8Array;
  receiptBytes: Uint8Array;
  pointerBytes: Uint8Array;
  payloadKey: string;
  manifestKey: string;
  receiptKey: string;
  indexKey: string;
  pointerKey: string;
  payloadSha: string;
  manifestSha: string;
  asOf: string;
  revision: number;
}

function buildRows(aaplValue: number): Array<{ symbol: string; value: number; rank_desc: number; reason: null }> {
  // Construct exact US87 cross-section: MSFT=0.03 (rank 1), AAPL=aaplValue (rank 2), rest=0.0 (tied avg rank 45).
  const restCount = US87_SYMBOLS.length - 2; // 85 symbols tied at rank 3..87 -> average 45
  const tiedAvgRank = (3 + US87_SYMBOLS.length) / 2;
  return US87_SYMBOLS.map((symbol) => {
    if (symbol === "MSFT") {
      return { symbol, value: 0.03, rank_desc: 1, reason: null };
    }
    if (symbol === "AAPL") {
      return { symbol, value: aaplValue, rank_desc: 2, reason: null };
    }
    return { symbol, value: 0, rank_desc: tiedAvgRank, reason: null };
  });
  void restCount;
}

function seedSnapshot(
  bucket: MemoryR2Bucket,
  opts: {
    entry?: typeof ENTRY_5D;
    asOf: string;
    revision?: number;
    generation?: number;
    aaplValue?: number;
    publishedAt?: string;
    correctionReason?: string | null;
    updatePointer?: boolean;
    sliceId?: string;
  },
): SeededSnapshot {
  const entry = opts.entry ?? ENTRY_5D;
  const revision = opts.revision ?? 1;
  const generation = opts.generation ?? 1;
  const aaplValue = opts.aaplValue ?? 0.025;
  const publishedAt = opts.publishedAt ?? `${opts.asOf}T23:05:00Z`;
  const rows = buildRows(aaplValue);

  const payload = {
    factor_id: entry.factor_id,
    factor_version: entry.factor_version,
    pool: entry.pool_id,
    market: entry.market,
    as_of: opts.asOf,
    expected_session: opts.asOf,
    evidence_status: entry.evidence_status,
    evidence_id: entry.evidence_id,
    coverage: { total: US87_SYMBOLS.length, eligible: US87_SYMBOLS.length, valid: US87_SYMBOLS.length, excluded: {} },
    unit: entry.unit,
    rows,
    research_only: true,
    trade_ready: false,
  };
  const payloadBytes = toBytes(payload);
  const payloadSha = sha256(payloadBytes);
  const snapshotId = `${entry.factor_id}__${entry.factor_version}__${entry.pool_id}__${opts.asOf}__${payloadSha.slice(0, 12)}`;

  const manifest = {
    schema_version: "factor_result_manifest_v1",
    snapshot_id: snapshotId,
    factor_id: entry.factor_id,
    factor_version: entry.factor_version,
    pool: entry.pool_id,
    market: entry.market,
    as_of: opts.asOf,
    revision,
    definition: {
      factor_id: entry.factor_id,
      factor_version: entry.factor_version,
      implementation_hash: entry.definition_hash,
      library_source: entry.library_source,
      library_sha256: entry.library_sha256,
      status: entry.evidence_status,
    },
    pool_definition: {
      pool_id: entry.pool_id,
      pool_version: entry.pool_version,
      pool_spec: entry.pool_spec,
      symbol_count: US87_SYMBOLS.length,
    },
    references: ["QQQ"],
    source: {
      kind: "synthetic_fixture",
      slice_id: opts.sliceId ?? "synthetic:test-us87",
      data_hash: "a".repeat(64),
    },
    params: { kind: "ret", field: "adj_close", required_positions: 6 },
    known_time: { as_of: opts.asOf, available_at: `${opts.asOf}T22:30:00Z` },
    compute_time: { computed_at: `${opts.asOf}T23:00:00Z` },
    code: { generator_version: "test" },
    environment: { runtime: "node-test" },
    research_receipt_sha256: entry.research_receipt_sha256,
    approval_record_sha256: entry.approval_record_sha256,
    payload_sha256: payloadSha,
    research_only: true,
    trade_ready: false,
  };
  const manifestBytes = toBytes(manifest);
  const manifestSha = sha256(manifestBytes);

  const receipt = {
    schema_version: "factor_result_receipt_v1",
    snapshot_id: snapshotId,
    factor_id: entry.factor_id,
    factor_version: entry.factor_version,
    pool: entry.pool_id,
    market: entry.market,
    as_of: opts.asOf,
    revision,
    payload_sha256: payloadSha,
    manifest_sha256: manifestSha,
    available_at: `${opts.asOf}T22:30:00Z`,
    computed_at: `${opts.asOf}T23:00:00Z`,
    published_at: publishedAt,
    known_at: publishedAt,
    correction_reason: opts.correctionReason ?? null,
    input_identity_sha256: "b".repeat(64),
    assembly_identity_sha256: sha256(`${snapshotId}:${payloadSha}:${manifestSha}:${revision}`),
    research_only: true,
    trade_ready: false,
  };
  const receiptBytes = toBytes(receipt);

  const pointer = {
    schema_version: "factor_latest_pointer_v1",
    factor_id: entry.factor_id,
    factor_version: entry.factor_version,
    pool: entry.pool_id,
    snapshot_id: snapshotId,
    revision,
    as_of: opts.asOf,
    payload_sha256: payloadSha,
    manifest_sha256: manifestSha,
    generation,
    updated_at: publishedAt,
  };
  const pointerBytes = toBytes(pointer);

  const payloadKey = `${PREFIX}/objects/sha256/${payloadSha}.json`;
  const manifestKey = `${PREFIX}/manifests/sha256/${manifestSha}.json`;
  const receiptKey = `${PREFIX}/snapshots/${entry.factor_id}/${entry.factor_version}/${entry.pool_id}/${snapshotId}.json`;
  const indexKey = `${PREFIX}/snapshot_index/${snapshotId}.json`;
  const pointerKey = `${PREFIX}/latest/${entry.factor_id}/${entry.factor_version}/${entry.pool_id}`;

  bucket.seed(payloadKey, payloadBytes);
  bucket.seed(manifestKey, manifestBytes);
  bucket.seed(receiptKey, receiptBytes);
  bucket.seed(indexKey, receiptBytes);
  if (opts.updatePointer !== false) {
    bucket.seed(pointerKey, pointerBytes);
  }

  return {
    snapshotId,
    payloadBytes,
    manifestBytes,
    receiptBytes,
    pointerBytes,
    payloadKey,
    manifestKey,
    receiptKey,
    indexKey,
    pointerKey,
    payloadSha,
    manifestSha,
    asOf: opts.asOf,
    revision,
  };
}

function assertPrivateSecurityHeaders(res: Response): void {
  assert.equal(res.headers.get("cache-control"), "private, no-store");
  assert.equal(res.headers.get("x-content-type-options"), "nosniff");
  assert.equal(res.headers.get("vary"), "Authorization");
  assert.equal(res.headers.get("access-control-allow-origin"), null);
  assert.match(res.headers.get("content-type") ?? "", /^application\/json/);
}

function makeEnv(bucket: R2ReadOnlyBucket, ...tokenArg: [] | [string | undefined]): FactorApiEnv {
  return {
    FACTOR_BUCKET: bucket,
    FACTOR_API_TOKEN: tokenArg.length === 0 ? TEST_TOKEN : tokenArg[0],
    FACTOR_STORE_PREFIX: PREFIX,
  };
}

function makeRequest(pathAndQuery: string, init?: { method?: string; auth?: string | null }): Request {
  const headers = new Headers();
  if (init?.auth === undefined) {
    headers.set("Authorization", `Bearer ${TEST_TOKEN}`);
  } else if (init.auth !== null) {
    headers.set("Authorization", init.auth);
  }
  return new Request(`https://api-alpha.example.test${pathAndQuery}`, {
    method: init?.method ?? "GET",
    headers,
  });
}

const silentLog = () => {};

describe("Factor API v1 Cloudflare Worker", () => {
  it("serves fresh full-pool and single-symbol /latest with identical rank", async () => {
    const bucket = new MemoryR2Bucket();
    seedSnapshot(bucket, { asOf: "2026-12-21", aaplValue: 0.025 });
    // 2026-12-21 close is 21:00Z, deadline (+150m) is 23:30Z -> fresh at 23:35Z.
    const now = () => Date.parse("2026-12-21T23:35:00Z");

    const fullRes = await handleRequest(
      makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}`),
      makeEnv(bucket),
      { nowMs: now, log: silentLog },
    );
    assert.equal(fullRes.status, 200);
    assertPrivateSecurityHeaders(fullRes);
    const full = (await fullRes.json()) as Record<string, any>;
    assert.equal(full.freshness, "fresh");
    assert.equal(full.as_of, "2026-12-21");
    assert.equal(full.expected_session, "2026-12-21");
    assert.equal(full.research_only, true);
    assert.equal(full.trade_ready, false);
    assert.equal(full.coverage.total, 87);
    assert.equal(full.coverage.valid, 87);
    assert.equal(full.rows.length, 87);

    const singleRes = await handleRequest(
      makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}&symbol=AAPL`),
      makeEnv(bucket),
      { nowMs: now, log: silentLog },
    );
    assert.equal(singleRes.status, 200);
    assertPrivateSecurityHeaders(singleRes);
    const single = (await singleRes.json()) as Record<string, any>;
    assert.deepEqual(single.rows, [{ symbol: "AAPL", value: 0.025, rank_desc: 2, reason: null }]);
    assert.deepEqual(single.coverage, full.coverage);

    const missingSym = await handleRequest(
      makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}&symbol=NOPE`),
      makeEnv(bucket),
      { nowMs: now, log: silentLog },
    );
    assert.equal(missingSym.status, 404);
    assertPrivateSecurityHeaders(missingSym);
  });

  it("never backdates a delayed R2 upload to the local build, even within one second", async () => {
    const bucket = new MemoryR2Bucket();
    const s = seedSnapshot(bucket, { asOf: "2026-12-21" });
    const published = "2026-12-21T23:10:00.456Z";
    bucket.uploaded.set(s.receiptKey, new Date(published));
    bucket.uploaded.set(s.indexKey, new Date("2026-12-21T23:20:00Z"));
    const query = `version=${VERSION}&pool=${POOL}`;
    const history = `history?${query}&start=${s.asOf}&end=${s.asOf}&known_at=`;
    const read = (path: string, now = "2026-12-21T23:35:00Z") => handleRequest(
      makeRequest(`/v1/factors/${FACTOR_5D}/${path}`), makeEnv(bucket),
      { nowMs: () => Date.parse(now), log: silentLog },
    );
    const before = "2026-12-21T23:10:00.455Z";
    for (const result of [await read(history + before), await read(history + published, before)]) {
      assert.equal(result.status, 200);
      const body = await result.json() as any;
      assert.equal(body.known_at, before);
      assert.deepEqual(body.items, []);
      assert.equal(body.pagination.total, 0);
    }
    const at = await read(history + published);
    const items = (await at.json() as any).items;
    assert.equal(items.length, 1);
    assert.equal(items[0].known_at, published);
    assert.equal(items[0].published_at, published);
    for (const path of [`latest?${query}`, `snapshots/${s.snapshotId}`]) {
      const result = await read(path);
      assert.equal(result.status, 200);
      assert.equal((await result.json() as any).published_at, published);
      assert.equal((await read(path, before)).status, 503);
    }
  });

  it("refuses conflicting index copies, malformed times and missing receipt timestamps", async () => {
    const bucket = new MemoryR2Bucket();
    const s = seedSnapshot(bucket, { asOf: "2026-12-21" });
    const query = `version=${VERSION}&pool=${POOL}`;
    const read = (path: string) => handleRequest(
      makeRequest(`/v1/factors/${FACTOR_5D}/${path}`), makeEnv(bucket),
      { nowMs: () => Date.parse("2026-12-21T23:35:00Z"), log: silentLog },
    );
    const changed = JSON.parse(new TextDecoder().decode(s.receiptBytes));
    changed.published_at = "2026-12-21T22:00:00Z";
    bucket.seed(s.indexKey, changed);
    assert.equal((await read(`snapshots/${s.snapshotId}`)).status, 503);
    bucket.seed(s.receiptKey, changed);
    assert.equal((await read(`latest?${query}`)).status, 503);
    bucket.seed(s.receiptKey, s.receiptBytes);
    bucket.uploaded.set(s.receiptKey, new Date(NaN));
    assert.equal((await read(`history?${query}&start=${s.asOf}&end=${s.asOf}`)).status, 503);
  });

  it("enforces fail-closed auth: 401 on missing/wrong token, 503 when secret unset", async () => {
    const bucket = new MemoryR2Bucket();
    seedSnapshot(bucket, { asOf: "2026-12-21" });
    const now = () => Date.parse("2026-12-21T23:35:00Z");

    const missingAuth = await handleRequest(
      makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}`, { auth: null }),
      makeEnv(bucket),
      { nowMs: now, log: silentLog },
    );
    assert.equal(missingAuth.status, 401);
    assert.equal(missingAuth.headers.get("www-authenticate"), "Bearer");
    assertPrivateSecurityHeaders(missingAuth);

    const wrongToken = await handleRequest(
      makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}`, {
        auth: "Bearer wrong-token",
      }),
      makeEnv(bucket),
      { nowMs: now, log: silentLog },
    );
    assert.equal(wrongToken.status, 401);
    assert.equal(wrongToken.headers.get("www-authenticate"), "Bearer");
    assertPrivateSecurityHeaders(wrongToken);

    const badScheme = await handleRequest(
      makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}`, {
        auth: `Basic ${TEST_TOKEN}`,
      }),
      makeEnv(bucket),
      { nowMs: now, log: silentLog },
    );
    assert.equal(badScheme.status, 401);

    const duplicateAuth = await handleRequest(
      makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}`, {
        auth: `Bearer ${TEST_TOKEN}, Bearer other`,
      }),
      makeEnv(bucket),
      { nowMs: now, log: silentLog },
    );
    assert.equal(duplicateAuth.status, 400);
    assertPrivateSecurityHeaders(duplicateAuth);

    for (const unsetToken of [undefined, "", "   "]) {
      const noSecret = await handleRequest(
        makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}`),
        makeEnv(bucket, unsetToken),
        { nowMs: now, log: silentLog },
      );
      assert.equal(noSecret.status, 503);
      assertPrivateSecurityHeaders(noSecret);
      const body = (await noSecret.json()) as { error: { code: string } };
      assert.equal(body.error.code, "auth_not_configured");
    }

    assert.equal(bucket.getCalls.length, 0, "Auth failures must never touch R2");
  });

  it("rejects tokens in URL query parameters before auth or R2 reads", async () => {
    const bucket = new MemoryR2Bucket();
    for (const key of ["token", "access_token", "api_key", "apikey", "Authorization"]) {
      const res = await handleRequest(
        makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}&${key}=secret`),
        makeEnv(bucket),
        { log: silentLog },
      );
      assert.equal(res.status, 400);
      assertPrivateSecurityHeaders(res);
      const body = (await res.json()) as { error: { code: string } };
      assert.equal(body.error.code, "token_in_url_forbidden");
    }
    assert.equal(bucket.getCalls.length, 0);
  });

  it("returns 503 unavailable on missing pointer and 503 stale without values past deadline", async () => {
    const emptyBucket = new MemoryR2Bucket();
    const missingPtr = await handleRequest(
      makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}`),
      makeEnv(emptyBucket),
      { nowMs: () => Date.parse("2026-12-21T23:35:00Z"), log: silentLog },
    );
    assert.equal(missingPtr.status, 503);
    assertPrivateSecurityHeaders(missingPtr);
    assert.equal(((await missingPtr.json()) as any).error.code, "unavailable");

    const bucket = new MemoryR2Bucket();
    seedSnapshot(bucket, { asOf: "2026-12-18" });

    // Weekend (Sunday 2026-12-20): expected session is still Friday 2026-12-18 -> fresh.
    const weekendRes = await handleRequest(
      makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}`),
      makeEnv(bucket),
      { nowMs: () => Date.parse("2026-12-20T12:00:00Z"), log: silentLog },
    );
    assert.equal(weekendRes.status, 200);
    assert.equal(((await weekendRes.json()) as any).freshness, "fresh");

    // Monday 2026-12-21 23:31Z (1 min past 23:30Z deadline): expected 2026-12-21 -> 503 stale, NO values.
    const staleRes = await handleRequest(
      makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}`),
      makeEnv(bucket),
      { nowMs: () => Date.parse("2026-12-21T23:31:00Z"), log: silentLog },
    );
    assert.equal(staleRes.status, 503);
    assertPrivateSecurityHeaders(staleRes);
    const staleBody = (await staleRes.json()) as any;
    assert.equal(staleBody.error.code, "stale");
    assert.equal(staleBody.error.as_of, "2026-12-18");
    assert.equal(staleBody.error.expected_session, "2026-12-21");
    assert.equal(staleBody.error.deadline_utc, "2026-12-21T23:30:00Z");
    assert.equal(staleBody.rows, undefined);
    assert.equal(staleBody.error.rows, undefined);

    // Explicit allow_stale=true returns last verified snapshot tagged stale.
    const allowStaleRes = await handleRequest(
      makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}&allow_stale=true&symbol=AAPL`),
      makeEnv(bucket),
      { nowMs: () => Date.parse("2026-12-21T23:31:00Z"), log: silentLog },
    );
    assert.equal(allowStaleRes.status, 200);
    const allowStaleBody = (await allowStaleRes.json()) as any;
    assert.equal(allowStaleBody.freshness, "stale");
    assert.equal(allowStaleBody.as_of, "2026-12-18");
    assert.equal(allowStaleBody.expected_session, "2026-12-21");
  });

  it("returns 503 integrity_error on missing manifest, corrupt JSON, digest mismatch, or schema errors (never downgrades)", async () => {
    const now = () => Date.parse("2026-12-21T23:35:00Z");

    // 1. Missing manifest
    {
      const bucket = new MemoryR2Bucket();
      const s = seedSnapshot(bucket, { asOf: "2026-12-21" });
      bucket.objects.delete(s.manifestKey);
      const res = await handleRequest(
        makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}&allow_stale=true`),
        makeEnv(bucket),
        { nowMs: now, log: silentLog },
      );
      assert.equal(res.status, 503);
      assertPrivateSecurityHeaders(res);
      assert.equal(((await res.json()) as any).error.code, "integrity_error");
    }

    // 2. Corrupt JSON in pointer
    {
      const bucket = new MemoryR2Bucket();
      const s = seedSnapshot(bucket, { asOf: "2026-12-21" });
      bucket.seed(s.pointerKey, "{not-valid-json");
      const res = await handleRequest(
        makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}`),
        makeEnv(bucket),
        { nowMs: now, log: silentLog },
      );
      assert.equal(res.status, 503);
      assert.equal(((await res.json()) as any).error.code, "integrity_error");
    }

    // 3. Payload bytes tampered (SHA-256 mismatch)
    {
      const bucket = new MemoryR2Bucket();
      const s = seedSnapshot(bucket, { asOf: "2026-12-21" });
      const tampered = new TextDecoder().decode(s.payloadBytes).replace("0.025", "0.999");
      bucket.seed(s.payloadKey, tampered);
      const res = await handleRequest(
        makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}&allow_stale=true`),
        makeEnv(bucket),
        { nowMs: now, log: silentLog },
      );
      assert.equal(res.status, 503);
      assert.equal(((await res.json()) as any).error.code, "integrity_error");
    }

    // 4. Schema error in payload (coverage mismatch, valid hash)
    {
      const bucket = new MemoryR2Bucket();
      const s = seedSnapshot(bucket, { asOf: "2026-12-21" });
      const parsedPayload = JSON.parse(new TextDecoder().decode(s.payloadBytes));
      parsedPayload.coverage.valid = 1; // mismatches 87 valid rows
      const badBytes = toBytes(parsedPayload);
      const badSha = sha256(badBytes);
      bucket.seed(`${PREFIX}/objects/sha256/${badSha}.json`, badBytes);
      const manifest = JSON.parse(new TextDecoder().decode(s.manifestBytes));
      manifest.payload_sha256 = badSha;
      const mBytes = toBytes(manifest);
      const mSha = sha256(mBytes);
      bucket.seed(`${PREFIX}/manifests/sha256/${mSha}.json`, mBytes);
      const receipt = JSON.parse(new TextDecoder().decode(s.receiptBytes));
      receipt.payload_sha256 = badSha;
      receipt.manifest_sha256 = mSha;
      bucket.seed(s.receiptKey, toBytes(receipt));
      const ptr = JSON.parse(new TextDecoder().decode(s.pointerBytes));
      ptr.payload_sha256 = badSha;
      ptr.manifest_sha256 = mSha;
      bucket.seed(s.pointerKey, toBytes(ptr));

      const res = await handleRequest(
        makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}`),
        makeEnv(bucket),
        { nowMs: now, log: silentLog },
      );
      assert.equal(res.status, 503);
      assert.equal(((await res.json()) as any).error.code, "integrity_error");
    }
  });

  it("blocks path traversal, arbitrary keys, and non-allowlisted factors without touching R2", async () => {
    const bucket = new MemoryR2Bucket();
    const traversalPaths = [
      "/v1/factors/../../etc/passwd",
      "/v1/factors/%2e%2e/latest?version=1.0&pool=us_selected_equities_v2",
      "/v1/factors/ohlcv.momentum.ret_5d/snapshots/..%2fsecret",
      "/v1/factors/ohlcv.momentum.ret_5d/snapshots/a%5cb",
      "/v1/factors/ohlcv.momentum.ret_5d/snapshots/..secret",
      "/v1/factors//latest?version=1.0&pool=us_selected_equities_v2",
      "/v1/factors/unknown.factor/latest?version=1.0&pool=us_selected_equities_v2",
      `/v1/factors/${FACTOR_5D}/latest?version=9.9&pool=${POOL}`,
      `/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=evil_pool`,
    ];
    for (const p of traversalPaths) {
      const res = await handleRequest(makeRequest(p), makeEnv(bucket), { log: silentLog });
      assert.ok(res.status === 400 || res.status === 404, `expected 400/404 for ${p}, got ${res.status}`);
      assertPrivateSecurityHeaders(res);
    }
    assert.equal(bucket.getCalls.length, 0);
    assert.equal(bucket.listCalls.length, 0);
  });

  it("restricts HTTP methods to GET (405) with no CORS wildcard headers", async () => {
    const bucket = new MemoryR2Bucket();
    for (const method of ["POST", "PUT", "DELETE", "PATCH", "OPTIONS"]) {
      const res = await handleRequest(
        makeRequest(`/v1/factors`, { method }),
        makeEnv(bucket),
        { log: silentLog },
      );
      assert.equal(res.status, 405, `expected 405 for ${method}`);
      assert.equal(res.headers.get("allow"), "GET");
      assertPrivateSecurityHeaders(res);
    }
  });

  it("serves /health, /healthz, /openapi.json, /v1/factors, /snapshots/{id}, and paginated /history with known_at", async () => {
    const bucket = new MemoryR2Bucket(1); // force multi-page R2 cursor listing!
    const s1 = seedSnapshot(bucket, {
      asOf: "2026-12-18",
      revision: 1,
      aaplValue: 0.01,
      publishedAt: "2026-12-18T23:05:00Z",
      updatePointer: false,
    });
    const s2 = seedSnapshot(bucket, {
      asOf: "2026-12-21",
      revision: 1,
      generation: 2,
      aaplValue: 0.025,
      publishedAt: "2026-12-21T23:05:00Z",
    });
    seedSnapshot(bucket, {
      asOf: "2026-12-21",
      revision: 2,
      generation: 3,
      aaplValue: 0.031,
      publishedAt: "2026-12-22T01:00:00Z",
      correctionReason: "late split adjustment",
    });
    seedSnapshot(bucket, {
      entry: ENTRY_3D,
      asOf: "2026-12-21",
      revision: 1,
      aaplValue: 0.015,
    });

    // /health works even with missing secret and empty bucket.
    const health = await handleRequest(
      makeRequest("/health", { auth: null }),
      makeEnv(new MemoryR2Bucket(), undefined),
      { log: silentLog },
    );
    assert.equal(health.status, 200);
    assertPrivateSecurityHeaders(health);
    assert.equal(((await health.json()) as any).status, "ok");

    const healthz = await handleRequest(makeRequest("/healthz", { auth: null }), makeEnv(bucket), { log: silentLog });
    assert.equal(healthz.status, 200);

    const openapiRes = await handleRequest(makeRequest("/openapi.json", { auth: null }), makeEnv(bucket), {
      log: silentLog,
    });
    assert.equal(openapiRes.status, 200);
    assert.equal(((await openapiRes.json()) as any).openapi, "3.1.0");

    // /v1/factors returns all 4 allowlisted factors, sorted.
    const listRes = await handleRequest(makeRequest("/v1/factors"), makeEnv(bucket), { log: silentLog });
    assert.equal(listRes.status, 200);
    const listBody = (await listRes.json()) as any;
    assert.equal(listBody.factors.length, 4);
    assert.equal(listBody.api_version, "v1");
    assert.equal(listBody.research_only, true);
    assert.equal(listBody.trade_ready, false);

    // /v1/factors rejects unexpected query params.
    const listBad = await handleRequest(makeRequest("/v1/factors?foo=bar"), makeEnv(bucket), { log: silentLog });
    assert.equal(listBad.status, 400);

    // /snapshots/{id} returns historical snapshot and blocks cross-factor lookup.
    const snapRes = await handleRequest(
      makeRequest(`/v1/factors/${FACTOR_5D}/snapshots/${s1.snapshotId}`),
      makeEnv(bucket),
      { log: silentLog },
    );
    assert.equal(snapRes.status, 200);
    const snapBody = (await snapRes.json()) as any;
    assert.equal(snapBody.freshness, "historical");
    assert.equal(snapBody.as_of, "2026-12-18");

    const crossFactor = await handleRequest(
      makeRequest(`/v1/factors/${FACTOR_3D}/snapshots/${s2.snapshotId}`),
      makeEnv(bucket),
      { log: silentLog },
    );
    assert.equal(crossFactor.status, 404);

    // /history filters by known_at (hides revision 2 published at 2026-12-22T01:00:00Z).
    const histBefore = await handleRequest(
      makeRequest(
        `/v1/factors/${FACTOR_5D}/history?version=${VERSION}&pool=${POOL}&symbol=AAPL&start=2026-12-18&end=2026-12-21&known_at=2026-12-21T23:59:59Z`,
      ),
      makeEnv(bucket),
      { log: silentLog },
    );
    assert.equal(histBefore.status, 200);
    const histBeforeBody = (await histBefore.json()) as any;
    assert.equal(histBeforeBody.empty_segment, false);
    assert.equal(histBeforeBody.items.length, 2);
    assert.equal(histBeforeBody.items[0].as_of, "2026-12-18");
    assert.equal(histBeforeBody.items[1].revision, 1);
    assert.equal(histBeforeBody.items[1].value, 0.025);
    assert.ok(bucket.listCalls.length >= 3, "cursor pagination should iterate all pages");

    // /history after revision 2 includes all 3 revisions and supports limit/offset.
    const histAfter = await handleRequest(
      makeRequest(
        `/v1/factors/${FACTOR_5D}/history?version=${VERSION}&pool=${POOL}&symbol=AAPL&start=2026-12-18&end=2026-12-21&known_at=2026-12-22T02:00:00Z&limit=2&offset=1`,
      ),
      makeEnv(bucket),
      { log: silentLog },
    );
    assert.equal(histAfter.status, 200);
    const histAfterBody = (await histAfter.json()) as any;
    assert.equal(histAfterBody.pagination.total, 3);
    assert.equal(histAfterBody.pagination.has_more, false);
    assert.equal(histAfterBody.items.length, 2);
    assert.equal(histAfterBody.items[1].revision, 2);
    assert.equal(histAfterBody.items[1].correction_reason, "late split adjustment");

    // Empty history segment.
    const emptyHist = await handleRequest(
      makeRequest(
        `/v1/factors/${FACTOR_5D}/history?version=${VERSION}&pool=${POOL}&start=2026-11-01&end=2026-11-10`,
      ),
      makeEnv(bucket),
      { log: silentLog },
    );
    assert.equal(emptyHist.status, 200);
    assert.equal(((await emptyHist.json()) as any).empty_segment, true);

    // Invalid history params.
    const tooWide = await handleRequest(
      makeRequest(`/v1/factors/${FACTOR_5D}/history?version=${VERSION}&pool=${POOL}&start=2025-01-01&end=2026-12-31`),
      makeEnv(bucket),
      { log: silentLog },
    );
    assert.equal(tooWide.status, 422);

    const inverted = await handleRequest(
      makeRequest(`/v1/factors/${FACTOR_5D}/history?version=${VERSION}&pool=${POOL}&start=2026-12-21&end=2026-12-18`),
      makeEnv(bucket),
      { log: silentLog },
    );
    assert.equal(inverted.status, 422);

    const badKnownAt = await handleRequest(
      makeRequest(
        `/v1/factors/${FACTOR_5D}/history?version=${VERSION}&pool=${POOL}&start=2026-12-18&end=2026-12-21&known_at=2026-12-21`,
      ),
      makeEnv(bucket),
      { log: silentLog },
    );
    assert.equal(badKnownAt.status, 422);
  });

  it("performs zero mutations over 100 GETs and never logs tokens or Authorization headers", async () => {
    const bucket = new MemoryR2Bucket();
    seedSnapshot(bucket, { asOf: "2026-12-21" });
    const logs: string[] = [];
    const captureLog = (_level: "info" | "error", entry: Record<string, unknown>) => {
      logs.push(JSON.stringify(entry));
    };
    const now = () => Date.parse("2026-12-21T23:35:00Z");

    for (let i = 0; i < 100; i += 1) {
      const res = await handleRequest(
        makeRequest(`/v1/factors/${FACTOR_5D}/latest?version=${VERSION}&pool=${POOL}&symbol=AAPL`),
        makeEnv(bucket),
        { nowMs: now, log: captureLog },
      );
      assert.equal(res.status, 200);
    }

    assert.equal(logs.length, 100);
    for (const line of logs) {
      assert.ok(!line.includes(TEST_TOKEN), "secret token must never appear in logs");
      assert.ok(!line.toLowerCase().includes("authorization"), "Authorization header must never appear in logs");
      assert.ok(!line.includes("?"), "raw query string must never appear in logs");
    }
  });

  it("serves the canonical API specification", async () => {
    const response = await handleRequest(makeRequest("/openapi.json"), makeEnv(new MemoryR2Bucket()), { log: silentLog });
    assert.equal(response.status, 200);
    const spec = JSON.parse(readFileSync(join(REPO_ROOT, "docs/api/factor_results_api_v1.openapi.json"), "utf8"));
    assert.deepEqual(await response.json(), spec);
  });

  it("validates snapshots with scripts/validate-and-pack-snapshot.mjs and puts pointer last", () => {
    const tmp = mkdtempSync(join(tmpdir(), "factor-api-pack-"));
    try {
      const bucket = new MemoryR2Bucket();
      const s = seedSnapshot(bucket, { asOf: "2026-12-21" });
      for (const [key, bytes] of bucket.objects.entries()) {
        const dest = join(tmp, ...key.split("/"));
        mkdirSync(dirname(dest), { recursive: true });
        writeFileSync(dest, bytes);
      }
      const plan = validateAndBuildUploadPlan({
        storeRoot: tmp,
        factorId: FACTOR_5D,
        version: VERSION,
        poolId: POOL,
      });
      assert.equal(plan.uploads.length, 5);
      assert.deepEqual(
        plan.uploads.map((u) => u.kind),
        ["payload", "manifest", "receipt", "snapshot_index", "latest_pointer"],
      );
      assert.equal(plan.research_only, true);
      assert.equal(plan.trade_ready, false);
      assert.ok(plan.warnings.length === 1);

      assert.throws(() => validateAndBuildUploadPlan({
        storeRoot: tmp, factorId: FACTOR_5D, version: VERSION, poolId: POOL, production: true,
      }), /governed research slice/);

      // Tamper payload bytes -> validator must reject.
      const payloadFile = join(tmp, ...s.payloadKey.split("/"));
      writeFileSync(payloadFile, new TextDecoder().decode(s.payloadBytes).replace("0.025", "0.999"));
      assert.throws(() =>
        validateAndBuildUploadPlan({
          storeRoot: tmp,
          factorId: FACTOR_5D,
          version: VERSION,
          poolId: POOL,
        }),
      );

      // Non-finite NaN JSON -> validator must reject.
      writeFileSync(payloadFile, '{"factor_id": NaN}');
      assert.throws(() =>
        validateAndBuildUploadPlan({
          storeRoot: tmp,
          factorId: FACTOR_5D,
          version: VERSION,
          poolId: POOL,
        }),
      );
    } finally {
      rmSync(tmp, { recursive: true, force: true });
    }
  });
});
