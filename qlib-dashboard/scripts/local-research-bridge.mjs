// Strictly localhost-only, read-only local research bridge for Vite dev/preview.
// Reads local CLI study receipts, governed model-data readiness diagnostics, and
// sanitized SHA256-verified Racetrack rebalance history directly from repo root.
// Never executes Python, never mutates files, never copies private artifacts to
// public/ or dist/, and never sets CORS headers.
import { readdir, realpath } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { isAbsolute, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  MAX_BYTES,
  containedRead,
  isLoopbackAddress,
  manifestFrom,
  verifyLocalEvidence,
} from './racetrack-local.mjs';

const BRIDGE_PREFIX = '/__local_research/';
const LOCAL_HOST_RE = /^(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$/i;
const UNSAFE_URL_RE = /(?:%00|\0|\\|%5c|\.\.|%2e%2e|%2f|\/\/)/i;
const STUDY_ID_RE = /^[a-zA-Z0-9._-]+$/;
const RECEIPT_HASH_RE = /^[a-f0-9]{8,64}$/;
const SHA64_RE = /^[a-f0-9]{64}$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const ZERO_HASH = '0'.repeat(64);

const STUDY_RECEIPT_ROUTE_RE =
  /^\/__local_research\/studies\/([a-zA-Z0-9._-]+)\/([a-f0-9]{8,64})\.json$/;
const REBALANCE_HISTORY_ROUTE_RE =
  /^\/__local_research\/racetrack\/(us|cn)\/versions\/([a-f0-9]{64})\/rebalance-history\/([a-zA-Z0-9._-]+)\.json$/;

const SUMMARY_METRIC_KEYS = [
  'overall_oos_net_return',
  'overall_oos_gross_return',
  'overall_benchmark_cumulative_return',
  'overall_oos_net_excess_return',
  'overall_oos_sharpe_ratio',
  'overall_oos_max_drawdown',
  'rank_ic',
  'mean_rank_ic',
  'ic_ir',
  'oos_sessions_count',
  'evaluated_sessions_count',
];

const FORBIDDEN_ACCOUNT_KEYS = new Set([
  'shares', 'qty', 'lots', 'total_cost', 'cost_basis', 'cash_balance', 'capital',
  'broker', 'brokerage_account', 'account', 'account_id', 'executed_price',
  'execution_fee', 'commission_paid', 'realized_pnl', 'unrealized_pnl', 'pnl',
  'position_size',
]);

class BridgeError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

function isPlainObject(value) {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function assertResearchBoundary(value, label) {
  if (!isPlainObject(value) || value.research_only !== true || value.trade_ready !== false) {
    throw new BridgeError(422, `${label} failed research-only boundary verification`);
  }
}

function assertNoForbiddenAccountKeys(value) {
  if (Array.isArray(value)) {
    for (const item of value) assertNoForbiddenAccountKeys(item);
    return;
  }
  if (isPlainObject(value)) {
    for (const [key, item] of Object.entries(value)) {
      if (FORBIDDEN_ACCOUNT_KEYS.has(key.toLowerCase())) {
        throw new BridgeError(422, 'Personal account fields are forbidden in research evidence');
      }
      assertNoForbiddenAccountKeys(item);
    }
  }
}

function isSameOriginHeader(headerValue, host, requireExactOrigin) {
  if (typeof headerValue !== 'string' || headerValue.length === 0) return false;
  try {
    const parsed = new URL(headerValue);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return false;
    if (parsed.host.toLowerCase() !== host.toLowerCase()) return false;
    if (requireExactOrigin && parsed.origin.toLowerCase() !== headerValue.toLowerCase()) return false;
    return true;
  } catch {
    return false;
  }
}

function isAuthorizedLocalRequest(request) {
  if (!isLoopbackAddress(request.socket?.remoteAddress)) return false;
  const host = typeof request.headers?.host === 'string' ? request.headers.host : '';
  if (!LOCAL_HOST_RE.test(host)) return false;
  const fetchSite = request.headers?.['sec-fetch-site'];
  if (fetchSite !== undefined && fetchSite !== 'same-origin' && fetchSite !== 'none') return false;
  if (request.headers?.origin !== undefined && !isSameOriginHeader(request.headers.origin, host, true)) {
    return false;
  }
  if (request.headers?.referer !== undefined && !isSameOriginHeader(request.headers.referer, host, false)) {
    return false;
  }
  return true;
}

async function resolveContainedDir(parentRealpath, targetPath) {
  const targetReal = await realpath(targetPath);
  const rel = relative(parentRealpath, targetReal);
  if (isAbsolute(rel) || rel.startsWith('..')) {
    throw new BridgeError(403, 'Directory escapes the local research boundary');
  }
  return targetReal;
}

function parseJsonBytes(bytes, label) {
  try {
    return JSON.parse(bytes.toString('utf8'));
  } catch {
    throw new BridgeError(422, `${label} is not valid JSON`);
  }
}

function extractCutoff(receipt) {
  const exp = isPlainObject(receipt.experiment_receipt) ? receipt.experiment_receipt : null;
  const candidates = [
    exp?.as_of_cutoff,
    receipt.as_of_cutoff,
    exp?.test_end,
    exp?.end_date,
  ];
  for (const candidate of candidates) {
    if (typeof candidate === 'string' && candidate.length > 0) return candidate;
  }
  if (Array.isArray(receipt.folds) && receipt.folds.length > 0) {
    const lastFold = receipt.folds[receipt.folds.length - 1];
    if (isPlainObject(lastFold) && typeof lastFold.test_end === 'string' && lastFold.test_end.length > 0) {
      return lastFold.test_end;
    }
  }
  return null;
}

function extractSummaryMetrics(receipt) {
  const metrics = {};
  if (isPlainObject(receipt.summary_metrics)) {
    for (const [key, value] of Object.entries(receipt.summary_metrics)) {
      if (typeof value === 'number' && Number.isFinite(value)) metrics[key] = value;
    }
  }
  for (const key of SUMMARY_METRIC_KEYS) {
    const value = receipt[key];
    if (typeof value === 'number' && Number.isFinite(value)) metrics[key] = value;
  }
  return metrics;
}

function extractVerdict(receipt) {
  if (typeof receipt.verdict === 'string' && receipt.verdict.length > 0) return receipt.verdict;
  if (isPlainObject(receipt.conclusion) && typeof receipt.conclusion.verdict === 'string' && receipt.conclusion.verdict.length > 0) {
    return receipt.conclusion.verdict;
  }
  if (typeof receipt.status === 'string' && receipt.status.length > 0) return receipt.status;
  return 'unknown';
}

function buildStudyIndexEntry(studyDirName, receiptHash, receipt) {
  const exp = isPlainObject(receipt.experiment_receipt) ? receipt.experiment_receipt : null;
  const studyId = typeof receipt.study_id === 'string' && receipt.study_id.length > 0 ? receipt.study_id : studyDirName;
  const templateId =
    typeof receipt.template_id === 'string' && receipt.template_id.length > 0
      ? receipt.template_id
      : studyId;
  const createdAt =
    typeof receipt.generated_at_utc === 'string' && receipt.generated_at_utc.length > 0
      ? receipt.generated_at_utc
      : typeof receipt.created_at === 'string' && receipt.created_at.length > 0
        ? receipt.created_at
        : null;
  const market =
    typeof receipt.market === 'string' && receipt.market.length > 0
      ? receipt.market
      : typeof exp?.market === 'string' && exp.market.length > 0
        ? exp.market
        : null;
  const hypothesisName =
    typeof receipt.hypothesis_name === 'string' && receipt.hypothesis_name.length > 0
      ? receipt.hypothesis_name
      : typeof exp?.hypothesis_name === 'string' && exp.hypothesis_name.length > 0
        ? exp.hypothesis_name
        : null;
  const blockedReasons = Array.isArray(receipt.blocked_reasons)
    ? receipt.blocked_reasons.filter(item => typeof item === 'string')
    : [];

  return {
    study_id: studyId,
    receipt_hash: receiptHash,
    template_id: templateId,
    hypothesis_name: hypothesisName,
    created_at: createdAt,
    market,
    cutoff: extractCutoff(receipt),
    verdict: extractVerdict(receipt),
    blocked_reasons: blockedReasons,
    summary_metrics: extractSummaryMetrics(receipt),
    relative_path: `artifacts/research_studies/${studyDirName}/${receiptHash}.json`,
  };
}

function compareStudyEntries(left, right) {
  const leftTime = left.created_at ? Date.parse(left.created_at) : Number.NEGATIVE_INFINITY;
  const rightTime = right.created_at ? Date.parse(right.created_at) : Number.NEGATIVE_INFINITY;
  const leftFinite = Number.isFinite(leftTime) ? leftTime : Number.NEGATIVE_INFINITY;
  const rightFinite = Number.isFinite(rightTime) ? rightTime : Number.NEGATIVE_INFINITY;
  if (leftFinite !== rightFinite) return rightFinite - leftFinite;
  if (left.created_at !== right.created_at) {
    if (!left.created_at) return 1;
    if (!right.created_at) return -1;
    return right.created_at.localeCompare(left.created_at);
  }
  const byStudy = left.study_id.localeCompare(right.study_id);
  if (byStudy !== 0) return byStudy;
  return left.receipt_hash.localeCompare(right.receipt_hash);
}

async function handleStudiesIndex(repoRootReal) {
  const studiesRootPath = resolve(repoRootReal, 'artifacts/research_studies');
  let studiesBase;
  try {
    studiesBase = await resolveContainedDir(repoRootReal, studiesRootPath);
  } catch (error) {
    if (error.code === 'ENOENT') {
      return JSON.stringify({
        schema_version: '1.0',
        research_only: true,
        trade_ready: false,
        available: true,
        studies: [],
      });
    }
    throw error;
  }

  const studyEntries = [];
  const dirEntries = await readdir(studiesBase, { withFileTypes: true });
  for (const dirEntry of dirEntries) {
    const studyId = dirEntry.name;
    if (studyId === '.' || studyId === '..' || !STUDY_ID_RE.test(studyId)) continue;
    const studyDirPath = resolve(studiesBase, studyId);
    let studyDirReal;
    try {
      studyDirReal = await resolveContainedDir(studiesBase, studyDirPath);
    } catch (error) {
      if (error instanceof BridgeError) throw error;
      continue;
    }
    let files;
    try {
      files = await readdir(studyDirReal, { withFileTypes: true });
    } catch (error) {
      if (error.code === 'ENOTDIR') continue;
      throw error;
    }
    for (const fileEntry of files) {
      if (!fileEntry.name.endsWith('.json')) continue;
      const receiptHash = fileEntry.name.slice(0, -5);
      if (!RECEIPT_HASH_RE.test(receiptHash)) continue;
      const relPath = `${studyId}/${fileEntry.name}`;
      try {
        const raw = await containedRead(studiesBase, relPath, MAX_BYTES);
        const parsed = parseJsonBytes(raw, `Study receipt ${relPath}`);
        assertResearchBoundary(parsed, `Study receipt ${relPath}`);
        assertStudyReceiptIdentity(parsed, studyId, receiptHash);
        assertNoForbiddenAccountKeys(parsed);
        studyEntries.push(buildStudyIndexEntry(studyId, receiptHash, parsed));
      } catch (error) {
        if (error?.code === 'EESCAPE' || (error instanceof BridgeError && error.status === 403)) {
          throw error;
        }
        continue;
      }
    }
  }

  studyEntries.sort(compareStudyEntries);
  return JSON.stringify({
    schema_version: '1.0',
    research_only: true,
    trade_ready: false,
    available: true,
    studies: studyEntries,
  });
}

function assertStudyReceiptIdentity(parsed, studyId, receiptHash) {
  if (typeof parsed.study_id !== 'string' || parsed.study_id !== studyId) {
    throw new BridgeError(422, 'Study receipt study_id mismatch');
  }
  if (
    parsed.study_hash !== undefined &&
    (typeof parsed.study_hash !== 'string' || parsed.study_hash !== receiptHash)
  ) {
    throw new BridgeError(422, 'Study receipt study_hash mismatch');
  }
}

async function handleStudyReceipt(repoRootReal, studyId, receiptHash) {
  if (studyId === '.' || studyId === '..' || !STUDY_ID_RE.test(studyId) || !RECEIPT_HASH_RE.test(receiptHash)) {
    throw new BridgeError(403, 'Invalid study receipt identifier');
  }
  const studiesBase = await resolveContainedDir(repoRootReal, resolve(repoRootReal, 'artifacts/research_studies'));
  const raw = await containedRead(studiesBase, `${studyId}/${receiptHash}.json`, MAX_BYTES);
  const parsed = parseJsonBytes(raw, 'Study receipt');
  assertResearchBoundary(parsed, 'Study receipt');
  assertStudyReceiptIdentity(parsed, studyId, receiptHash);
  assertNoForbiddenAccountKeys(parsed);
  return raw;
}

async function handleDataReadinessSummary(repoRootReal) {
  const bundleBase = await resolveContainedDir(
    repoRootReal,
    resolve(repoRootReal, 'data/research/model_data_bundle_v1'),
  );
  const [readinessBytes, componentsBytes, profilesBytes, sourceReceiptBytes] = await Promise.all([
    containedRead(bundleBase, 'model-data-readiness.json', MAX_BYTES),
    containedRead(bundleBase, 'data-components.json', MAX_BYTES),
    containedRead(bundleBase, 'training-profiles.json', MAX_BYTES),
    containedRead(bundleBase, 'sources/governed-source-receipt.json', MAX_BYTES),
  ]);

  const readiness = parseJsonBytes(readinessBytes, 'model-data-readiness.json');
  const components = parseJsonBytes(componentsBytes, 'data-components.json');
  const trainingProfiles = parseJsonBytes(profilesBytes, 'training-profiles.json');
  const governedSourceReceipt = parseJsonBytes(sourceReceiptBytes, 'sources/governed-source-receipt.json');

  assertResearchBoundary(readiness, 'model-data-readiness.json');
  assertResearchBoundary(governedSourceReceipt, 'sources/governed-source-receipt.json');
  if (!Array.isArray(components)) {
    throw new BridgeError(422, 'data-components.json must be an array');
  }
  if (!Array.isArray(trainingProfiles)) {
    throw new BridgeError(422, 'training-profiles.json must be an array');
  }
  for (const component of components) assertResearchBoundary(component, 'Data component');
  for (const profile of trainingProfiles) assertResearchBoundary(profile, 'Training profile');
  if (!Array.isArray(governedSourceReceipt.sources)) {
    throw new BridgeError(422, 'governed-source-receipt.json sources must be an array');
  }
  for (const source of governedSourceReceipt.sources) {
    assertResearchBoundary(source, 'Governed source receipt item');
  }

  if (!Array.isArray(readiness.source_receipts)) {
    throw new BridgeError(422, 'model-data-readiness.json missing source_receipts');
  }
  const declared = readiness.source_receipts.find(
    item => isPlainObject(item) && item.path === 'sources/governed-source-receipt.json',
  );
  if (!declared || typeof declared.sha256 !== 'string' || !SHA64_RE.test(declared.sha256)) {
    throw new BridgeError(422, 'model-data-readiness.json missing valid governed-source-receipt SHA256');
  }
  const actualSha = createHash('sha256').update(sourceReceiptBytes).digest('hex');
  if (actualSha !== declared.sha256) {
    throw new BridgeError(422, 'Governed source receipt SHA256 mismatch');
  }

  assertNoForbiddenAccountKeys(readiness);
  assertNoForbiddenAccountKeys(components);
  assertNoForbiddenAccountKeys(trainingProfiles);
  assertNoForbiddenAccountKeys(governedSourceReceipt);

  return JSON.stringify({
    schema_version: '1.0',
    research_only: true,
    trade_ready: false,
    bundle_id: typeof readiness.bundle_id === 'string' ? readiness.bundle_id : null,
    built_at: typeof readiness.built_at === 'string' ? readiness.built_at : null,
    evidence_cutoff: typeof readiness.evidence_cutoff === 'string' ? readiness.evidence_cutoff : null,
    readiness,
    components,
    training_profiles: trainingProfiles,
    governed_source_receipt: governedSourceReceipt,
  });
}

function roundTurnover(value) {
  return Math.round(Math.min(1, Math.max(0, value)) * 1e6) / 1e6;
}

function computeOneSidedTurnover(prevWeights, prevCash, nextWeights, nextCash) {
  const symbols = new Set([...Object.keys(prevWeights), ...Object.keys(nextWeights)]);
  let diffSum = Math.abs(nextCash - prevCash);
  for (const symbol of symbols) {
    diffSum += Math.abs((nextWeights[symbol] ?? 0) - (prevWeights[symbol] ?? 0));
  }
  return roundTurnover(0.5 * diffSum);
}

function parseSanitizedRebalanceLedger(rawBytes, ref, runnerId) {
  const lines = rawBytes
    .toString('utf8')
    .split(/\r?\n/)
    .filter(line => line.trim().length > 0);
  if (lines.length !== ref.event_count) {
    throw new BridgeError(422, 'Retained Q evidence event count mismatch');
  }

  let expectedParentHash = ZERO_HASH;
  let lastEventHash = null;
  let prevWeights = {};
  let prevCash = 1.0;
  const snapshots = [];

  for (const line of lines) {
    let event;
    try {
      event = JSON.parse(line);
    } catch {
      throw new BridgeError(422, 'Retained Q evidence contains invalid JSONL event');
    }
    if (!isPlainObject(event)) {
      throw new BridgeError(422, 'Retained Q evidence event must be an object');
    }
    assertNoForbiddenAccountKeys(event);

    if (event.runner_id !== runnerId) {
      throw new BridgeError(422, 'Retained Q evidence runner identity mismatch');
    }
    if (typeof event.parent_hash !== 'string' || event.parent_hash !== expectedParentHash) {
      throw new BridgeError(422, 'Retained Q evidence hash chain mismatch');
    }
    if (typeof event.event_hash !== 'string' || !SHA64_RE.test(event.event_hash)) {
      throw new BridgeError(422, 'Retained Q evidence event hash is invalid');
    }
    if (typeof event.effective_session !== 'string' || !DATE_RE.test(event.effective_session)) {
      throw new BridgeError(422, 'Retained Q evidence effective_session is invalid');
    }
    if (typeof event.cash_weight !== 'number' || !Number.isFinite(event.cash_weight)
        || event.cash_weight < 0 || event.cash_weight > 1) {
      throw new BridgeError(422, 'Retained Q evidence cash_weight is invalid');
    }
    if (!isPlainObject(event.target_weights)) {
      throw new BridgeError(422, 'Retained Q evidence target_weights is invalid');
    }

    const sanitizedWeights = {};
    for (const symbol of Object.keys(event.target_weights).sort()) {
      const weight = event.target_weights[symbol];
      if (typeof weight !== 'number' || !Number.isFinite(weight) || weight < 0 || weight > 1) {
        throw new BridgeError(422, 'Retained Q evidence contains invalid target weight');
      }
      sanitizedWeights[symbol] = weight;
    }

    const turnover =
      typeof event.turnover === 'number' && Number.isFinite(event.turnover) && event.turnover >= 0 && event.turnover <= 1
        ? roundTurnover(event.turnover)
        : computeOneSidedTurnover(prevWeights, prevCash, sanitizedWeights, event.cash_weight);

    snapshots.push({
      date: event.effective_session,
      weights: sanitizedWeights,
      turnover,
      cash_weight: event.cash_weight,
    });

    expectedParentHash = event.event_hash;
    lastEventHash = event.event_hash;
    prevWeights = sanitizedWeights;
    prevCash = event.cash_weight;
  }

  if (lastEventHash !== ref.tip_hash) {
    throw new BridgeError(422, 'Retained Q evidence tip hash mismatch');
  }

  return snapshots;
}

async function handleRacetrackRebalanceHistory(repoRootReal, market, versionSha, runnerId) {
  if (runnerId === '.' || runnerId === '..' || !STUDY_ID_RE.test(runnerId)) {
    throw new BridgeError(403, 'Invalid runner identifier');
  }
  const projectionRoot = await resolveContainedDir(repoRootReal, resolve(repoRootReal, 'data/racetrack/projections'));
  const marketRoot = await resolveContainedDir(projectionRoot, resolve(projectionRoot, market));
  const manifestBytes = await containedRead(marketRoot, `versions/${versionSha}/manifest.json`, 512 * 1024);
  const manifest = manifestFrom(manifestBytes, market, versionSha);
  const verifiedEvidence = await verifyLocalEvidence(marketRoot, manifest);

  if (!verifiedEvidence.has(runnerId)) {
    throw new BridgeError(404, 'No verified rebalance history available for runner');
  }

  const { ref, raw } = verifiedEvidence.get(runnerId);
  const snapshots = parseSanitizedRebalanceLedger(raw, ref, runnerId);

  return JSON.stringify({
    schema_version: '1.0',
    market,
    version_sha: versionSha,
    runner_id: runnerId,
    rebalance_count: snapshots.length,
    snapshots,
    research_only: true,
    trade_ready: false,
  });
}

export function createLocalResearchBridgeHandler(repoRoot) {
  return async (request, response, next) => {
    const rawUrl = request.url ?? '';
    if (!rawUrl.startsWith(BRIDGE_PREFIX)) return next();

    const isHead = request.method === 'HEAD';
    const reply = (status, body, extraHeaders = {}) => {
      response.removeHeader?.('Access-Control-Allow-Origin');
      response.removeHeader?.('Access-Control-Allow-Credentials');
      response.removeHeader?.('Access-Control-Allow-Methods');
      response.removeHeader?.('Access-Control-Allow-Headers');
      response.writeHead(status, {
        'Content-Type': 'application/json; charset=utf-8',
        'Cache-Control': 'no-store',
        'X-Content-Type-Options': 'nosniff',
        ...extraHeaders,
      });
      response.end(isHead ? undefined : body);
    };

    if (!isAuthorizedLocalRequest(request)) {
      return reply(403, '{"error":"Local operator access required"}');
    }

    if (request.method !== 'GET' && request.method !== 'HEAD') {
      return reply(
        405,
        '{"error":"Read-only local research bridge accepts GET and HEAD only"}',
        { Allow: 'GET, HEAD' },
      );
    }

    if (UNSAFE_URL_RE.test(rawUrl)) {
      return reply(403, '{"error":"Unsafe path rejected"}');
    }

    try {
      const repoRootReal = await realpath(repoRoot);

      if (rawUrl === '/__local_research/studies/index.json') {
        const body = await handleStudiesIndex(repoRootReal);
        return reply(200, body);
      }

      const studyMatch = rawUrl.match(STUDY_RECEIPT_ROUTE_RE);
      if (studyMatch) {
        const [, studyId, receiptHash] = studyMatch;
        const body = await handleStudyReceipt(repoRootReal, studyId, receiptHash);
        return reply(200, body);
      }

      if (rawUrl === '/__local_research/data-readiness/summary.json') {
        const body = await handleDataReadinessSummary(repoRootReal);
        return reply(200, body);
      }

      const rebalanceMatch = rawUrl.match(REBALANCE_HISTORY_ROUTE_RE);
      if (rebalanceMatch) {
        const [, market, versionSha, runnerId] = rebalanceMatch;
        const body = await handleRacetrackRebalanceHistory(repoRootReal, market, versionSha, runnerId);
        return reply(200, body);
      }

      return reply(404, '{"error":"Unknown local research resource"}');
    } catch (error) {
      if (error instanceof BridgeError) {
        return reply(error.status, JSON.stringify({ error: error.message }));
      }
      if (error?.code === 'EESCAPE') {
        return reply(403, '{"error":"Path escapes the local research boundary"}');
      }
      if (error?.code === 'ENOENT') {
        return reply(404, '{"error":"Local research resource not found"}');
      }
      return reply(422, '{"error":"Local research evidence verification failed"}');
    }
  };
}

export function localResearchBridge() {
  const repoRoot = fileURLToPath(new URL('../../', import.meta.url));
  const install = server => {
    server.middlewares.use(createLocalResearchBridgeHandler(repoRoot));
  };
  return {
    name: 'local-research-bridge',
    configureServer: install,
    configurePreviewServer: install,
  };
}
