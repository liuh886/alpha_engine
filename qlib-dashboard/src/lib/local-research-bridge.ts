// Typed, fail-closed frontend client for the strictly-localhost local research bridge.
// Issues ZERO network requests on hosted/non-loopback origins (e.g. GitHub Pages).

const MAX_PAYLOAD_BYTES = 8 * 1024 * 1024;
const STUDY_ID_RE = /^[a-zA-Z0-9._-]+$/;
const RECEIPT_HASH_RE = /^[a-f0-9]{8,64}$/;
const SHA64_RE = /^[a-f0-9]{64}$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

const LOCAL_HOSTNAMES = new Set(['localhost', '127.0.0.1', '[::1]', '::1']);

const FORBIDDEN_ACCOUNT_KEYS = new Set([
  'shares', 'qty', 'lots', 'total_cost', 'cost_basis', 'cash_balance', 'capital',
  'broker', 'brokerage_account', 'account', 'account_id', 'executed_price',
  'execution_fee', 'commission_paid', 'realized_pnl', 'unrealized_pnl', 'pnl',
  'position_size',
]);

export type LocalBridgeMarket = 'us' | 'cn';

export type LocalBridgeResult<T> =
  | { mode: 'hosted'; available: false }
  | { mode: 'local'; available: true; data: T }
  | { mode: 'local'; available: false; error: string; status?: number };

export interface LocalBridgeRequestOptions {
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
  hostname?: string;
}

export interface LocalStudyIndexEntry {
  study_id: string;
  receipt_hash: string;
  template_id: string;
  hypothesis_name: string | null;
  created_at: string | null;
  market: string | null;
  cutoff: string | null;
  verdict: string;
  blocked_reasons: string[];
  summary_metrics: Record<string, number>;
  relative_path: string;
}

export interface LocalStudiesIndex {
  schema_version: string;
  research_only: true;
  trade_ready: false;
  available: true;
  studies: LocalStudyIndexEntry[];
}

export interface LocalStudyReceipt {
  schema_version?: string;
  study_id: string;
  study_hash?: string;
  status: string;
  verdict?: string;
  blocked_reasons?: string[];
  hypothesis_name?: string;
  hypothesis_description?: string;
  market?: string;
  pool_id?: string;
  symbols?: string[];
  benchmark?: string;
  generated_at_utc?: string;
  created_at?: string;
  git_commit?: string;
  pit_certified?: boolean;
  pit_limitations?: string[];
  experiment_receipt?: Record<string, unknown>;
  research_only: true;
  trade_ready: false;
  [key: string]: unknown;
}

export interface ModelDataReadinessMeta {
  built_at: string;
  bundle_id: string;
  evidence_cutoff: string;
  schema_version: string;
  research_only: true;
  trade_ready: false;
  source_receipts: Array<{
    path: string;
    sha256: string;
    source_ids: string[];
  }>;
  summary: {
    component_count: number;
    ready_component_count: number;
    partial_component_count: number;
    blocked_component_count: number;
    ready_training_profiles: string[];
    blocked_training_profiles: string[];
  };
}

export interface ModelDataComponent {
  component_id: string;
  component_kind: string;
  market: string;
  pool_id: string;
  status: string;
  evidence_cutoff: string | null;
  first_date: string | null;
  last_date: string | null;
  expected_symbol_count: number;
  ready_symbol_count: number;
  coverage_ratio: number;
  missing_symbols: string[];
  invalid_symbols: string[];
  quarantined_symbols: string[];
  not_yet_applicable_symbols: string[];
  providers: string[];
  manifest_path?: string;
  manifest_sha256?: string;
  professional_source_ready?: boolean | null;
  details: Record<string, unknown>;
  research_only: true;
  trade_ready: false;
}

export interface TrainingProfileComponentGate {
  component_id: string;
  accepted_statuses: string[];
  allow_not_yet_applicable: boolean;
  applicable_coverage_ratio: number | null;
  coverage_basis: string;
  minimum_coverage_ratio: number;
  gate_status: string;
  gate_reasons: string[];
  observed: ModelDataComponent | null;
}

export interface TrainingProfileReadiness {
  profile_id: string;
  market: string;
  candidate_pool_id: string;
  candidate_count: number;
  references: string[];
  status: string;
  failed_gates: string[];
  required_components: TrainingProfileComponentGate[];
  research_only: true;
  trade_ready: false;
}

export interface GovernedSourceEntry {
  source_id: string;
  source_kind: string;
  market: string;
  pool_id: string;
  evidence_cutoff: string;
  retrieval_method: string;
  artifact_name?: string;
  artifact_digest?: string;
  artifact_size_bytes?: number;
  expires_at?: string | null;
  head_sha?: string;
  workflow_run_id?: number;
  installed_payload?: string;
  training_payload_retrieval?: string;
  durable_git?: Record<string, unknown> | null;
  durable_release?: Record<string, unknown> | null;
  component_manifests?: Array<{ path: string; sha256: string }>;
  research_only: true;
  trade_ready: false;
}

export interface GovernedSourceReceipt {
  schema_version: string;
  repository: string;
  verification_policy?: string;
  sources: GovernedSourceEntry[];
  research_only: true;
  trade_ready: false;
}

export interface LocalDataReadinessSummary {
  schema_version: string;
  research_only: true;
  trade_ready: false;
  bundle_id: string | null;
  built_at: string | null;
  evidence_cutoff: string | null;
  readiness: ModelDataReadinessMeta;
  components: ModelDataComponent[];
  training_profiles: TrainingProfileReadiness[];
  governed_source_receipt: GovernedSourceReceipt;
}

export interface RebalanceSnapshot {
  date: string;
  weights: Record<string, number>;
  turnover: number;
  cash_weight: number;
}

export interface LocalRacetrackRebalanceHistory {
  schema_version: string;
  market: LocalBridgeMarket;
  version_sha: string;
  runner_id: string;
  rebalance_count: number;
  snapshots: RebalanceSnapshot[];
  research_only: true;
  trade_ready: false;
}

function requireCondition(condition: unknown, message: string): asserts condition {
  if (!condition) throw new Error(message);
}

function requireObject(value: unknown, label: string): Record<string, unknown> {
  requireCondition(Boolean(value) && typeof value === 'object' && !Array.isArray(value), `Invalid ${label} object`);
  return value as Record<string, unknown>;
}

function requireNonEmptyString(value: unknown, label: string): string {
  requireCondition(typeof value === 'string' && value.length > 0, `Invalid ${label}`);
  return value;
}

function requireNullableString(value: unknown, label: string): string | null {
  requireCondition(value === null || typeof value === 'string', `Invalid ${label}`);
  return value;
}

function requireStringArray(value: unknown, label: string): string[] {
  requireCondition(
    Array.isArray(value) && value.every((item): item is string => typeof item === 'string'),
    `Invalid ${label}`,
  );
  return value;
}

function requireFiniteNumber(value: unknown, label: string): number {
  requireCondition(typeof value === 'number' && Number.isFinite(value), `Invalid ${label}`);
  return value;
}

function assertResearchBoundary(obj: Record<string, unknown>, label: string): void {
  requireCondition(obj.research_only === true && obj.trade_ready === false, `${label} violates research-only boundary`);
}

function assertNoForbiddenAccountKeys(value: unknown): void {
  if (Array.isArray(value)) {
    for (const item of value) assertNoForbiddenAccountKeys(item);
    return;
  }
  if (value && typeof value === 'object') {
    for (const [key, item] of Object.entries(value as Record<string, unknown>)) {
      requireCondition(
        !FORBIDDEN_ACCOUNT_KEYS.has(key.toLowerCase()),
        'Personal account fields are forbidden in research evidence',
      );
      assertNoForbiddenAccountKeys(item);
    }
  }
}

function isValidIdentifier(value: string): boolean {
  return value !== '.' && value !== '..' && STUDY_ID_RE.test(value);
}

export function isLocalResearchHost(hostname?: string): boolean {
  const raw = hostname ?? (typeof globalThis.location?.hostname === 'string' ? globalThis.location.hostname : '');
  return LOCAL_HOSTNAMES.has(raw.trim().toLowerCase());
}

export function parseLocalStudiesIndex(value: unknown): LocalStudiesIndex {
  const root = requireObject(value, 'studies index');
  assertResearchBoundary(root, 'studies index');
  assertNoForbiddenAccountKeys(root);
  requireNonEmptyString(root.schema_version, 'studies index schema_version');
  requireCondition(root.available === true, 'studies index available flag must be true');
  requireCondition(Array.isArray(root.studies), 'studies index studies list');

  const studies: LocalStudyIndexEntry[] = root.studies.map((rawItem, idx) => {
    const item = requireObject(rawItem, `study entry[${idx}]`);
    const studyId = requireNonEmptyString(item.study_id, `study entry[${idx}].study_id`);
    const receiptHash = requireNonEmptyString(item.receipt_hash, `study entry[${idx}].receipt_hash`);
    requireCondition(isValidIdentifier(studyId), `unsafe study_id at index ${idx}`);
    requireCondition(RECEIPT_HASH_RE.test(receiptHash), `invalid receipt_hash at index ${idx}`);
    const templateId = requireNonEmptyString(item.template_id, `study entry[${idx}].template_id`);
    const hypothesisName = item.hypothesis_name === undefined ? null : requireNullableString(item.hypothesis_name, `study entry[${idx}].hypothesis_name`);
    const createdAt = requireNullableString(item.created_at, `study entry[${idx}].created_at`);
    const market = requireNullableString(item.market, `study entry[${idx}].market`);
    const cutoff = requireNullableString(item.cutoff, `study entry[${idx}].cutoff`);
    const verdict = requireNonEmptyString(item.verdict, `study entry[${idx}].verdict`);
    const blockedReasons = item.blocked_reasons === undefined ? [] : requireStringArray(item.blocked_reasons, `study entry[${idx}].blocked_reasons`);
    const metricsRaw = requireObject(item.summary_metrics, `study entry[${idx}].summary_metrics`);
    const summaryMetrics: Record<string, number> = {};
    for (const [k, v] of Object.entries(metricsRaw)) {
      summaryMetrics[k] = requireFiniteNumber(v, `study entry[${idx}].summary_metrics.${k}`);
    }
    const relativePath = requireNonEmptyString(item.relative_path, `study entry[${idx}].relative_path`);

    return {
      study_id: studyId,
      receipt_hash: receiptHash,
      template_id: templateId,
      hypothesis_name: hypothesisName,
      created_at: createdAt,
      market,
      cutoff,
      verdict,
      blocked_reasons: blockedReasons,
      summary_metrics: summaryMetrics,
      relative_path: relativePath,
    };
  });

  return {
    schema_version: root.schema_version as string,
    research_only: true,
    trade_ready: false,
    available: true,
    studies,
  };
}

export function parseLocalStudyReceipt(
  value: unknown,
  expectedStudyId?: string,
  expectedReceiptHash?: string,
): LocalStudyReceipt {
  const receipt = requireObject(value, 'study receipt');
  assertResearchBoundary(receipt, 'study receipt');
  assertNoForbiddenAccountKeys(receipt);
  const studyId = requireNonEmptyString(receipt.study_id, 'study receipt study_id');
  requireCondition(isValidIdentifier(studyId), 'unsafe study_id in study receipt');
  if (expectedStudyId !== undefined) {
    requireCondition(studyId === expectedStudyId, 'study receipt study_id mismatch');
  }
  if (receipt.study_hash !== undefined) {
    const hash = requireNonEmptyString(receipt.study_hash, 'study receipt study_hash');
    requireCondition(RECEIPT_HASH_RE.test(hash), 'invalid study_hash in study receipt');
    if (expectedReceiptHash !== undefined) {
      requireCondition(hash === expectedReceiptHash, 'study receipt hash mismatch');
    }
  }
  requireCondition(
    typeof receipt.status === 'string' && receipt.status.length > 0
      || typeof receipt.verdict === 'string' && receipt.verdict.length > 0,
    'study receipt must declare status or verdict',
  );
  return receipt as LocalStudyReceipt;
}

function parseModelDataComponent(value: unknown, label: string): ModelDataComponent {
  const comp = requireObject(value, label);
  assertResearchBoundary(comp, label);
  requireNonEmptyString(comp.component_id, `${label}.component_id`);
  requireNonEmptyString(comp.component_kind, `${label}.component_kind`);
  requireNonEmptyString(comp.market, `${label}.market`);
  requireNonEmptyString(comp.pool_id, `${label}.pool_id`);
  requireNonEmptyString(comp.status, `${label}.status`);
  requireFiniteNumber(comp.expected_symbol_count, `${label}.expected_symbol_count`);
  requireFiniteNumber(comp.ready_symbol_count, `${label}.ready_symbol_count`);
  requireFiniteNumber(comp.coverage_ratio, `${label}.coverage_ratio`);
  requireStringArray(comp.missing_symbols, `${label}.missing_symbols`);
  requireStringArray(comp.invalid_symbols, `${label}.invalid_symbols`);
  requireStringArray(comp.quarantined_symbols, `${label}.quarantined_symbols`);
  requireStringArray(comp.not_yet_applicable_symbols, `${label}.not_yet_applicable_symbols`);
  requireStringArray(comp.providers, `${label}.providers`);
  requireObject(comp.details, `${label}.details`);
  return comp as unknown as ModelDataComponent;
}

export function parseLocalDataReadiness(value: unknown): LocalDataReadinessSummary {
  const root = requireObject(value, 'data readiness summary');
  assertResearchBoundary(root, 'data readiness summary');
  assertNoForbiddenAccountKeys(root);
  requireNonEmptyString(root.schema_version, 'data readiness schema_version');

  const readiness = requireObject(root.readiness, 'readiness');
  assertResearchBoundary(readiness, 'readiness');
  requireNonEmptyString(readiness.bundle_id, 'readiness.bundle_id');
  requireNonEmptyString(readiness.built_at, 'readiness.built_at');
  requireNonEmptyString(readiness.evidence_cutoff, 'readiness.evidence_cutoff');
  requireCondition(Array.isArray(readiness.source_receipts), 'readiness.source_receipts');
  const governedRef = readiness.source_receipts.find(
    (item): item is Record<string, unknown> =>
      Boolean(item) && typeof item === 'object' && !Array.isArray(item)
      && (item as Record<string, unknown>).path === 'sources/governed-source-receipt.json',
  );
  requireCondition(
    governedRef !== undefined && typeof governedRef.sha256 === 'string' && SHA64_RE.test(governedRef.sha256),
    'readiness.source_receipts missing valid governed-source-receipt sha256',
  );
  const summary = requireObject(readiness.summary, 'readiness.summary');
  requireFiniteNumber(summary.component_count, 'readiness.summary.component_count');
  requireFiniteNumber(summary.ready_component_count, 'readiness.summary.ready_component_count');
  requireFiniteNumber(summary.partial_component_count, 'readiness.summary.partial_component_count');
  requireFiniteNumber(summary.blocked_component_count, 'readiness.summary.blocked_component_count');
  requireStringArray(summary.ready_training_profiles, 'readiness.summary.ready_training_profiles');
  requireStringArray(summary.blocked_training_profiles, 'readiness.summary.blocked_training_profiles');

  requireCondition(Array.isArray(root.components), 'data readiness components array');
  const components = root.components.map((item, idx) => parseModelDataComponent(item, `components[${idx}]`));

  requireCondition(Array.isArray(root.training_profiles), 'data readiness training_profiles array');
  const trainingProfiles = root.training_profiles.map((rawProfile, idx) => {
    const profile = requireObject(rawProfile, `training_profiles[${idx}]`);
    assertResearchBoundary(profile, `training_profiles[${idx}]`);
    requireNonEmptyString(profile.profile_id, `training_profiles[${idx}].profile_id`);
    requireNonEmptyString(profile.market, `training_profiles[${idx}].market`);
    requireNonEmptyString(profile.candidate_pool_id, `training_profiles[${idx}].candidate_pool_id`);
    requireFiniteNumber(profile.candidate_count, `training_profiles[${idx}].candidate_count`);
    requireStringArray(profile.references, `training_profiles[${idx}].references`);
    requireNonEmptyString(profile.status, `training_profiles[${idx}].status`);
    requireStringArray(profile.failed_gates, `training_profiles[${idx}].failed_gates`);
    requireCondition(Array.isArray(profile.required_components), `training_profiles[${idx}].required_components`);
    for (const [gateIdx, rawGate] of profile.required_components.entries()) {
      const gate = requireObject(rawGate, `training_profiles[${idx}].required_components[${gateIdx}]`);
      requireNonEmptyString(gate.component_id, `gate.component_id`);
      requireNonEmptyString(gate.gate_status, `gate.gate_status`);
      requireStringArray(gate.gate_reasons, `gate.gate_reasons`);
      if (gate.observed !== null && gate.observed !== undefined) {
        parseModelDataComponent(gate.observed, `training_profiles[${idx}].required_components[${gateIdx}].observed`);
      }
    }
    return profile as unknown as TrainingProfileReadiness;
  });

  const governedSourceReceipt = requireObject(root.governed_source_receipt, 'governed_source_receipt');
  assertResearchBoundary(governedSourceReceipt, 'governed_source_receipt');
  requireNonEmptyString(governedSourceReceipt.schema_version, 'governed_source_receipt.schema_version');
  requireNonEmptyString(governedSourceReceipt.repository, 'governed_source_receipt.repository');
  requireCondition(Array.isArray(governedSourceReceipt.sources), 'governed_source_receipt.sources');
  for (const [idx, rawSource] of governedSourceReceipt.sources.entries()) {
    const source = requireObject(rawSource, `governed_source_receipt.sources[${idx}]`);
    assertResearchBoundary(source, `governed_source_receipt.sources[${idx}]`);
    requireNonEmptyString(source.source_id, `source[${idx}].source_id`);
    requireNonEmptyString(source.source_kind, `source[${idx}].source_kind`);
    requireNonEmptyString(source.market, `source[${idx}].market`);
    requireNonEmptyString(source.pool_id, `source[${idx}].pool_id`);
    requireNonEmptyString(source.evidence_cutoff, `source[${idx}].evidence_cutoff`);
  }

  return {
    schema_version: root.schema_version as string,
    research_only: true,
    trade_ready: false,
    bundle_id: root.bundle_id === undefined ? null : requireNullableString(root.bundle_id, 'bundle_id'),
    built_at: root.built_at === undefined ? null : requireNullableString(root.built_at, 'built_at'),
    evidence_cutoff: root.evidence_cutoff === undefined ? null : requireNullableString(root.evidence_cutoff, 'evidence_cutoff'),
    readiness: readiness as unknown as ModelDataReadinessMeta,
    components,
    training_profiles: trainingProfiles,
    governed_source_receipt: governedSourceReceipt as unknown as GovernedSourceReceipt,
  };
}

export function parseLocalRacetrackRebalanceHistory(
  value: unknown,
  expectedMarket?: LocalBridgeMarket,
  expectedVersionSha?: string,
  expectedRunnerId?: string,
): LocalRacetrackRebalanceHistory {
  const root = requireObject(value, 'rebalance history');
  assertResearchBoundary(root, 'rebalance history');
  assertNoForbiddenAccountKeys(root);
  requireNonEmptyString(root.schema_version, 'rebalance history schema_version');

  const market = root.market;
  requireCondition(market === 'us' || market === 'cn', 'Invalid rebalance history market');
  if (expectedMarket !== undefined) {
    requireCondition(market === expectedMarket, 'Rebalance history market mismatch');
  }

  const versionSha = requireNonEmptyString(root.version_sha, 'rebalance history version_sha');
  requireCondition(SHA64_RE.test(versionSha), 'Invalid rebalance history version_sha');
  if (expectedVersionSha !== undefined) {
    requireCondition(versionSha === expectedVersionSha, 'Rebalance history version_sha mismatch');
  }

  const runnerId = requireNonEmptyString(root.runner_id, 'rebalance history runner_id');
  requireCondition(isValidIdentifier(runnerId), 'Invalid rebalance history runner_id');
  if (expectedRunnerId !== undefined) {
    requireCondition(runnerId === expectedRunnerId, 'Rebalance history runner_id mismatch');
  }

  requireCondition(Array.isArray(root.snapshots), 'rebalance history snapshots array');
  const rebalanceCount = requireFiniteNumber(root.rebalance_count, 'rebalance_count');
  requireCondition(
    Number.isInteger(rebalanceCount) && rebalanceCount === root.snapshots.length,
    'rebalance_count must match snapshots length',
  );

  const snapshots: RebalanceSnapshot[] = root.snapshots.map((rawSnap, idx) => {
    const snap = requireObject(rawSnap, `snapshots[${idx}]`);
    const date = requireNonEmptyString(snap.date, `snapshots[${idx}].date`);
    requireCondition(DATE_RE.test(date), `Invalid date in snapshots[${idx}]`);
    const turnover = requireFiniteNumber(snap.turnover, `snapshots[${idx}].turnover`);
    requireCondition(turnover >= 0 && turnover <= 1, `Out-of-range turnover in snapshots[${idx}]`);
    const cashWeight = requireFiniteNumber(snap.cash_weight, `snapshots[${idx}].cash_weight`);
    requireCondition(cashWeight >= 0 && cashWeight <= 1, `Out-of-range cash_weight in snapshots[${idx}]`);
    const weightsRaw = requireObject(snap.weights, `snapshots[${idx}].weights`);
    const weights: Record<string, number> = {};
    for (const [symbol, w] of Object.entries(weightsRaw)) {
      const num = requireFiniteNumber(w, `snapshots[${idx}].weights.${symbol}`);
      requireCondition(num >= 0 && num <= 1, `Out-of-range weight in snapshots[${idx}].weights.${symbol}`);
      weights[symbol] = num;
    }
    return { date, weights, turnover, cash_weight: cashWeight };
  });

  return {
    schema_version: root.schema_version as string,
    market,
    version_sha: versionSha,
    runner_id: runnerId,
    rebalance_count: rebalanceCount,
    snapshots,
    research_only: true,
    trade_ready: false,
  };
}

async function fetchLocalJson<T>(
  url: string,
  parser: (raw: unknown) => T,
  options?: LocalBridgeRequestOptions,
): Promise<LocalBridgeResult<T>> {
  if (!isLocalResearchHost(options?.hostname)) {
    return { mode: 'hosted', available: false };
  }

  const requestFn = options?.fetchImpl ?? globalThis.fetch.bind(globalThis);
  try {
    const response = await requestFn(url, {
      method: 'GET',
      signal: options?.signal,
      cache: 'no-store',
      credentials: 'same-origin',
    });

    if (!response.ok) {
      let message = `Local research bridge returned HTTP ${response.status}`;
      try {
        const errPayload = (await response.json()) as { error?: unknown };
        if (typeof errPayload?.error === 'string' && errPayload.error.length > 0) {
          message = errPayload.error;
        }
      } catch {
        // Keep generic status message if error body is non-JSON.
      }
      return { mode: 'local', available: false, error: message, status: response.status };
    }

    const declaredLength = Number(response.headers.get('content-length'));
    if (Number.isFinite(declaredLength) && declaredLength > MAX_PAYLOAD_BYTES) {
      return { mode: 'local', available: false, error: 'Local research payload exceeds 8 MB limit' };
    }

    const rawText = await response.text();
    if (new TextEncoder().encode(rawText).byteLength > MAX_PAYLOAD_BYTES) {
      return { mode: 'local', available: false, error: 'Local research payload exceeds 8 MB limit' };
    }

    const parsedJson: unknown = JSON.parse(rawText);
    const data = parser(parsedJson);
    return { mode: 'local', available: true, data };
  } catch (error) {
    const message = error instanceof Error ? error.message : 'Local research bridge read failed';
    return { mode: 'local', available: false, error: message };
  }
}

export async function loadLocalStudiesIndex(
  options?: LocalBridgeRequestOptions,
): Promise<LocalBridgeResult<LocalStudiesIndex>> {
  return fetchLocalJson('/__local_research/studies/index.json', parseLocalStudiesIndex, options);
}

export async function loadLocalStudyReceipt(
  studyId: string,
  receiptHash: string,
  options?: LocalBridgeRequestOptions,
): Promise<LocalBridgeResult<LocalStudyReceipt>> {
  if (!isLocalResearchHost(options?.hostname)) {
    return { mode: 'hosted', available: false };
  }
  if (!isValidIdentifier(studyId) || !RECEIPT_HASH_RE.test(receiptHash)) {
    return { mode: 'local', available: false, error: 'Invalid studyId or receiptHash' };
  }
  return fetchLocalJson(
    `/__local_research/studies/${studyId}/${receiptHash}.json`,
    raw => parseLocalStudyReceipt(raw, studyId, receiptHash),
    options,
  );
}

export async function loadLocalDataReadiness(
  options?: LocalBridgeRequestOptions,
): Promise<LocalBridgeResult<LocalDataReadinessSummary>> {
  return fetchLocalJson('/__local_research/data-readiness/summary.json', parseLocalDataReadiness, options);
}

export async function loadLocalRacetrackRebalanceHistory(
  market: LocalBridgeMarket,
  versionSha: string,
  runnerId: string,
  options?: LocalBridgeRequestOptions,
): Promise<LocalBridgeResult<LocalRacetrackRebalanceHistory>> {
  if (!isLocalResearchHost(options?.hostname)) {
    return { mode: 'hosted', available: false };
  }
  if ((market !== 'us' && market !== 'cn') || !SHA64_RE.test(versionSha) || !isValidIdentifier(runnerId)) {
    return { mode: 'local', available: false, error: 'Invalid racetrack rebalance history parameters' };
  }
  return fetchLocalJson(
    `/__local_research/racetrack/${market}/versions/${versionSha}/rebalance-history/${runnerId}.json`,
    raw => parseLocalRacetrackRebalanceHistory(raw, market, versionSha, runnerId),
    options,
  );
}
