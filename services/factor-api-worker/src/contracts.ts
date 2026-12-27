/**
 * Web-Standards-only contracts, strict JSON validation, and canonical SHA-256
 * verification for Alpha Engine Factor Results API v1.
 *
 * Parity target: src/factor_api/contracts.py and src/factor_api/store.py.
 * Zero Node-only imports; runs identically in Cloudflare workerd and Node 22+.
 */

export const API_VERSION = "v1";
export const SNAPSHOT_PAYLOAD_SCHEMA = "factor_result_snapshot_v1";
export const MANIFEST_SCHEMA = "factor_result_manifest_v1";
export const RECEIPT_SCHEMA = "factor_result_receipt_v1";
export const ALLOWLIST_SCHEMA = "factor_publication_allowlist_v1";
export const SCHEDULE_SCHEMA = "factor_market_schedule_v1";
export const POINTER_SCHEMA = "factor_latest_pointer_v1";

export const ID_PATTERN = /^[A-Za-z0-9._-]+$/;
export const SNAPSHOT_ID_PATTERN = /^[A-Za-z0-9._-]{1,220}$/;
export const SHA256_PATTERN = /^[0-9a-f]{64}$/;
export const DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/;

export const MAX_SNAPSHOT_BYTES = 5 * 1024 * 1024; // 5 MiB safety bound per R2 object.

export const ROW_REASONS = new Set([
  "not_listed",
  "suspended",
  "insufficient_history",
  "missing_data",
  "not_applicable",
]);

export const EXCLUDED_FROM_ELIGIBLE = new Set([
  "not_listed",
  "suspended",
  "not_applicable",
]);

export const ENTRY_REQUIRED_FIELDS = [
  "factor_id",
  "factor_version",
  "definition_hash",
  "library_source",
  "library_sha256",
  "market",
  "pool_id",
  "pool_version",
  "pool_spec",
  "research_receipt_path",
  "research_receipt_sha256",
  "evidence_id",
  "evidence_status",
  "unit",
  "audience",
  "data_available_delay_minutes",
  "publication_window_minutes",
  "update_deadline_minutes",
  "min_coverage_ratio",
  "approval_record_path",
  "approval_record_sha256",
] as const;

export const ENTRY_FORBIDDEN_FIELDS = new Set([
  "expression",
  "formula",
  "fields",
  "definition",
  "implementation",
]);

export type MarketCode = "us" | "cn";

export interface AllowlistEntry {
  factor_id: string;
  factor_version: string;
  definition_hash: string;
  library_source: string;
  library_sha256: string;
  market: MarketCode;
  pool_id: string;
  pool_version: string;
  pool_spec: string;
  research_receipt_path: string;
  research_receipt_sha256: string;
  evidence_id: string;
  evidence_status: string;
  unit: string;
  audience: string[];
  data_available_delay_minutes: number;
  publication_window_minutes: number;
  update_deadline_minutes: number;
  min_coverage_ratio: number;
  approval_record_path: string;
  approval_record_sha256: string;
}

export interface AllowlistDocument {
  schema_version: typeof ALLOWLIST_SCHEMA;
  api_version: typeof API_VERSION;
  entries: AllowlistEntry[];
  research_only: true;
  trade_ready: false;
}

export interface FactorRow {
  symbol: string;
  value: number | null;
  rank_desc: number | null;
  reason: string | null;
}

export interface SnapshotCoverage {
  total: number;
  eligible: number;
  valid: number;
  excluded?: Record<string, number>;
}

export interface SnapshotPayload {
  factor_id: string;
  factor_version: string;
  pool: string;
  market: MarketCode;
  as_of: string;
  expected_session: string;
  evidence_status: string;
  evidence_id: string;
  coverage: SnapshotCoverage;
  unit: string;
  rows: FactorRow[];
  research_only: true;
  trade_ready: false;
}

export interface SnapshotReceipt {
  schema_version: typeof RECEIPT_SCHEMA;
  snapshot_id: string;
  factor_id: string;
  factor_version: string;
  pool: string;
  market: MarketCode;
  as_of: string;
  revision: number;
  payload_sha256: string;
  manifest_sha256: string;
  available_at: string;
  computed_at: string;
  published_at: string;
  known_at: string;
  correction_reason?: string | null;
  input_identity_sha256: string;
  assembly_identity_sha256: string;
  research_only: true;
  trade_ready: false;
}

export interface LatestPointer {
  schema_version?: string;
  factor_id: string;
  factor_version: string;
  pool: string;
  snapshot_id: string;
  revision: number;
  as_of: string;
  payload_sha256?: string;
  manifest_sha256?: string;
  generation: number;
  updated_at?: string;
}

export class FactorContractError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "FactorContractError";
  }
}

export function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isSafeComponent(value: string, maxLength = 220): boolean {
  if (!value || value.length > maxLength) {
    return false;
  }
  if (value === "." || value === ".." || value.includes("..")) {
    return false;
  }
  return ID_PATTERN.test(value);
}

export function isValidStorePrefix(prefix: string): boolean {
  const trimmed = prefix.replace(/^\/+|\/+$/g, "");
  if (!trimmed) {
    return false;
  }
  return trimmed.split("/").every((segment) => isSafeComponent(segment, 128));
}

export function normalizeStorePrefix(rawPrefix: string | undefined): string {
  const candidate = (rawPrefix ?? "factor_results/v1").trim().replace(/^\/+|\/+$/g, "");
  if (!isValidStorePrefix(candidate)) {
    throw new FactorContractError("invalid FACTOR_STORE_PREFIX");
  }
  return candidate;
}

export function assertFiniteJson(value: unknown, path = "$"): void {
  if (value === null || typeof value === "string" || typeof value === "boolean") {
    return;
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) {
      throw new FactorContractError(`non-finite number at ${path}`);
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
    for (const [key, item] of Object.entries(value)) {
      assertFiniteJson(item, `${path}.${key}`);
    }
    return;
  }
  throw new FactorContractError(`unsupported JSON type at ${path}`);
}

export function parseStrictJson(text: string): unknown {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new FactorContractError("malformed JSON");
  }
  assertFiniteJson(parsed);
  return parsed;
}

export function decodeUtf8Strict(bytes: Uint8Array): string {
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    throw new FactorContractError("invalid UTF-8 bytes");
  }
}

export function parseStrictJsonBytes(bytes: Uint8Array): unknown {
  return parseStrictJson(decodeUtf8Strict(bytes));
}

export function canonicalJsonValue(value: unknown): unknown {
  if (value === null || typeof value === "string" || typeof value === "boolean") {
    return value;
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) {
      throw new FactorContractError("non-finite JSON number forbidden");
    }
    return value;
  }
  if (Array.isArray(value)) {
    return value.map((item) => canonicalJsonValue(item));
  }
  if (isPlainObject(value)) {
    const out: Record<string, unknown> = {};
    for (const key of Object.keys(value).sort()) {
      out[key] = canonicalJsonValue(value[key]);
    }
    return out;
  }
  throw new FactorContractError("unsupported JSON value");
}

export function canonicalJsonString(value: unknown): string {
  return JSON.stringify(canonicalJsonValue(value));
}

export async function sha256Hex(bytes: Uint8Array | ArrayBuffer): Promise<string> {
  const buffer =
    bytes instanceof Uint8Array
      ? bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength)
      : bytes;
  const digest = await crypto.subtle.digest("SHA-256", buffer as ArrayBuffer);
  const view = new Uint8Array(digest);
  let hex = "";
  for (let i = 0; i < view.length; i += 1) {
    hex += view[i].toString(16).padStart(2, "0");
  }
  return hex;
}

function requireSha(value: unknown, field: string): string {
  const text = typeof value === "string" ? value : "";
  if (!SHA256_PATTERN.test(text)) {
    throw new FactorContractError(`${field} must be 64-char lowercase sha256`);
  }
  return text;
}

function requireNonNegativeInt(value: unknown, field: string, minimum = 0): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < minimum) {
    throw new FactorContractError(`${field} must be an integer >= ${minimum}`);
  }
  return value;
}

function requireNonEmptyString(value: unknown, field: string): string {
  if (typeof value !== "string" || value.trim().length === 0) {
    throw new FactorContractError(`${field} must be a non-empty string`);
  }
  return value.trim();
}

export function validateAllowlist(input: unknown): AllowlistDocument {
  if (!isPlainObject(input) || input.schema_version !== ALLOWLIST_SCHEMA) {
    throw new FactorContractError(`allowlist requires schema_version=${ALLOWLIST_SCHEMA}`);
  }
  if (input.api_version !== API_VERSION) {
    throw new FactorContractError("allowlist api_version must be v1");
  }
  if (input.research_only !== true || input.trade_ready !== false) {
    throw new FactorContractError("allowlist violates research_only/trade_ready boundary");
  }
  if (!Array.isArray(input.entries) || input.entries.length === 0) {
    throw new FactorContractError("allowlist entries are required");
  }

  const seen = new Set<string>();
  const entries: AllowlistEntry[] = [];

  for (let i = 0; i < input.entries.length; i += 1) {
    const raw = input.entries[i];
    if (!isPlainObject(raw)) {
      throw new FactorContractError(`allowlist entry ${i} must be an object`);
    }
    for (const key of Object.keys(raw)) {
      if (ENTRY_FORBIDDEN_FIELDS.has(key)) {
        throw new FactorContractError(`allowlist entry ${i} must reference formulas, not copy them`);
      }
    }
    for (const field of ENTRY_REQUIRED_FIELDS) {
      if (!(field in raw)) {
        throw new FactorContractError(`allowlist entry ${i} missing field: ${field}`);
      }
    }
    const factor_id = requireNonEmptyString(raw.factor_id, `entries[${i}].factor_id`);
    const factor_version = requireNonEmptyString(raw.factor_version, `entries[${i}].factor_version`);
    const pool_id = requireNonEmptyString(raw.pool_id, `entries[${i}].pool_id`);
    if (!isSafeComponent(factor_id) || !isSafeComponent(factor_version) || !isSafeComponent(pool_id)) {
      throw new FactorContractError(`allowlist entry ${i} contains unsafe identity component`);
    }
    const marketRaw = requireNonEmptyString(raw.market, `entries[${i}].market`).toLowerCase();
    if (marketRaw !== "us" && marketRaw !== "cn") {
      throw new FactorContractError(`allowlist entry ${i} unsupported market`);
    }
    const audienceRaw = raw.audience;
    if (
      !Array.isArray(audienceRaw) ||
      audienceRaw.length === 0 ||
      !audienceRaw.every((a) => typeof a === "string" && a.trim().length > 0)
    ) {
      throw new FactorContractError(`allowlist entry ${i} audience must be non-empty strings`);
    }
    const delay = requireNonNegativeInt(
      raw.data_available_delay_minutes,
      `entries[${i}].data_available_delay_minutes`,
      0,
    );
    const windowMinutes = requireNonNegativeInt(
      raw.publication_window_minutes,
      `entries[${i}].publication_window_minutes`,
      1,
    );
    const deadline = requireNonNegativeInt(
      raw.update_deadline_minutes,
      `entries[${i}].update_deadline_minutes`,
      1,
    );
    if (deadline !== delay + windowMinutes) {
      throw new FactorContractError("update_deadline_minutes must equal delay + publication window");
    }
    const ratio = raw.min_coverage_ratio;
    if (typeof ratio !== "number" || !Number.isFinite(ratio) || ratio <= 0 || ratio > 1) {
      throw new FactorContractError("min_coverage_ratio must be in (0, 1]");
    }
    const identityKey = `${factor_id}\0${factor_version}\0${pool_id}`;
    if (seen.has(identityKey)) {
      throw new FactorContractError(`duplicate allowlist identity: ${factor_id}@${factor_version}/${pool_id}`);
    }
    seen.add(identityKey);

    entries.push({
      factor_id,
      factor_version,
      definition_hash: requireSha(raw.definition_hash, `entries[${i}].definition_hash`),
      library_source: requireNonEmptyString(raw.library_source, `entries[${i}].library_source`),
      library_sha256: requireSha(raw.library_sha256, `entries[${i}].library_sha256`),
      market: marketRaw,
      pool_id,
      pool_version: requireSha(raw.pool_version, `entries[${i}].pool_version`),
      pool_spec: requireNonEmptyString(raw.pool_spec, `entries[${i}].pool_spec`),
      research_receipt_path: requireNonEmptyString(
        raw.research_receipt_path,
        `entries[${i}].research_receipt_path`,
      ),
      research_receipt_sha256: requireSha(
        raw.research_receipt_sha256,
        `entries[${i}].research_receipt_sha256`,
      ),
      evidence_id: requireNonEmptyString(raw.evidence_id, `entries[${i}].evidence_id`),
      evidence_status: requireNonEmptyString(raw.evidence_status, `entries[${i}].evidence_status`),
      unit: requireNonEmptyString(raw.unit, `entries[${i}].unit`),
      audience: audienceRaw.map((a) => (a as string).trim()),
      data_available_delay_minutes: delay,
      publication_window_minutes: windowMinutes,
      update_deadline_minutes: deadline,
      min_coverage_ratio: ratio,
      approval_record_path: requireNonEmptyString(
        raw.approval_record_path,
        `entries[${i}].approval_record_path`,
      ),
      approval_record_sha256: requireSha(
        raw.approval_record_sha256,
        `entries[${i}].approval_record_sha256`,
      ),
    });
  }

  return {
    schema_version: ALLOWLIST_SCHEMA,
    api_version: API_VERSION,
    entries,
    research_only: true,
    trade_ready: false,
  };
}

export function buildEntryMap(allowlist: AllowlistDocument): Map<string, AllowlistEntry> {
  const map = new Map<string, AllowlistEntry>();
  for (const entry of allowlist.entries) {
    map.set(`${entry.factor_id}\0${entry.factor_version}\0${entry.pool_id}`, entry);
  }
  return map;
}

export function validatePointer(
  input: unknown,
  factorId: string,
  factorVersion: string,
  poolId: string,
): LatestPointer {
  if (!isPlainObject(input)) {
    throw new FactorContractError("latest pointer is malformed");
  }
  const required = [
    "factor_id",
    "factor_version",
    "pool",
    "snapshot_id",
    "revision",
    "as_of",
    "generation",
  ] as const;
  for (const field of required) {
    if (!(field in input)) {
      throw new FactorContractError(`latest pointer missing ${field}`);
    }
  }
  if (
    input.factor_id !== factorId ||
    input.factor_version !== factorVersion ||
    input.pool !== poolId
  ) {
    throw new FactorContractError("latest pointer identity mismatch");
  }
  const snapshotId = requireNonEmptyString(input.snapshot_id, "pointer.snapshot_id");
  if (!SNAPSHOT_ID_PATTERN.test(snapshotId) || snapshotId.includes("..")) {
    throw new FactorContractError("latest pointer snapshot_id invalid");
  }
  const revision = requireNonNegativeInt(input.revision, "pointer.revision", 1);
  const asOf = requireNonEmptyString(input.as_of, "pointer.as_of");
  if (!DATE_PATTERN.test(asOf)) {
    throw new FactorContractError("latest pointer as_of invalid");
  }
  const generation = requireNonNegativeInt(input.generation, "pointer.generation", 1);

  return {
    schema_version: typeof input.schema_version === "string" ? input.schema_version : undefined,
    factor_id: factorId,
    factor_version: factorVersion,
    pool: poolId,
    snapshot_id: snapshotId,
    revision,
    as_of: asOf,
    payload_sha256: typeof input.payload_sha256 === "string" ? input.payload_sha256 : undefined,
    manifest_sha256: typeof input.manifest_sha256 === "string" ? input.manifest_sha256 : undefined,
    generation,
    updated_at: typeof input.updated_at === "string" ? input.updated_at : undefined,
  };
}

export function validateReceipt(input: unknown): SnapshotReceipt {
  if (!isPlainObject(input) || input.schema_version !== RECEIPT_SCHEMA) {
    throw new FactorContractError(`receipt requires schema_version=${RECEIPT_SCHEMA}`);
  }
  assertFiniteJson(input);
  const required = [
    "snapshot_id",
    "factor_id",
    "factor_version",
    "pool",
    "market",
    "as_of",
    "revision",
    "payload_sha256",
    "manifest_sha256",
    "available_at",
    "computed_at",
    "published_at",
    "known_at",
    "input_identity_sha256",
    "assembly_identity_sha256",
    "research_only",
    "trade_ready",
  ] as const;
  for (const field of required) {
    if (!(field in input)) {
      throw new FactorContractError(`receipt missing field: ${field}`);
    }
  }
  if (input.research_only !== true || input.trade_ready !== false) {
    throw new FactorContractError("receipt violates research_only/trade_ready boundary");
  }
  const snapshotId = requireNonEmptyString(input.snapshot_id, "receipt.snapshot_id");
  if (!SNAPSHOT_ID_PATTERN.test(snapshotId) || snapshotId.includes("..")) {
    throw new FactorContractError("receipt snapshot_id invalid");
  }
  const market = requireNonEmptyString(input.market, "receipt.market");
  if (market !== "us" && market !== "cn") {
    throw new FactorContractError("receipt market invalid");
  }
  const asOf = requireNonEmptyString(input.as_of, "receipt.as_of");
  if (!DATE_PATTERN.test(asOf)) {
    throw new FactorContractError("receipt as_of invalid");
  }
  return {
    schema_version: RECEIPT_SCHEMA,
    snapshot_id: snapshotId,
    factor_id: requireNonEmptyString(input.factor_id, "receipt.factor_id"),
    factor_version: requireNonEmptyString(input.factor_version, "receipt.factor_version"),
    pool: requireNonEmptyString(input.pool, "receipt.pool"),
    market,
    as_of: asOf,
    revision: requireNonNegativeInt(input.revision, "receipt.revision", 1),
    payload_sha256: requireSha(input.payload_sha256, "receipt.payload_sha256"),
    manifest_sha256: requireSha(input.manifest_sha256, "receipt.manifest_sha256"),
    available_at: requireNonEmptyString(input.available_at, "receipt.available_at"),
    computed_at: requireNonEmptyString(input.computed_at, "receipt.computed_at"),
    published_at: requireNonEmptyString(input.published_at, "receipt.published_at"),
    known_at: requireNonEmptyString(input.known_at, "receipt.known_at"),
    correction_reason:
      input.correction_reason === null || typeof input.correction_reason === "string"
        ? input.correction_reason
        : null,
    input_identity_sha256: requireSha(input.input_identity_sha256, "receipt.input_identity_sha256"),
    assembly_identity_sha256: requireSha(
      input.assembly_identity_sha256,
      "receipt.assembly_identity_sha256",
    ),
    research_only: true,
    trade_ready: false,
  };
}

export function validateSnapshotPayload(input: unknown): SnapshotPayload {
  if (!isPlainObject(input)) {
    throw new FactorContractError("snapshot payload must be an object");
  }
  assertFiniteJson(input);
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
  ] as const;
  for (const field of required) {
    if (!(field in input)) {
      throw new FactorContractError(`snapshot payload missing field: ${field}`);
    }
  }
  if (input.research_only !== true || input.trade_ready !== false) {
    throw new FactorContractError("snapshot payload violates research_only/trade_ready boundary");
  }
  const market = requireNonEmptyString(input.market, "payload.market");
  if (market !== "us" && market !== "cn") {
    throw new FactorContractError("snapshot payload market invalid");
  }
  const coverageRaw = input.coverage;
  if (!isPlainObject(coverageRaw)) {
    throw new FactorContractError("snapshot coverage must be an object");
  }
  const total = requireNonNegativeInt(coverageRaw.total, "coverage.total", 1);
  const eligible = requireNonNegativeInt(coverageRaw.eligible, "coverage.eligible", 1);
  const valid = requireNonNegativeInt(coverageRaw.valid, "coverage.valid", 0);
  if (!(valid <= eligible && eligible <= total)) {
    throw new FactorContractError("coverage ordering invalid");
  }
  if (!Array.isArray(input.rows) || input.rows.length !== total) {
    throw new FactorContractError("snapshot rows must cover every pool member exactly once");
  }

  const seenSymbols = new Set<string>();
  const rows: FactorRow[] = [];
  let countedValid = 0;
  let countedEligible = 0;
  const excludedCounts: Record<string, number> = {};

  for (let i = 0; i < input.rows.length; i += 1) {
    const rawRow: unknown = input.rows[i];
    if (!isPlainObject(rawRow)) {
      throw new FactorContractError(`row ${i} must be an object`);
    }
    const keys = Object.keys(rawRow).sort();
    if (
      keys.length !== 4 ||
      keys[0] !== "rank_desc" ||
      keys[1] !== "reason" ||
      keys[2] !== "symbol" ||
      keys[3] !== "value"
    ) {
      throw new FactorContractError(`row ${i} must contain exactly symbol/value/rank_desc/reason`);
    }
    const symbol = requireNonEmptyString(rawRow.symbol, `row[${i}].symbol`);
    if (seenSymbols.has(symbol)) {
      throw new FactorContractError(`row ${i} duplicate symbol`);
    }
    seenSymbols.add(symbol);

    const value = rawRow.value;
    const rankDesc = rawRow.rank_desc;
    const reason = rawRow.reason;

    if (value === null) {
      if (rankDesc !== null) {
        throw new FactorContractError(`row ${i} invalid row must have null rank_desc`);
      }
      if (typeof reason !== "string" || !ROW_REASONS.has(reason)) {
        throw new FactorContractError(`row ${i} invalid row requires a declared reason`);
      }
      excludedCounts[reason] = (excludedCounts[reason] ?? 0) + 1;
      if (!EXCLUDED_FROM_ELIGIBLE.has(reason)) {
        countedEligible += 1;
      }
      rows.push({ symbol, value: null, rank_desc: null, reason });
    } else {
      if (typeof value !== "number" || !Number.isFinite(value)) {
        throw new FactorContractError(`row ${i} value must be a finite number or null`);
      }
      if (reason !== null) {
        throw new FactorContractError(`row ${i} valid row must have null reason`);
      }
      if (typeof rankDesc !== "number" || !Number.isFinite(rankDesc) || rankDesc < 1) {
        throw new FactorContractError(`row ${i} valid row requires rank_desc >= 1`);
      }
      countedValid += 1;
      countedEligible += 1;
      rows.push({ symbol, value, rank_desc: rankDesc, reason: null });
    }
  }

  if (countedValid !== valid || countedEligible !== eligible) {
    throw new FactorContractError("coverage counts do not reconcile with rows");
  }
  let excluded: Record<string, number> | undefined;
  if ("excluded" in coverageRaw && coverageRaw.excluded !== undefined) {
    if (!isPlainObject(coverageRaw.excluded)) {
      throw new FactorContractError("coverage.excluded must be an object");
    }
    const rawExcluded = coverageRaw.excluded;
    const rawExcludedKeys = Object.keys(rawExcluded).sort();
    const countedKeys = Object.keys(excludedCounts).sort();
    if (
      rawExcludedKeys.length !== countedKeys.length ||
      rawExcludedKeys.some((k, idx) => k !== countedKeys[idx] || rawExcluded[k] !== excludedCounts[k])
    ) {
      throw new FactorContractError("coverage excluded counts do not reconcile with rows");
    }
    excluded = { ...excludedCounts };
  }

  return {
    factor_id: requireNonEmptyString(input.factor_id, "payload.factor_id"),
    factor_version: requireNonEmptyString(input.factor_version, "payload.factor_version"),
    pool: requireNonEmptyString(input.pool, "payload.pool"),
    market,
    as_of: requireNonEmptyString(input.as_of, "payload.as_of"),
    expected_session: requireNonEmptyString(input.expected_session, "payload.expected_session"),
    evidence_status: requireNonEmptyString(input.evidence_status, "payload.evidence_status"),
    evidence_id: requireNonEmptyString(input.evidence_id, "payload.evidence_id"),
    coverage: excluded === undefined ? { total, eligible, valid } : { total, eligible, valid, excluded },
    unit: requireNonEmptyString(input.unit, "payload.unit"),
    rows,
    research_only: true,
    trade_ready: false,
  };
}

export function validateManifestIdentity(
  input: unknown,
  entry: AllowlistEntry,
  payloadSha256: string,
  expectedSnapshotId: string,
): Record<string, unknown> {
  if (!isPlainObject(input) || input.schema_version !== MANIFEST_SCHEMA) {
    throw new FactorContractError(`manifest requires schema_version=${MANIFEST_SCHEMA}`);
  }
  assertFiniteJson(input);
  if (input.snapshot_id !== expectedSnapshotId) {
    throw new FactorContractError("manifest snapshot identity mismatch");
  }
  if (input.payload_sha256 !== payloadSha256) {
    throw new FactorContractError("manifest payload digest mismatch");
  }
  if (input.factor_id !== entry.factor_id || input.factor_version !== entry.factor_version) {
    throw new FactorContractError("manifest factor identity mismatch");
  }
  if (input.pool !== entry.pool_id || input.market !== entry.market) {
    throw new FactorContractError("manifest pool/market mismatch");
  }
  const definition = input.definition;
  if (!isPlainObject(definition) || definition.implementation_hash !== entry.definition_hash) {
    throw new FactorContractError("manifest definition hash mismatch");
  }
  const poolDefinition = input.pool_definition;
  if (!isPlainObject(poolDefinition) || poolDefinition.pool_version !== entry.pool_version) {
    throw new FactorContractError("manifest pool version mismatch");
  }
  if (input.research_receipt_sha256 !== entry.research_receipt_sha256) {
    throw new FactorContractError("manifest research receipt mismatch");
  }
  if (input.approval_record_sha256 !== entry.approval_record_sha256) {
    throw new FactorContractError("manifest approval record mismatch");
  }
  if (input.research_only !== true || input.trade_ready !== false) {
    throw new FactorContractError("manifest boundary changed");
  }
  for (const field of ["source", "params", "known_time", "compute_time", "code", "environment"] as const) {
    const val = input[field];
    if (!isPlainObject(val) || Object.keys(val).length === 0) {
      throw new FactorContractError(`manifest ${field} binding is required`);
    }
  }
  return input;
}


/** One binding check shared by the offline publisher and the online reader. */
export function validateSnapshotBindings(
  payloadRaw: unknown,
  manifestRaw: unknown,
  entry: AllowlistEntry,
  receipt: SnapshotReceipt,
) {
  const payload = validateSnapshotPayload(payloadRaw);
  const manifest = validateManifestIdentity(manifestRaw, entry, receipt.payload_sha256, receipt.snapshot_id);
  if (
    payload.factor_id !== receipt.factor_id || receipt.factor_id !== entry.factor_id ||
    payload.factor_version !== receipt.factor_version || receipt.factor_version !== entry.factor_version ||
    payload.pool !== receipt.pool || receipt.pool !== entry.pool_id ||
    payload.market !== receipt.market || receipt.market !== entry.market ||
    payload.as_of !== receipt.as_of || manifest.as_of !== receipt.as_of ||
    manifest.revision !== receipt.revision
  ) {
    throw new FactorContractError("snapshot identity, date or revision differs from receipt");
  }
  if (
    payload.evidence_status !== entry.evidence_status ||
    payload.evidence_id !== entry.evidence_id ||
    payload.unit !== entry.unit
  ) {
    throw new FactorContractError("payload evidence identity differs from allowlist");
  }
  if (payload.coverage.valid / payload.coverage.eligible < entry.min_coverage_ratio ||
      !isPlainObject(manifest.pool_definition) ||
      manifest.pool_definition.symbol_count !== payload.coverage.total) {
    throw new FactorContractError("snapshot coverage fails pool contract");
  }
  return { payload, manifest };
}
