/**
 * Pure read-only HTTP handler for Alpha Engine Factor Results API v1 on
 * Cloudflare Workers + private R2.
 *
 * Security & data boundaries:
 * - Read-only R2 access (`get` and `list` only — never `put` or `delete`).
 * - Fail-closed Bearer token auth using SHA-256 + `crypto.subtle.timingSafeEqual`
 *   (with constant-time XOR fallback over fixed 32-byte digests for Node tests).
 * - Auth & raw-path traversal checks run BEFORE any R2 read.
 * - Every response carries `Cache-Control: private, no-store`,
 *   `X-Content-Type-Options: nosniff`, and `Vary: Authorization`.
 * - No CORS wildcard headers (private non-browser API).
 * - Structured JSON logs NEVER include tokens, Authorization headers, or raw query strings.
 * - `research_only: true`, `trade_ready: false` on every payload.
 */

import allowlistRaw from "../../../configs/factor_api/publication_allowlist.json" with { type: "json" };
import openapiRaw from "../../../docs/api/factor_results_api_v1.openapi.json" with { type: "json" };
import scheduleRaw from "../../../configs/factor_api/market_schedule.json" with { type: "json" };
import {
  API_VERSION,
  FactorContractError,
  MAX_SNAPSHOT_BYTES,
  buildEntryMap,
  isPlainObject,
  isSafeComponent,
  normalizeStorePrefix,
  parseStrictJsonBytes,
  sha256Hex,
  validateAllowlist,
  validateSnapshotBindings,
  validatePointer,
  validateReceipt,
  type AllowlistDocument,
  type AllowlistEntry,
  type FactorRow,
  type SnapshotPayload,
  type SnapshotReceipt,
} from "./contracts.ts";
import {
  evaluateFreshness,
  historicalDeadlineIso,
  isValidIsoDate,
  isoZ,
  loadMarketSchedule,
  parseUtcMs,
  type MarketSchedule,
} from "./freshness.ts";

const MAX_HISTORY_RANGE_DAYS = 366;
const DEFAULT_HISTORY_LIMIT = 50;
const MAX_HISTORY_LIMIT = 200;
const MAX_HISTORY_OFFSET = 1_000_000;
const MAX_R2_LIST_PAGES = 20;

const TOKEN_QUERY_KEYS = new Set([
  "token",
  "access_token",
  "api_key",
  "apikey",
  "authorization",
]);

export interface R2ObjectLike {
  readonly size: number;
  readonly uploaded: Date;
  arrayBuffer(): Promise<ArrayBuffer>;
}

export interface R2ListResultLike {
  readonly objects: ReadonlyArray<{ readonly key: string }>;
  readonly truncated: boolean;
  readonly cursor?: string;
}

export interface R2ReadOnlyBucket {
  get(key: string): Promise<R2ObjectLike | null>;
  list(options?: { prefix?: string; cursor?: string; limit?: number }): Promise<R2ListResultLike>;
}

export interface FactorApiEnv {
  readonly FACTOR_BUCKET?: R2ReadOnlyBucket;
  readonly FACTOR_API_TOKEN?: string;
  readonly FACTOR_STORE_PREFIX?: string;
}

export interface HandlerOptions {
  readonly nowMs?: () => number;
  readonly allowlist?: AllowlistDocument;
  readonly schedule?: MarketSchedule;
  readonly openapi?: unknown;
  readonly log?: (level: "info" | "error", entry: Record<string, unknown>) => void;
}

class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly extra?: Record<string, unknown>;
  readonly extraHeaders?: Record<string, string>;

  constructor(
    status: number,
    code: string,
    message: string,
    options?: {
      extra?: Record<string, unknown>;
      headers?: Record<string, string>;
    },
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.extra = options?.extra;
    this.extraHeaders = options?.headers;
  }
}

class StoreNotFoundError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "StoreNotFoundError";
  }
}

class StoreIntegrityError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "StoreIntegrityError";
  }
}

// Immutable, module-level static config validated once on isolate startup.
// No mutable request-scoped state is stored at module scope.
const DEFAULT_ALLOWLIST = validateAllowlist(allowlistRaw);
const DEFAULT_SCHEDULE = loadMarketSchedule(scheduleRaw);

function jsonResponse(
  status: number,
  body: unknown,
  extraHeaders?: Record<string, string>,
): Response {
  const headers = new Headers({
    "content-type": "application/json; charset=utf-8",
    "cache-control": "private, no-store",
    "x-content-type-options": "nosniff",
    "vary": "Authorization",
  });
  if (extraHeaders) {
    for (const [k, v] of Object.entries(extraHeaders)) {
      headers.set(k, v);
    }
  }
  return new Response(JSON.stringify(body), { status, headers });
}

function errorBody(code: string, message: string, extra?: Record<string, unknown>): Record<string, unknown> {
  const inner: Record<string, unknown> = { code, message };
  if (extra) {
    Object.assign(inner, extra);
  }
  return { error: inner };
}

/**
 * Constant-time string comparison.
 * Both inputs are hashed to fixed 32-byte SHA-256 digests first so input length
 * is never leaked via timing or early return.
 */
async function timingSafeEqualStrings(provided: string, expected: string): Promise<boolean> {
  const encoder = new TextEncoder();
  const [providedDigest, expectedDigest] = await Promise.all([
    crypto.subtle.digest("SHA-256", encoder.encode(provided)),
    crypto.subtle.digest("SHA-256", encoder.encode(expected)),
  ]);
  const subtle = crypto.subtle as SubtleCrypto & {
    timingSafeEqual?: (a: ArrayBuffer | ArrayBufferView, b: ArrayBuffer | ArrayBufferView) => boolean;
  };
  if (typeof subtle.timingSafeEqual === "function") {
    return subtle.timingSafeEqual(providedDigest, expectedDigest);
  }
  const a = new Uint8Array(providedDigest);
  const b = new Uint8Array(expectedDigest);
  let diff = a.length ^ b.length;
  const len = Math.min(a.length, b.length);
  for (let i = 0; i < len; i += 1) {
    diff |= a[i] ^ b[i];
  }
  return diff === 0;
}

function extractRawPathAndQuery(rawUrl: string): { rawPath: string; rawQuery: string } {
  const schemeIdx = rawUrl.indexOf("://");
  const afterAuthority = schemeIdx >= 0 ? rawUrl.indexOf("/", schemeIdx + 3) : rawUrl.indexOf("/");
  const pathAndRest = afterAuthority >= 0 ? rawUrl.slice(afterAuthority) : "/";
  const hashIdx = pathAndRest.indexOf("#");
  const withoutHash = hashIdx >= 0 ? pathAndRest.slice(0, hashIdx) : pathAndRest;
  const qIdx = withoutHash.indexOf("?");
  if (qIdx < 0) {
    return { rawPath: withoutHash, rawQuery: "" };
  }
  return { rawPath: withoutHash.slice(0, qIdx), rawQuery: withoutHash.slice(qIdx + 1) };
}

function assertSafeRawPath(rawPath: string): void {
  if (!rawPath.startsWith("/")) {
    throw new ApiError(400, "invalid_path", "malformed request path");
  }
  const lowered = rawPath.toLowerCase();
  if (
    rawPath.includes("\\") ||
    rawPath.includes("\0") ||
    rawPath.includes("//") ||
    rawPath.includes("..") ||
    lowered.includes("%2e") ||
    lowered.includes("%2f") ||
    lowered.includes("%5c") ||
    lowered.includes("%00")
  ) {
    throw new ApiError(400, "invalid_path", "invalid path characters or traversal sequence");
  }
}

function parseRawQueryStrict(rawQuery: string): Map<string, string[]> {
  const params = new Map<string, string[]>();
  if (!rawQuery) {
    return params;
  }
  for (const part of rawQuery.split("&")) {
    if (!part) {
      throw new ApiError(400, "malformed_query", "query string is malformed");
    }
    const eqIdx = part.indexOf("=");
    if (eqIdx < 0) {
      throw new ApiError(400, "malformed_query", "query string is malformed");
    }
    const rawKey = part.slice(0, eqIdx).replace(/\+/g, " ");
    const rawVal = part.slice(eqIdx + 1).replace(/\+/g, " ");
    let key: string;
    let val: string;
    try {
      key = decodeURIComponent(rawKey);
      val = decodeURIComponent(rawVal);
    } catch {
      throw new ApiError(400, "malformed_query", "query string is not valid UTF-8");
    }
    if (!key) {
      throw new ApiError(400, "malformed_query", "query parameter name is empty");
    }
    if (TOKEN_QUERY_KEYS.has(key.toLowerCase())) {
      throw new ApiError(400, "token_in_url_forbidden", "tokens must not be sent in the URL");
    }
    const list = params.get(key) ?? [];
    list.push(val);
    params.set(key, list);
  }
  return params;
}

function singleParams(
  parsed: Map<string, string[]>,
  allowed: ReadonlySet<string>,
): Map<string, string> {
  const out = new Map<string, string>();
  for (const [key, values] of parsed.entries()) {
    if (values.length !== 1) {
      throw new ApiError(400, "duplicate_parameter", "each query parameter must appear once");
    }
    if (!allowed.has(key)) {
      throw new ApiError(400, "unknown_parameter", "query parameter is not supported");
    }
    out.set(key, values[0].trim());
  }
  return out;
}

function requireNonEmptyParam(params: Map<string, string>, field: string): string {
  const value = (params.get(field) ?? "").trim();
  if (!value) {
    throw new ApiError(422, "missing_parameter", `${field} is required`);
  }
  return value;
}

function parseBoolParam(raw: string | undefined, field: string): boolean {
  if (raw === undefined) {
    return false;
  }
  const lowered = raw.toLowerCase();
  if (lowered === "true") {
    return true;
  }
  if (lowered === "false") {
    return false;
  }
  throw new ApiError(422, "invalid_parameter", `${field} must be true or false`);
}

function parseIntParam(
  raw: string | undefined,
  field: string,
  defaultValue: number,
  min: number,
  max: number,
): number {
  if (raw === undefined) {
    return defaultValue;
  }
  if (!/^\d+$/.test(raw)) {
    throw new ApiError(422, "invalid_parameter", `${field} must be an integer`);
  }
  const num = Number(raw);
  if (!Number.isSafeInteger(num) || num < min || num > max) {
    throw new ApiError(422, "invalid_parameter", `${field} must be between ${min} and ${max}`);
  }
  return num;
}

async function authenticateRequest(request: Request, env: FactorApiEnv): Promise<void> {
  const expectedToken = typeof env.FACTOR_API_TOKEN === "string" ? env.FACTOR_API_TOKEN.trim() : "";
  if (!expectedToken) {
    throw new ApiError(503, "auth_not_configured", "authentication secret is not configured");
  }
  const authorization = request.headers.get("authorization");
  if (!authorization) {
    throw new ApiError(401, "authentication_required", "Authorization: Bearer token is required", {
      headers: { "WWW-Authenticate": "Bearer" },
    });
  }
  // Fetch Headers merges repeated Authorization headers with ", ". Fail closed.
  if (authorization.includes(",")) {
    throw new ApiError(400, "malformed_request", "multiple Authorization headers are not allowed");
  }
  const spaceIdx = authorization.indexOf(" ");
  if (spaceIdx <= 0) {
    throw new ApiError(401, "authentication_required", "Authorization: Bearer token is required", {
      headers: { "WWW-Authenticate": "Bearer" },
    });
  }
  const scheme = authorization.slice(0, spaceIdx);
  const providedToken = authorization.slice(spaceIdx + 1).trim();
  if (scheme.toLowerCase() !== "bearer" || !providedToken) {
    throw new ApiError(401, "authentication_required", "Authorization: Bearer token is required", {
      headers: { "WWW-Authenticate": "Bearer" },
    });
  }
  if (/[\s\r\n]/.test(providedToken)) {
    throw new ApiError(401, "invalid_token", "invalid bearer token", {
      headers: { "WWW-Authenticate": "Bearer" },
    });
  }
  const matches = await timingSafeEqualStrings(providedToken, expectedToken);
  if (!matches) {
    throw new ApiError(401, "invalid_token", "invalid bearer token", {
      headers: { "WWW-Authenticate": "Bearer" },
    });
  }
}

function buildKey(prefix: string, parts: ReadonlyArray<string>): string {
  for (const part of parts) {
    if (!isSafeComponent(part)) {
      throw new StoreIntegrityError("invalid storage key component");
    }
  }
  return `${prefix}/${parts.join("/")}`;
}

async function readR2Bytes(bucket: R2ReadOnlyBucket, key: string) {
  const object = await bucket.get(key);
  if (object === null) {
    throw new StoreNotFoundError(`missing object: ${key}`);
  }
  if (object.size > MAX_SNAPSHOT_BYTES) {
    throw new StoreIntegrityError("stored object exceeds maximum allowed size");
  }
  const buffer = await object.arrayBuffer();
  if (buffer.byteLength > MAX_SNAPSHOT_BYTES) {
    throw new StoreIntegrityError("stored object exceeds maximum allowed size");
  }
  return { bytes: new Uint8Array(buffer), uploaded: object.uploaded };
}

// Only the canonical receipt makes a release discoverable by history. A local
// build can precede R2 publication by hours. Repaired indexes and later pointer
// writes must neither backdate that release nor move its first known time.
async function readPublication(
  bucket: R2ReadOnlyBucket, key: string, indexed?: SnapshotReceipt,
): Promise<SnapshotReceipt> {
  const { bytes, uploaded } = await readR2Bytes(bucket, key);
  const receipt = validateReceipt(parseStrictJsonBytes(bytes));
  if (indexed && JSON.stringify(receipt) !== JSON.stringify(indexed)) {
    throw new StoreIntegrityError("snapshot index and canonical receipt disagree");
  }
  const uploadedMs = uploaded?.getTime();
  const availableMs = parseUtcMs(receipt.available_at);
  const computedMs = parseUtcMs(receipt.computed_at);
  const declaredMs = parseUtcMs(receipt.published_at);
  if (!Number.isFinite(uploadedMs) || computedMs < availableMs || declaredMs < computedMs) {
    throw new StoreIntegrityError("receipt publication chronology is invalid");
  }
  const publishedMs = Math.max(declaredMs, uploadedMs);
  return {
    ...receipt,
    published_at: isoZ(publishedMs),
    known_at: isoZ(Math.max(publishedMs, parseUtcMs(receipt.known_at))),
  };
}

async function readR2Json(bucket: R2ReadOnlyBucket, key: string): Promise<unknown> {
  const { bytes } = await readR2Bytes(bucket, key);
  try {
    return parseStrictJsonBytes(bytes);
  } catch {
    throw new StoreIntegrityError("stored JSON is malformed or contains non-finite numbers");
  }
}

async function readR2JsonVerified(
  bucket: R2ReadOnlyBucket,
  key: string,
  expectedSha256: string,
): Promise<unknown> {
  const { bytes } = await readR2Bytes(bucket, key);
  const actualSha = await sha256Hex(bytes);
  if (actualSha !== expectedSha256) {
    throw new StoreIntegrityError("stored object digest mismatch");
  }
  try {
    return parseStrictJsonBytes(bytes);
  } catch {
    throw new StoreIntegrityError("stored JSON is malformed or contains non-finite numbers");
  }
}

async function readVerifiedSnapshot(
  bucket: R2ReadOnlyBucket,
  prefix: string,
  receipt: SnapshotReceipt,
  entry: AllowlistEntry,
): Promise<{ payload: SnapshotPayload; manifest: Record<string, unknown> }> {
  const payloadKey = buildKey(prefix, ["objects", "sha256", `${receipt.payload_sha256}.json`]);
  const manifestKey = buildKey(prefix, ["manifests", "sha256", `${receipt.manifest_sha256}.json`]);

  let payloadRaw: unknown;
  let manifestRaw: unknown;
  try {
    [payloadRaw, manifestRaw] = await Promise.all([
      readR2JsonVerified(bucket, payloadKey, receipt.payload_sha256),
      readR2JsonVerified(bucket, manifestKey, receipt.manifest_sha256),
    ]);
  } catch (err) {
    if (err instanceof StoreNotFoundError || err instanceof StoreIntegrityError) {
      throw new StoreIntegrityError(err.message);
    }
    throw err;
  }

  try {
    return validateSnapshotBindings(payloadRaw, manifestRaw, entry, receipt);
  } catch (err) {
    throw new StoreIntegrityError(err instanceof FactorContractError ? err.message : "snapshot contract invalid");
  }
}

function rowForSymbol(payload: SnapshotPayload, symbol: string): FactorRow {
  for (const row of payload.rows) {
    if (row.symbol === symbol) {
      return { ...row };
    }
  }
  throw new ApiError(404, "symbol_not_found", "symbol is not a member of this snapshot pool");
}

function formatSnapshotResponse(
  payload: SnapshotPayload,
  receipt: SnapshotReceipt,
  freshness: "fresh" | "stale" | "historical",
  expectedSession: string,
  deadlineUtc: string,
  symbol?: string,
): Record<string, unknown> {
  const rows = symbol !== undefined ? [rowForSymbol(payload, symbol)] : payload.rows.map((r) => ({ ...r }));
  return {
    factor_id: payload.factor_id,
    factor_version: payload.factor_version,
    pool: payload.pool,
    market: payload.market,
    snapshot_id: receipt.snapshot_id,
    revision: receipt.revision,
    as_of: payload.as_of,
    expected_session: expectedSession,
    available_at: receipt.available_at,
    published_at: receipt.published_at,
    deadline_utc: deadlineUtc,
    freshness,
    evidence_status: payload.evidence_status,
    evidence_id: payload.evidence_id,
    coverage: payload.coverage,
    unit: payload.unit,
    rows,
    research_only: true,
    trade_ready: false,
  };
}

function lookupAllowlistEntry(
  entryMap: Map<string, AllowlistEntry>,
  factorId: string,
  version: string,
  pool: string,
): AllowlistEntry {
  const entry = entryMap.get(`${factorId}\0${version}\0${pool}`);
  if (!entry) {
    throw new ApiError(404, "not_found", "factor/version/pool is not published");
  }
  return entry;
}

function requireBucket(env: FactorApiEnv): R2ReadOnlyBucket {
  if (!env.FACTOR_BUCKET) {
    throw new ApiError(503, "storage_not_configured", "private R2 bucket binding is unavailable");
  }
  return env.FACTOR_BUCKET;
}

async function listAllReceiptKeys(
  bucket: R2ReadOnlyBucket,
  prefix: string,
  factorId: string,
  version: string,
  pool: string,
): Promise<string[]> {
  const listPrefix = `${buildKey(prefix, ["snapshots", factorId, version, pool])}/`;
  const keys: string[] = [];
  let cursor: string | undefined;
  for (let pageIndex = 0; pageIndex < MAX_R2_LIST_PAGES; pageIndex += 1) {
    const listed = await bucket.list({ prefix: listPrefix, cursor, limit: 1000 });
    for (const obj of listed.objects) {
      if (obj.key.startsWith(listPrefix) && obj.key.endsWith(".json")) {
        keys.push(obj.key);
      }
    }
    if (!listed.truncated || !listed.cursor) {
      return keys.sort();
    }
    cursor = listed.cursor;
  }
  throw new StoreIntegrityError("snapshot listing exceeded pagination bound");
}

function defaultLog(level: "info" | "error", entry: Record<string, unknown>): void {
  const line = JSON.stringify(entry);
  if (level === "error") {
    console.error(line);
  } else {
    console.log(line);
  }
}

export async function handleRequest(
  request: Request,
  env: FactorApiEnv,
  options?: HandlerOptions,
): Promise<Response> {
  const requestId = crypto.randomUUID();
  const nowFn = options?.nowMs ?? (() => Date.now());
  const startedAt = nowFn();
  const log = options?.log ?? defaultLog;
  const allowlist = options?.allowlist ?? DEFAULT_ALLOWLIST;
  const schedule = options?.schedule ?? DEFAULT_SCHEDULE;
  const openapi = options?.openapi ?? openapiRaw;
  const entryMap = buildEntryMap(allowlist);

  let safePathname = "/";
  let logFactorId: string | undefined;
  let logPool: string | undefined;
  let responseStatus = 500;
  let responseCode: string | undefined;

  try {
    const { rawPath, rawQuery } = extractRawPathAndQuery(request.url);
    assertSafeRawPath(rawPath);
    safePathname = rawPath;

    if (request.method !== "GET") {
      throw new ApiError(405, "method_not_allowed", "only GET is supported", {
        headers: { Allow: "GET" },
      });
    }

    if (rawPath === "/health" || rawPath === "/healthz") {
      responseStatus = 200;
      return jsonResponse(200, {
        status: "ok",
        service: "alpha-engine-factor-api",
        api_version: API_VERSION,
      });
    }

    if (rawPath === "/openapi.json") {
      if (!isPlainObject(openapi)) {
        throw new ApiError(404, "not_found", "OpenAPI document is not configured");
      }
      responseStatus = 200;
      return jsonResponse(200, openapi);
    }

    if (!rawPath.startsWith("/v1/factors")) {
      throw new ApiError(404, "not_found", "route not found");
    }

    // Reject malformed query strings and tokens in URLs BEFORE auth or R2 reads.
    const parsedQuery = parseRawQueryStrict(rawQuery);

    // Fail-closed Bearer token authentication BEFORE any R2 read.
    await authenticateRequest(request, env);

    const storePrefix = normalizeStorePrefix(env.FACTOR_STORE_PREFIX);
    const segments = rawPath.split("/").filter((s) => s.length > 0);
    if (segments[0] !== "v1" || segments[1] !== "factors") {
      throw new ApiError(404, "not_found", "route not found");
    }

    if (segments.length === 2) {
      singleParams(parsedQuery, new Set());
      const factors = allowlist.entries
        .map((entry) => ({
          factor_id: entry.factor_id,
          factor_version: entry.factor_version,
          market: entry.market,
          pool_id: entry.pool_id,
          evidence_status: entry.evidence_status,
          evidence_id: entry.evidence_id,
          unit: entry.unit,
          update_deadline_minutes: entry.update_deadline_minutes,
          min_coverage_ratio: entry.min_coverage_ratio,
        }))
        .sort((a, b) => {
          if (a.factor_id !== b.factor_id) return a.factor_id < b.factor_id ? -1 : 1;
          if (a.factor_version !== b.factor_version) return a.factor_version < b.factor_version ? -1 : 1;
          return a.pool_id < b.pool_id ? -1 : a.pool_id > b.pool_id ? 1 : 0;
        });
      responseStatus = 200;
      return jsonResponse(200, {
        factors,
        api_version: API_VERSION,
        research_only: true,
        trade_ready: false,
      });
    }

    if (segments.length < 4) {
      throw new ApiError(404, "not_found", "route not found");
    }

    const factorId = segments[2];
    if (!isSafeComponent(factorId)) {
      throw new ApiError(404, "not_found", "route not found");
    }
    logFactorId = factorId;
    const action = segments[3];
    const nowMs = nowFn();

    if (action === "latest" && segments.length === 4) {
      const params = singleParams(parsedQuery, new Set(["version", "pool", "symbol", "allow_stale"]));
      const version = requireNonEmptyParam(params, "version");
      const pool = requireNonEmptyParam(params, "pool");
      logPool = pool;
      const allowStale = parseBoolParam(params.get("allow_stale"), "allow_stale");
      const symbol = params.get("symbol");
      if (symbol !== undefined && !symbol) {
        throw new ApiError(422, "invalid_parameter", "symbol must be non-empty when provided");
      }

      const entry = lookupAllowlistEntry(entryMap, factorId, version, pool);
      const bucket = requireBucket(env);

      // Canonical latest pointer path matches src/factor_api/store.py:437 (no .json suffix).
      const pointerKey = buildKey(storePrefix, ["latest", factorId, version, pool]);
      let pointerRaw: unknown;
      try {
        pointerRaw = await readR2Json(bucket, pointerKey);
      } catch (err) {
        if (err instanceof StoreNotFoundError) {
          throw new ApiError(503, "unavailable", "no verified snapshot is available");
        }
        throw new ApiError(503, "integrity_error", "latest pointer is corrupt; no data returned");
      }

      let pointer;
      try {
        pointer = validatePointer(pointerRaw, factorId, version, pool);
      } catch {
        throw new ApiError(503, "integrity_error", "latest pointer is corrupt; no data returned");
      }

      const receiptKey = buildKey(storePrefix, [
        "snapshots",
        factorId,
        version,
        pool,
        `${pointer.snapshot_id}.json`,
      ]);
      let receipt: SnapshotReceipt;
      try {
        receipt = await readPublication(bucket, receiptKey);
        if (parseUtcMs(receipt.known_at) > nowMs) throw new StoreIntegrityError("unreleased pointer target");
      } catch (err) {
        if (err instanceof StoreNotFoundError) {
          throw new ApiError(503, "integrity_error", "latest pointer target is missing; no data returned");
        }
        throw new ApiError(503, "integrity_error", "stored receipt is corrupt; no data returned");
      }

      if (
        receipt.factor_id !== factorId ||
        receipt.factor_version !== version ||
        receipt.pool !== pool ||
        receipt.snapshot_id !== pointer.snapshot_id ||
        receipt.payload_sha256 !== pointer.payload_sha256 ||
        receipt.manifest_sha256 !== pointer.manifest_sha256 ||
        receipt.revision !== pointer.revision ||
        receipt.as_of !== pointer.as_of
      ) {
        throw new ApiError(503, "integrity_error", "latest pointer binding mismatch; no data returned");
      }

      const verified = await readVerifiedSnapshot(bucket, storePrefix, receipt, entry);
      const freshnessState = evaluateFreshness(receipt.as_of, entry, schedule, nowMs);
      if (freshnessState.freshness === "stale" && !allowStale) {
        throw new ApiError(
          503,
          "stale",
          "latest verified snapshot is stale; no values returned",
          {
            extra: {
              as_of: receipt.as_of,
              expected_session: freshnessState.expected_session,
              deadline_utc: freshnessState.deadline_utc,
              published_at: receipt.published_at,
            },
          },
        );
      }
      const expected = freshnessState.expected_session ?? verified.payload.expected_session;
      const deadline =
        freshnessState.deadline_utc ?? historicalDeadlineIso(schedule, entry, receipt.as_of);

      responseStatus = 200;
      return jsonResponse(
        200,
        formatSnapshotResponse(
          verified.payload,
          receipt,
          freshnessState.freshness,
          expected,
          deadline,
          symbol,
        ),
      );
    }

    if (action === "snapshots" && segments.length === 5) {
      const snapshotId = segments[4];
      if (!isSafeComponent(snapshotId, 220)) {
        throw new ApiError(404, "not_found", "snapshot not found");
      }
      singleParams(parsedQuery, new Set());
      const hasFactor = allowlist.entries.some((e) => e.factor_id === factorId);
      if (!hasFactor) {
        throw new ApiError(404, "not_found", "snapshot not found");
      }
      const bucket = requireBucket(env);
      const indexKey = buildKey(storePrefix, ["snapshot_index", `${snapshotId}.json`]);
      let receipt: SnapshotReceipt;
      try {
        receipt = validateReceipt(await readR2Json(bucket, indexKey));
      } catch (err) {
        if (err instanceof StoreNotFoundError) {
          throw new ApiError(404, "not_found", "snapshot not found");
        }
        throw new ApiError(503, "integrity_error", "snapshot index is corrupt; no data returned");
      }
      if (receipt.snapshot_id !== snapshotId) {
        throw new ApiError(503, "integrity_error", "snapshot index identity mismatch; no data returned");
      }
      if (receipt.factor_id !== factorId) {
        throw new ApiError(404, "not_found", "snapshot not found");
      }
      logPool = receipt.pool;
      const entry = entryMap.get(`${receipt.factor_id}\0${receipt.factor_version}\0${receipt.pool}`);
      if (!entry) {
        throw new ApiError(404, "not_found", "snapshot is not in the publication allowlist");
      }
      const canonical = buildKey(storePrefix, [
        "snapshots", factorId, receipt.factor_version, receipt.pool, `${snapshotId}.json`,
      ]);
      try {
        receipt = await readPublication(bucket, canonical, receipt);
        if (parseUtcMs(receipt.known_at) > nowMs) throw new StoreIntegrityError("unreleased snapshot");
      } catch {
        throw new ApiError(503, "integrity_error", "cannot verify snapshot publication");
      }
      const verified = await readVerifiedSnapshot(bucket, storePrefix, receipt, entry);
      responseStatus = 200;
      return jsonResponse(
        200,
        formatSnapshotResponse(
          verified.payload,
          receipt,
          "historical",
          verified.payload.expected_session,
          historicalDeadlineIso(schedule, entry, receipt.as_of),
        ),
      );
    }

    if (action === "history" && segments.length === 4) {
      const params = singleParams(
        parsedQuery,
        new Set(["version", "pool", "symbol", "start", "end", "known_at", "limit", "offset"]),
      );
      const version = requireNonEmptyParam(params, "version");
      const pool = requireNonEmptyParam(params, "pool");
      logPool = pool;
      const start = requireNonEmptyParam(params, "start");
      const end = requireNonEmptyParam(params, "end");
      if (!isValidIsoDate(start)) {
        throw new ApiError(422, "invalid_date", "start must be YYYY-MM-DD");
      }
      if (!isValidIsoDate(end)) {
        throw new ApiError(422, "invalid_date", "end must be YYYY-MM-DD");
      }
      if (start > end) {
        throw new ApiError(422, "invalid_date_range", "start must be <= end");
      }
      const startMs = Date.parse(`${start}T00:00:00Z`);
      const endMs = Date.parse(`${end}T00:00:00Z`);
      if ((endMs - startMs) / 86_400_000 > MAX_HISTORY_RANGE_DAYS) {
        throw new ApiError(422, "range_too_large", "history date range exceeds 366 days");
      }
      const symbol = params.get("symbol");
      if (symbol !== undefined && !symbol) {
        throw new ApiError(422, "invalid_parameter", "symbol must be non-empty when provided");
      }
      const knownAtRaw = params.get("known_at");
      let knownAtMs = nowMs;
      if (knownAtRaw !== undefined) {
        try {
          knownAtMs = Math.min(nowMs, parseUtcMs(knownAtRaw));
        } catch {
          throw new ApiError(
            422,
            "invalid_known_at",
            "known_at must be a timezone-qualified UTC timestamp",
          );
        }
      }
      const limit = parseIntParam(params.get("limit"), "limit", DEFAULT_HISTORY_LIMIT, 1, MAX_HISTORY_LIMIT);
      const offset = parseIntParam(params.get("offset"), "offset", 0, 0, MAX_HISTORY_OFFSET);

      const entry = lookupAllowlistEntry(entryMap, factorId, version, pool);
      const bucket = requireBucket(env);

      const keys = await listAllReceiptKeys(bucket, storePrefix, factorId, version, pool);
      const matched: SnapshotReceipt[] = [];
      for (const key of keys) {
        let receipt: SnapshotReceipt;
        try {
          receipt = await readPublication(bucket, key);
        } catch {
          throw new StoreIntegrityError("invalid stored receipt");
        }
        if (
          receipt.factor_id !== factorId ||
          receipt.factor_version !== version ||
          receipt.pool !== pool ||
          key !== buildKey(storePrefix, ["snapshots", factorId, version, pool, `${receipt.snapshot_id}.json`])
        ) {
          throw new StoreIntegrityError("receipt identity does not match storage path");
        }
        if (receipt.as_of < start || receipt.as_of > end) {
          continue;
        }
        if (parseUtcMs(receipt.known_at) > knownAtMs) {
          continue;
        }
        matched.push(receipt);
      }

      matched.sort((a, b) => {
        if (a.as_of !== b.as_of) return a.as_of < b.as_of ? -1 : 1;
        if (a.revision !== b.revision) return a.revision - b.revision;
        return a.published_at < b.published_at ? -1 : a.published_at > b.published_at ? 1 : 0;
      });

      const total = matched.length;
      const page = matched.slice(offset, offset + limit);
      const items: Record<string, unknown>[] = [];
      for (const receipt of page) {
        const verified = await readVerifiedSnapshot(bucket, storePrefix, receipt, entry);
        const item: Record<string, unknown> = {
          snapshot_id: receipt.snapshot_id,
          revision: receipt.revision,
          as_of: receipt.as_of,
          expected_session: verified.payload.expected_session,
          available_at: receipt.available_at,
          published_at: receipt.published_at,
          known_at: receipt.known_at,
          freshness: "historical",
          correction_reason: receipt.correction_reason ?? null,
          coverage: verified.payload.coverage,
        };
        if (symbol !== undefined) {
          const row = rowForSymbol(verified.payload, symbol);
          item.symbol = row.symbol;
          item.value = row.value;
          item.rank_desc = row.rank_desc;
          item.reason = row.reason;
        } else {
          item.rows = verified.payload.rows.map((r) => ({ ...r }));
        }
        items.push(item);
      }

      responseStatus = 200;
      return jsonResponse(200, {
        factor_id: entry.factor_id,
        factor_version: entry.factor_version,
        pool: entry.pool_id,
        market: entry.market,
        symbol: symbol ?? null,
        start,
        end,
        known_at: isoZ(knownAtMs),
        items,
        empty_segment: total === 0,
        pagination: {
          limit,
          offset,
          total,
          has_more: offset + page.length < total,
        },
        research_only: true,
        trade_ready: false,
      });
    }

    throw new ApiError(404, "not_found", "route not found");
  } catch (err) {
    if (err instanceof ApiError) {
      responseStatus = err.status;
      responseCode = err.code;
      return jsonResponse(err.status, errorBody(err.code, err.message, err.extra), err.extraHeaders);
    }
    if (err instanceof StoreIntegrityError || err instanceof FactorContractError) {
      responseStatus = 503;
      responseCode = "integrity_error";
      return jsonResponse(
        503,
        errorBody("integrity_error", "storage verification failed; no data returned"),
      );
    }
    responseStatus = 500;
    responseCode = "internal_error";
    log("error", {
      event: "unhandled_error",
      request_id: requestId,
      method: request.method,
      pathname: safePathname,
      error: err instanceof Error ? err.name : "UnknownError",
    });
    return jsonResponse(500, errorBody("internal_error", "internal server error"));
  } finally {
    const level: "info" | "error" = responseStatus >= 500 ? "error" : "info";
    const record: Record<string, unknown> = {
      event: "request",
      request_id: requestId,
      method: request.method,
      pathname: safePathname,
      status: responseStatus,
      latency_ms: Math.max(0, nowFn() - startedAt),
    };
    if (responseCode) {
      record.code = responseCode;
    }
    if (logFactorId) {
      record.factor_id = logFactorId;
    }
    if (logPool) {
      record.pool = logPool;
    }
    // Strictly omits Authorization, tokens, headers, and raw query strings.
    log(level, record);
  }
}
