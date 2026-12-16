import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeftRight,
  CheckCircle2,
  FileCode2,
  FlaskConical,
  GitCompareArrows,
  Lock,
  ShieldAlert,
  X,
} from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  loadLocalStudiesIndex,
  loadLocalStudyReceipt,
  type LocalBridgeRequestOptions,
  type LocalBridgeResult,
  type LocalStudiesIndex,
  type LocalStudyIndexEntry,
  type LocalStudyReceipt,
} from '@/lib/local-research-bridge';
import { cn } from '@/lib/utils';

export interface LocalStudiesPanelProps {
  attempt?: number;
  hostname?: string;
  loadIndex?: (options?: LocalBridgeRequestOptions) => Promise<LocalBridgeResult<LocalStudiesIndex>>;
  loadReceipt?: (
    studyId: string,
    receiptHash: string,
    options?: LocalBridgeRequestOptions,
  ) => Promise<LocalBridgeResult<LocalStudyReceipt>>;
}

interface WalkForwardFoldRow {
  label: string;
  trainWindow: string | null;
  testWindow: string | null;
  rankIc: number | null;
  icIr: number | null;
  monotonicity: number | null;
  netReturn: number | null;
  sharpe: number | null;
  maxDrawdown: number | null;
}

const KNOWN_METRIC_ORDER = [
  'overall_oos_net_return',
  'overall_oos_gross_return',
  'overall_benchmark_cumulative_return',
  'overall_oos_net_excess_return',
  'overall_oos_sharpe_ratio',
  'overall_oos_max_drawdown',
  'rank_ic',
  'mean_rank_ic',
  'ic_ir',
  'monotonicity',
  'quantile_monotonicity',
  'rank_monotonicity',
  'oos_sessions_count',
  'evaluated_sessions_count',
] as const;

const METRIC_LABELS: Readonly<Record<string, string>> = {
  overall_oos_net_return: 'OOS net return',
  overall_oos_gross_return: 'OOS gross return',
  overall_benchmark_cumulative_return: 'Benchmark return',
  overall_oos_net_excess_return: 'OOS net excess',
  overall_oos_sharpe_ratio: 'OOS Sharpe',
  overall_oos_max_drawdown: 'OOS max drawdown',
  rank_ic: 'Rank IC',
  mean_rank_ic: 'Mean Rank IC',
  ic_ir: 'ICIR',
  monotonicity: 'Monotonicity',
  quantile_monotonicity: 'Quantile monotonicity',
  rank_monotonicity: 'Rank monotonicity',
  oos_sessions_count: 'OOS sessions',
  evaluated_sessions_count: 'Evaluated sessions',
};

function receiptKey(entry: Pick<LocalStudyIndexEntry, 'study_id' | 'receipt_hash'>): string {
  return `${entry.study_id}:${entry.receipt_hash}`;
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function finiteNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function stringOrNull(value: unknown): string | null {
  return typeof value === 'string' && value.trim().length > 0 ? value.trim() : null;
}

function isPercentMetric(key: string): boolean {
  return /(return|drawdown|excess)/i.test(key) && !/count|sessions/i.test(key);
}

function isCountMetric(key: string): boolean {
  return /(count|sessions)/i.test(key);
}

function formatMetricLabel(key: string): string {
  if (METRIC_LABELS[key]) return METRIC_LABELS[key];
  return key.replace(/_/g, ' ').replace(/^\w/, ch => ch.toUpperCase());
}

export function formatStudyMetric(key: string, value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  if (isCountMetric(key)) return Math.round(value).toLocaleString('en-US');
  if (isPercentMetric(key)) {
    const pct = value * 100;
    return `${pct > 0 ? '+' : ''}${pct.toFixed(2)}%`;
  }
  if (/sharpe/i.test(key)) return value.toFixed(2);
  return value.toFixed(4);
}

export function formatStudyMetricDelta(key: string, delta: number | null): string {
  if (delta === null || !Number.isFinite(delta)) return '—';
  if (Math.abs(delta) < 1e-12) return '0';
  const sign = delta > 0 ? '+' : '';
  if (isCountMetric(key)) return `${sign}${Math.round(delta).toLocaleString('en-US')}`;
  if (isPercentMetric(key)) return `${sign}${(delta * 100).toFixed(2)} pp`;
  if (/sharpe/i.test(key)) return `${sign}${delta.toFixed(2)}`;
  return `${sign}${delta.toFixed(4)}`;
}

function verdictVariant(verdict: string): 'positive' | 'warning' | 'negative' | 'muted' {
  const normalized = verdict.toLowerCase();
  if (normalized === 'ready' || normalized === 'supported' || normalized === 'pass' || normalized === 'passed') {
    return 'positive';
  }
  if (normalized === 'blocked' || normalized === 'refuted' || normalized === 'failed' || normalized === 'rejected') {
    return 'negative';
  }
  if (normalized === 'challenged' || normalized === 'partial' || normalized === 'warning') {
    return 'warning';
  }
  return 'muted';
}

export function extractReceiptMetrics(
  entry: LocalStudyIndexEntry,
  receipt: LocalStudyReceipt | null,
): Record<string, number> {
  const metrics: Record<string, number> = { ...entry.summary_metrics };
  if (!receipt) return metrics;
  if (isPlainRecord(receipt.summary_metrics)) {
    for (const [k, v] of Object.entries(receipt.summary_metrics)) {
      const n = finiteNumber(v);
      if (n !== null) metrics[k] = n;
    }
  }
  for (const key of KNOWN_METRIC_ORDER) {
    const n = finiteNumber(receipt[key]);
    if (n !== null) metrics[key] = n;
  }
  return metrics;
}

function extractWalkForwardFolds(receipt: LocalStudyReceipt | null): WalkForwardFoldRow[] {
  if (!receipt) return [];
  const exp = isPlainRecord(receipt.experiment_receipt) ? receipt.experiment_receipt : null;
  const rawFolds = Array.isArray(receipt.folds)
    ? receipt.folds
    : Array.isArray(receipt.walk_forward_folds)
      ? receipt.walk_forward_folds
      : Array.isArray(exp?.folds)
        ? exp.folds
        : [];
  const rows: WalkForwardFoldRow[] = [];
  rawFolds.forEach((item, index) => {
    if (!isPlainRecord(item)) return;
    const label = stringOrNull(item.fold_id)
      ?? (finiteNumber(item.fold) !== null ? `Fold ${item.fold}` : `Fold ${index + 1}`);
    const trainStart = stringOrNull(item.train_start);
    const trainEnd = stringOrNull(item.train_end);
    const testStart = stringOrNull(item.test_start);
    const testEnd = stringOrNull(item.test_end);
    rows.push({
      label,
      trainWindow: trainStart && trainEnd ? `${trainStart} → ${trainEnd}` : trainEnd ?? trainStart,
      testWindow: testStart && testEnd ? `${testStart} → ${testEnd}` : testEnd ?? testStart,
      rankIc: finiteNumber(item.rank_ic) ?? finiteNumber(item.mean_rank_ic),
      icIr: finiteNumber(item.ic_ir) ?? finiteNumber(item.icir),
      monotonicity: finiteNumber(item.monotonicity) ?? finiteNumber(item.quantile_monotonicity) ?? finiteNumber(item.rank_monotonicity),
      netReturn: finiteNumber(item.oos_net_return) ?? finiteNumber(item.net_return) ?? finiteNumber(item.cumulative_return),
      sharpe: finiteNumber(item.sharpe_ratio) ?? finiteNumber(item.oos_sharpe_ratio),
      maxDrawdown: finiteNumber(item.max_drawdown) ?? finiteNumber(item.oos_max_drawdown),
    });
  });
  return rows;
}

function extractFeatureImportance(receipt: LocalStudyReceipt | null): Array<[string, number]> {
  if (!receipt || !isPlainRecord(receipt.feature_importance)) return [];
  return Object.entries(receipt.feature_importance)
    .filter((entry): entry is [string, number] => finiteNumber(entry[1]) !== null)
    .sort((a, b) => b[1] - a[1]);
}

function extractExperimentSnapshot(entry: LocalStudyIndexEntry, receipt: LocalStudyReceipt | null) {
  const exp = receipt && isPlainRecord(receipt.experiment_receipt) ? receipt.experiment_receipt : null;
  const market = stringOrNull(receipt?.market) ?? stringOrNull(exp?.market) ?? entry.market ?? '—';
  const poolId = stringOrNull(receipt?.pool_id) ?? stringOrNull(exp?.pool_id) ?? '—';
  const benchmark = stringOrNull(receipt?.benchmark) ?? stringOrNull(exp?.benchmark) ?? '—';
  const cutoff = entry.cutoff ?? stringOrNull(exp?.as_of_cutoff) ?? stringOrNull(exp?.test_end) ?? '—';
  const verdict = stringOrNull(receipt?.verdict) ?? stringOrNull(receipt?.status) ?? entry.verdict;
  const pitCertified = typeof receipt?.pit_certified === 'boolean' ? (receipt.pit_certified ? 'Certified' : 'Not certified') : '—';
  const costBps = finiteNumber(exp?.cost_bps);
  const slippageBps = finiteNumber(exp?.slippage_bps);
  const topK = finiteNumber(exp?.top_k);
  const trainStart = stringOrNull(exp?.train_start);
  const trainEnd = stringOrNull(exp?.train_end);
  const testStart = stringOrNull(exp?.test_start);
  const testEnd = stringOrNull(exp?.test_end);
  const features = Array.isArray(exp?.features) ? exp.features.filter((f): f is string => typeof f === 'string') : [];
  const symbols = Array.isArray(receipt?.symbols)
    ? receipt.symbols.filter((s): s is string => typeof s === 'string')
    : Array.isArray(exp?.symbols)
      ? exp.symbols.filter((s): s is string => typeof s === 'string')
      : [];
  const blocked = Array.isArray(receipt?.blocked_reasons)
    ? receipt.blocked_reasons.filter((b): b is string => typeof b === 'string')
    : entry.blocked_reasons;

  return {
    studyId: entry.study_id,
    templateId: entry.template_id,
    market: market.toUpperCase(),
    poolId,
    benchmark,
    cutoff,
    verdict,
    pitCertified,
    costBps: costBps !== null ? `${costBps} bps` : '—',
    slippageBps: slippageBps !== null ? `${slippageBps} bps` : '—',
    topK: topK !== null ? String(topK) : '—',
    trainWindow: trainStart && trainEnd ? `${trainStart} → ${trainEnd}` : '—',
    testWindow: testStart && testEnd ? `${testStart} → ${testEnd}` : '—',
    features: features.length ? features.join(', ') : '—',
    symbolsCount: symbols.length ? `${symbols.length} (${symbols.slice(0, 4).join(', ')}${symbols.length > 4 ? '…' : ''})` : '—',
    blockedReasons: blocked.length ? blocked.join(', ') : 'None',
  };
}

function orderedMetricKeys(metrics: Record<string, number>): string[] {
  const keys = Object.keys(metrics);
  const known = KNOWN_METRIC_ORDER.filter(key => key in metrics);
  const extra = keys.filter(key => !KNOWN_METRIC_ORDER.includes(key as (typeof KNOWN_METRIC_ORDER)[number])).sort();
  return [...known, ...extra];
}

export function LocalStudiesPanel({
  attempt = 0,
  hostname,
  loadIndex = loadLocalStudiesIndex,
  loadReceipt = loadLocalStudyReceipt,
}: LocalStudiesPanelProps) {
  const [indexResult, setIndexResult] = useState<LocalBridgeResult<LocalStudiesIndex> | null>(null);
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [compareKeys, setCompareKeys] = useState<string[]>([]);
  const [receiptCache, setReceiptCache] = useState<Record<string, LocalStudyReceipt>>({});
  const [loadingKeys, setLoadingKeys] = useState<Record<string, boolean>>({});
  const [receiptErrors, setReceiptErrors] = useState<Record<string, string>>({});
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setIndexResult(null);
    void loadIndex({ signal: controller.signal, hostname }).then(result => {
      if (!controller.signal.aborted && mountedRef.current) {
        setIndexResult(result);
      }
    });
    return () => controller.abort();
  }, [attempt, hostname, loadIndex]);

  const studies = useMemo(
    () => (indexResult?.mode === 'local' && indexResult.available ? indexResult.data.studies : []),
    [indexResult],
  );

  const entriesByKey = useMemo(() => {
    const map = new Map<string, LocalStudyIndexEntry>();
    for (const item of studies) map.set(receiptKey(item), item);
    return map;
  }, [studies]);

  const ensureReceiptLoaded = useCallback(
    (entry: LocalStudyIndexEntry) => {
      const key = receiptKey(entry);
      if (receiptCache[key] || loadingKeys[key]) return;
      setLoadingKeys(prev => ({ ...prev, [key]: true }));
      setReceiptErrors(prev => {
        if (!(key in prev)) return prev;
        const next = { ...prev };
        delete next[key];
        return next;
      });
      void loadReceipt(entry.study_id, entry.receipt_hash, { hostname }).then(result => {
        if (!mountedRef.current) return;
        setLoadingKeys(prev => ({ ...prev, [key]: false }));
        if (result.mode === 'local' && result.available) {
          setReceiptCache(prev => ({ ...prev, [key]: result.data }));
        } else if (result.mode === 'local') {
          setReceiptErrors(prev => ({ ...prev, [key]: result.error }));
        }
      });
    },
    [hostname, loadReceipt, loadingKeys, receiptCache],
  );

  const handleSelectInspect = (entry: LocalStudyIndexEntry) => {
    const key = receiptKey(entry);
    setSelectedKey(prev => (prev === key ? null : key));
    ensureReceiptLoaded(entry);
  };

  const handleToggleCompare = (entry: LocalStudyIndexEntry) => {
    const key = receiptKey(entry);
    ensureReceiptLoaded(entry);
    setCompareKeys(prev => {
      if (prev.includes(key)) return prev.filter(item => item !== key);
      if (prev.length >= 2) return [prev[0], key];
      return [...prev, key];
    });
  };

  const activeEntry = selectedKey ? entriesByKey.get(selectedKey) ?? null : null;
  const activeReceipt = selectedKey ? receiptCache[selectedKey] ?? null : null;
  const activeLoading = selectedKey ? Boolean(loadingKeys[selectedKey]) : false;
  const activeError = selectedKey ? receiptErrors[selectedKey] ?? null : null;

  const compareEntries = useMemo(() => {
    if (compareKeys.length !== 2) return null;
    const left = entriesByKey.get(compareKeys[0]);
    const right = entriesByKey.get(compareKeys[1]);
    if (!left || !right) return null;
    return [left, right] as const;
  }, [compareKeys, entriesByKey]);

  const diffRows = useMemo(() => {
    if (!compareEntries) return null;
    const [entryA, entryB] = compareEntries;
    const receiptA = receiptCache[receiptKey(entryA)] ?? null;
    const receiptB = receiptCache[receiptKey(entryB)] ?? null;
    const snapA = extractExperimentSnapshot(entryA, receiptA);
    const snapB = extractExperimentSnapshot(entryB, receiptB);
    const params: Array<{ label: string; a: string; b: string; changed: boolean }> = [
      { label: 'Study ID', a: snapA.studyId, b: snapB.studyId, changed: snapA.studyId !== snapB.studyId },
      { label: 'Template', a: snapA.templateId, b: snapB.templateId, changed: snapA.templateId !== snapB.templateId },
      { label: 'Market', a: snapA.market, b: snapB.market, changed: snapA.market !== snapB.market },
      { label: 'Pool', a: snapA.poolId, b: snapB.poolId, changed: snapA.poolId !== snapB.poolId },
      { label: 'Benchmark', a: snapA.benchmark, b: snapB.benchmark, changed: snapA.benchmark !== snapB.benchmark },
      { label: 'Cutoff', a: snapA.cutoff, b: snapB.cutoff, changed: snapA.cutoff !== snapB.cutoff },
      { label: 'Verdict', a: snapA.verdict, b: snapB.verdict, changed: snapA.verdict !== snapB.verdict },
      { label: 'PIT certification', a: snapA.pitCertified, b: snapB.pitCertified, changed: snapA.pitCertified !== snapB.pitCertified },
      { label: 'Cost / Slippage', a: `${snapA.costBps} / ${snapA.slippageBps}`, b: `${snapB.costBps} / ${snapB.slippageBps}`, changed: snapA.costBps !== snapB.costBps || snapA.slippageBps !== snapB.slippageBps },
      { label: 'Top K', a: snapA.topK, b: snapB.topK, changed: snapA.topK !== snapB.topK },
      { label: 'Train window', a: snapA.trainWindow, b: snapB.trainWindow, changed: snapA.trainWindow !== snapB.trainWindow },
      { label: 'Test window', a: snapA.testWindow, b: snapB.testWindow, changed: snapA.testWindow !== snapB.testWindow },
      { label: 'Features', a: snapA.features, b: snapB.features, changed: snapA.features !== snapB.features },
      { label: 'Symbols', a: snapA.symbolsCount, b: snapB.symbolsCount, changed: snapA.symbolsCount !== snapB.symbolsCount },
      { label: 'Blocked reasons', a: snapA.blockedReasons, b: snapB.blockedReasons, changed: snapA.blockedReasons !== snapB.blockedReasons },
    ];

    const metricsA = extractReceiptMetrics(entryA, receiptA);
    const metricsB = extractReceiptMetrics(entryB, receiptB);
    const unionKeys = orderedMetricKeys({ ...metricsA, ...metricsB });
    const metrics = unionKeys.map(key => {
      const a = key in metricsA ? metricsA[key] : null;
      const b = key in metricsB ? metricsB[key] : null;
      const delta = a !== null && b !== null ? b - a : null;
      return { key, label: formatMetricLabel(key), a, b, delta };
    });

    return { entryA, entryB, params, metrics };
  }, [compareEntries, receiptCache]);

  const activeMetrics = useMemo(
    () => (activeEntry ? extractReceiptMetrics(activeEntry, activeReceipt) : {}),
    [activeEntry, activeReceipt],
  );
  const activeFolds = useMemo(() => extractWalkForwardFolds(activeReceipt), [activeReceipt]);
  const activeFeatureImportance = useMemo(() => extractFeatureImportance(activeReceipt), [activeReceipt]);

  return (
    <section
      className="ae-surface space-y-4 p-4 sm:p-5"
      aria-label="Local CLI studies inspector"
      data-testid="local-studies-panel"
    >
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-border/70 pb-4">
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="ae-section-title flex items-center gap-2 text-base">
              <FlaskConical className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
              <span>Local CLI studies &amp; receipt diff</span>
            </h2>
            <Badge
              variant={indexResult?.mode === 'hosted' ? 'muted' : 'info'}
              data-testid="local-studies-boundary-badge"
            >
              {indexResult?.mode === 'hosted' ? 'Hosted boundary' : 'Local loopback'}
            </Badge>
            {indexResult?.mode === 'local' && indexResult.available && (
              <span className="font-mono text-xs text-muted-foreground">
                {studies.length} verified {studies.length === 1 ? 'receipt' : 'receipts'}
              </span>
            )}
          </div>
          <p className="text-xs leading-5 text-muted-foreground">
            Read-only inspector for local CLI study receipts under{' '}
            <code className="rounded bg-muted px-1 py-0.5 font-mono text-[11px]">artifacts/research_studies/</code>.
            Inspect walk-forward metrics or compare any two receipts side by side. Research only; never trade ready.
          </p>
        </div>

        {compareKeys.length > 0 && (
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <Badge variant="info" data-testid="local-studies-compare-count">
              <GitCompareArrows className="mr-1 h-3 w-3" aria-hidden="true" />
              {compareKeys.length} / 2 selected for diff
            </Badge>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => setCompareKeys([])}
              data-testid="local-studies-clear-compare"
            >
              Clear diff
            </Button>
          </div>
        )}
      </header>

      {!indexResult && (
        <p aria-live="polite" className="py-4 text-xs text-muted-foreground">
          Checking local study receipts…
        </p>
      )}

      {indexResult?.mode === 'hosted' && (
        <div
          data-testid="local-studies-hosted-notice"
          className="rounded-lg border border-border/80 bg-muted/20 p-4 text-xs leading-relaxed text-muted-foreground space-y-1.5"
        >
          <p className="flex items-center gap-1.5 font-semibold text-foreground">
            <Lock className="h-3.5 w-3.5 text-muted-foreground" aria-hidden="true" />
            <span>Local CLI study receipts are not published on hosted Pages</span>
          </p>
          <p>
            Private study receipts, experimental parameters, and walk-forward diagnostics remain strictly confined to{' '}
            <code className="rounded bg-muted px-1 py-0.5 font-mono text-[11px]">localhost</code> loopback storage.
            Zero local bridge network requests are issued from hosted origins.
          </p>
          <p>
            Open the dashboard on localhost to inspect receipts and run side-by-side diffs. Published hypothesis reviews above remain fully readable.
          </p>
        </div>
      )}

      {indexResult?.mode === 'local' && !indexResult.available && (
        <div
          data-testid="local-studies-error"
          className="rounded-lg border border-warning/30 bg-warning/5 p-4 text-xs text-muted-foreground"
        >
          <p className="font-semibold text-foreground">Local studies bridge unavailable</p>
          <p className="mt-1">{indexResult.error}</p>
        </div>
      )}

      {indexResult?.mode === 'local' && indexResult.available && studies.length === 0 && (
        <div data-testid="local-studies-empty" className="ae-empty text-xs">
          No verified local CLI study receipts found under <code className="font-mono">artifacts/research_studies/</code>.
        </div>
      )}

      {indexResult?.mode === 'local' && indexResult.available && studies.length > 0 && (
        <>
          <div className="overflow-x-auto rounded-lg border border-border/70">
            <table className="w-full text-left text-xs tabular-nums" data-testid="local-studies-table">
              <thead className="border-b bg-muted/35 text-[11px] text-muted-foreground">
                <tr>
                  <th className="px-3 py-2.5">Study &amp; template</th>
                  <th className="px-3 py-2.5">Market</th>
                  <th className="px-3 py-2.5">Cutoff</th>
                  <th className="px-3 py-2.5">Verdict</th>
                  <th className="px-3 py-2.5">Key metrics</th>
                  <th className="px-3 py-2.5 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/60">
                {studies.map(entry => {
                  const key = receiptKey(entry);
                  const isSelected = selectedKey === key;
                  const compareIdx = compareKeys.indexOf(key);
                  const metricKeys = orderedMetricKeys(entry.summary_metrics).slice(0, 4);
                  return (
                    <tr
                      key={key}
                      data-testid={`local-study-row-${entry.study_id}-${entry.receipt_hash.slice(0, 8)}`}
                      className={cn(
                        'transition-colors hover:bg-muted/25',
                        isSelected && 'bg-primary/[0.04]',
                      )}
                    >
                      <td className="px-3 py-2.5 align-top">
                        <button
                          type="button"
                          onClick={() => handleSelectInspect(entry)}
                          className="text-left font-mono font-semibold text-foreground underline decoration-primary/30 underline-offset-2 hover:text-primary"
                        >
                          {entry.study_id}
                        </button>
                        {entry.hypothesis_name && (
                          <p className="mt-0.5 max-w-xs truncate text-[11px] text-muted-foreground" title={entry.hypothesis_name}>
                            {entry.hypothesis_name}
                          </p>
                        )}
                        <p className="mt-0.5 font-mono text-[10px] text-muted-foreground">
                          template: {entry.template_id} · #{entry.receipt_hash.slice(0, 10)}
                        </p>
                      </td>
                      <td className="px-3 py-2.5 align-top">
                        <Badge variant="outline" className="font-mono text-[10px] uppercase">
                          {entry.market ? entry.market.toUpperCase() : 'N/A'}
                        </Badge>
                      </td>
                      <td className="px-3 py-2.5 align-top font-mono text-muted-foreground">
                        {entry.cutoff ?? '—'}
                      </td>
                      <td className="px-3 py-2.5 align-top">
                        <Badge variant={verdictVariant(entry.verdict)}>{entry.verdict}</Badge>
                        {entry.blocked_reasons.length > 0 && (
                          <p className="mt-1 text-[10px] text-negative">
                            {entry.blocked_reasons.length} blocker{entry.blocked_reasons.length === 1 ? '' : 's'}
                          </p>
                        )}
                      </td>
                      <td className="px-3 py-2.5 align-top">
                        {metricKeys.length === 0 ? (
                          <span className="text-muted-foreground">No summary metrics</span>
                        ) : (
                          <div className="flex flex-wrap gap-1.5">
                            {metricKeys.map(metricKey => (
                              <span
                                key={metricKey}
                                className="rounded border border-border/70 bg-muted/30 px-1.5 py-0.5 font-mono text-[10px]"
                              >
                                <span className="text-muted-foreground">{formatMetricLabel(metricKey)}: </span>
                                <span className="font-semibold text-foreground">
                                  {formatStudyMetric(metricKey, entry.summary_metrics[metricKey])}
                                </span>
                              </span>
                            ))}
                          </div>
                        )}
                      </td>
                      <td className="px-3 py-2.5 align-top text-right">
                        <div className="inline-flex flex-wrap items-center justify-end gap-1.5">
                          <Button
                            type="button"
                            size="sm"
                            variant={isSelected ? 'default' : 'outline'}
                            className="h-7 px-2.5 text-[11px]"
                            onClick={() => handleSelectInspect(entry)}
                            aria-pressed={isSelected}
                            data-testid={`inspect-study-${entry.study_id}-${entry.receipt_hash.slice(0, 8)}`}
                          >
                            {isSelected ? 'Inspecting' : 'Inspect'}
                          </Button>
                          <Button
                            type="button"
                            size="sm"
                            variant={compareIdx >= 0 ? 'secondary' : 'outline'}
                            className="h-7 px-2.5 text-[11px]"
                            onClick={() => handleToggleCompare(entry)}
                            aria-pressed={compareIdx >= 0}
                            data-testid={`compare-study-${entry.study_id}-${entry.receipt_hash.slice(0, 8)}`}
                          >
                            {compareIdx === 0 ? 'Diff A' : compareIdx === 1 ? 'Diff B' : 'Compare'}
                          </Button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {diffRows && (
            <div
              data-testid="local-studies-diff-panel"
              className="rounded-lg border border-primary/30 bg-card p-4 space-y-4"
            >
              <div className="flex flex-wrap items-start justify-between gap-2 border-b border-border/70 pb-3">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="flex items-center gap-1.5 text-sm font-semibold">
                      <GitCompareArrows className="h-4 w-4 text-primary" aria-hidden="true" />
                      <span>Side-by-side receipt diff</span>
                    </h3>
                    <Badge variant="outline" className="font-mono text-[10px]">
                      A: {diffRows.entryA.study_id} #{diffRows.entryA.receipt_hash.slice(0, 8)}
                    </Badge>
                    <Badge variant="outline" className="font-mono text-[10px]">
                      B: {diffRows.entryB.study_id} #{diffRows.entryB.receipt_hash.slice(0, 8)}
                    </Badge>
                  </div>
                  <p className="mt-1 text-[11px] text-muted-foreground">
                    Deltas compute <span className="font-mono">B − A</span>. Parameter differences are highlighted below.
                  </p>
                </div>
                <div className="flex items-center gap-1.5">
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="h-7 px-2.5 text-[11px]"
                    onClick={() => setCompareKeys(prev => (prev.length === 2 ? [prev[1], prev[0]] : prev))}
                    data-testid="local-studies-swap-diff"
                  >
                    <ArrowLeftRight className="mr-1 h-3 w-3" aria-hidden="true" />
                    Swap A/B
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="h-7 px-2 text-[11px]"
                    onClick={() => setCompareKeys([])}
                    aria-label="Close diff comparison"
                  >
                    <X className="h-3.5 w-3.5" aria-hidden="true" />
                  </Button>
                </div>
              </div>

              {(loadingKeys[receiptKey(diffRows.entryA)] || loadingKeys[receiptKey(diffRows.entryB)]) && (
                <p role="status" className="text-xs text-muted-foreground">
                  Loading full receipts for comparison…
                </p>
              )}

              <div className="grid gap-4 lg:grid-cols-2">
                <div className="overflow-x-auto rounded-lg border border-border/70">
                  <table className="w-full text-left text-xs" data-testid="local-studies-diff-params">
                    <thead className="border-b bg-muted/35 text-[11px] text-muted-foreground">
                      <tr>
                        <th className="px-3 py-2">Parameter / metadata</th>
                        <th className="px-3 py-2">Receipt A</th>
                        <th className="px-3 py-2">Receipt B</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border/60">
                      {diffRows.params.map(row => (
                        <tr
                          key={row.label}
                          data-changed={row.changed ? 'true' : 'false'}
                          className={cn(row.changed && 'bg-warning/[0.06]')}
                        >
                          <th scope="row" className="px-3 py-2 font-medium text-muted-foreground">
                            <span>{row.label}</span>
                            {row.changed && (
                              <span className="ml-1.5 rounded bg-warning/15 px-1 py-0.5 text-[9px] font-semibold uppercase text-warning">
                                diff
                              </span>
                            )}
                          </th>
                          <td className="px-3 py-2 font-mono break-words">{row.a}</td>
                          <td className="px-3 py-2 font-mono break-words">{row.b}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                <div className="overflow-x-auto rounded-lg border border-border/70">
                  <table className="w-full text-left text-xs tabular-nums" data-testid="local-studies-diff-metrics">
                    <thead className="border-b bg-muted/35 text-[11px] text-muted-foreground">
                      <tr>
                        <th className="px-3 py-2">Metric</th>
                        <th className="px-3 py-2 text-right">Receipt A</th>
                        <th className="px-3 py-2 text-right">Receipt B</th>
                        <th className="px-3 py-2 text-right">Delta (B − A)</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border/60">
                      {diffRows.metrics.length === 0 ? (
                        <tr>
                          <td colSpan={4} className="px-3 py-4 text-center text-muted-foreground">
                            No numeric summary metrics recorded on either receipt.
                          </td>
                        </tr>
                      ) : (
                        diffRows.metrics.map(row => (
                          <tr key={row.key}>
                            <th scope="row" className="px-3 py-2 font-medium text-foreground">
                              {row.label}
                            </th>
                            <td className="px-3 py-2 text-right font-mono">
                              {formatStudyMetric(row.key, row.a)}
                            </td>
                            <td className="px-3 py-2 text-right font-mono">
                              {formatStudyMetric(row.key, row.b)}
                            </td>
                            <td
                              className={cn(
                                'px-3 py-2 text-right font-mono font-semibold',
                                row.delta === null || Math.abs(row.delta) < 1e-12
                                  ? 'text-muted-foreground'
                                  : row.delta > 0
                                    ? 'text-positive'
                                    : 'text-negative',
                              )}
                            >
                              {formatStudyMetricDelta(row.key, row.delta)}
                            </td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}

          {activeEntry && (
            <div
              data-testid="local-study-inspector"
              className="rounded-lg border border-border/80 bg-muted/15 p-4 space-y-4"
            >
              <div className="flex flex-wrap items-start justify-between gap-2 border-b border-border/70 pb-3">
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <FileCode2 className="h-4 w-4 text-primary" aria-hidden="true" />
                    <h3 className="font-mono text-sm font-semibold">{activeEntry.study_id}</h3>
                    <Badge variant={verdictVariant(activeEntry.verdict)}>{activeEntry.verdict}</Badge>
                    {activeReceipt && typeof activeReceipt.pit_certified === 'boolean' && (
                      <Badge variant={activeReceipt.pit_certified ? 'positive' : 'warning'}>
                        {activeReceipt.pit_certified ? (
                          <CheckCircle2 className="mr-1 h-3 w-3" aria-hidden="true" />
                        ) : (
                          <ShieldAlert className="mr-1 h-3 w-3" aria-hidden="true" />
                        )}
                        {activeReceipt.pit_certified ? 'PIT certified' : 'PIT not certified'}
                      </Badge>
                    )}
                  </div>
                  {(activeReceipt?.hypothesis_name ?? activeEntry.hypothesis_name) && (
                    <p className="text-xs font-medium text-foreground">
                      {activeReceipt?.hypothesis_name ?? activeEntry.hypothesis_name}
                    </p>
                  )}
                  {activeReceipt?.hypothesis_description && (
                    <p className="text-xs text-muted-foreground leading-relaxed">
                      {activeReceipt.hypothesis_description}
                    </p>
                  )}
                </div>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="h-7 px-2 text-xs"
                  onClick={() => setSelectedKey(null)}
                  aria-label="Close receipt inspector"
                >
                  <X className="h-3.5 w-3.5" aria-hidden="true" />
                </Button>
              </div>

              {activeLoading && (
                <p role="status" className="text-xs text-muted-foreground">
                  Verifying local study receipt…
                </p>
              )}

              {activeError && (
                <p className="rounded-md border border-negative/30 bg-negative/5 p-3 text-xs text-negative">
                  {activeError}
                </p>
              )}

              {activeReceipt && (
                <div className="space-y-4">
                  {/* Blocked reasons & PIT limitations */}
                  {((activeReceipt.blocked_reasons?.length ?? 0) > 0
                    || typeof activeReceipt.event_provenance_error === 'string'
                    || (activeReceipt.pit_limitations?.length ?? 0) > 0) && (
                    <div className="rounded-md border border-warning/35 bg-warning/5 p-3 text-xs space-y-2">
                      {(activeReceipt.blocked_reasons?.length ?? 0) > 0 && (
                        <div>
                          <p className="flex items-center gap-1.5 font-semibold text-negative">
                            <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" />
                            <span>Blocked reasons</span>
                          </p>
                          <div className="mt-1.5 flex flex-wrap gap-1.5">
                            {activeReceipt.blocked_reasons!.map(reason => (
                              <span
                                key={reason}
                                className="rounded border border-negative/30 bg-negative/10 px-2 py-0.5 font-mono text-[11px] text-negative"
                              >
                                {reason}
                              </span>
                            ))}
                          </div>
                        </div>
                      )}
                      {typeof activeReceipt.event_provenance_error === 'string' && (
                        <p className="text-muted-foreground">{activeReceipt.event_provenance_error}</p>
                      )}
                      {(activeReceipt.pit_limitations?.length ?? 0) > 0 && (
                        <div>
                          <p className="font-semibold text-warning">PIT limitations</p>
                          <ul className="mt-1 list-disc pl-4 text-muted-foreground space-y-0.5 font-mono text-[11px]">
                            {activeReceipt.pit_limitations!.map(item => (
                              <li key={item}>{item}</li>
                            ))}
                          </ul>
                        </div>
                      )}
                    </div>
                  )}

                  {/* Metrics Grid */}
                  {orderedMetricKeys(activeMetrics).length > 0 && (
                    <div>
                      <h4 className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                        Evaluation metrics
                      </h4>
                      <dl className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-5">
                        {orderedMetricKeys(activeMetrics).map(key => (
                          <div key={key} className="rounded-md border border-border/70 bg-card p-2.5">
                            <dt className="text-[10px] text-muted-foreground">{formatMetricLabel(key)}</dt>
                            <dd className="mt-1 font-mono text-sm font-semibold tabular-nums">
                              {formatStudyMetric(key, activeMetrics[key])}
                            </dd>
                          </div>
                        ))}
                      </dl>
                    </div>
                  )}

                  {/* Walk-Forward Folds */}
                  {activeFolds.length > 0 && (
                    <div>
                      <h4 className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                        Walk-forward folds ({activeFolds.length})
                      </h4>
                      <div className="overflow-x-auto rounded-md border border-border/70 bg-card">
                        <table className="w-full text-left text-xs tabular-nums" data-testid="local-study-folds-table">
                          <thead className="border-b bg-muted/30 text-[11px] text-muted-foreground">
                            <tr>
                              <th className="px-3 py-2">Fold</th>
                              <th className="px-3 py-2">Train window</th>
                              <th className="px-3 py-2">Test window</th>
                              <th className="px-3 py-2 text-right">Rank IC</th>
                              <th className="px-3 py-2 text-right">ICIR</th>
                              <th className="px-3 py-2 text-right">Monotonicity</th>
                              <th className="px-3 py-2 text-right">OOS return</th>
                              <th className="px-3 py-2 text-right">Sharpe</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-border/60 font-mono">
                            {activeFolds.map(fold => (
                              <tr key={fold.label}>
                                <td className="px-3 py-2 font-sans font-medium">{fold.label}</td>
                                <td className="px-3 py-2 text-muted-foreground">{fold.trainWindow ?? '—'}</td>
                                <td className="px-3 py-2 text-muted-foreground">{fold.testWindow ?? '—'}</td>
                                <td className="px-3 py-2 text-right">{formatStudyMetric('rank_ic', fold.rankIc)}</td>
                                <td className="px-3 py-2 text-right">{formatStudyMetric('ic_ir', fold.icIr)}</td>
                                <td className="px-3 py-2 text-right">{formatStudyMetric('monotonicity', fold.monotonicity)}</td>
                                <td className="px-3 py-2 text-right">{formatStudyMetric('overall_oos_net_return', fold.netReturn)}</td>
                                <td className="px-3 py-2 text-right">{formatStudyMetric('overall_oos_sharpe_ratio', fold.sharpe)}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  )}

                  {/* Feature importance */}
                  {activeFeatureImportance.length > 0 && (
                    <div>
                      <h4 className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                        Feature importance
                      </h4>
                      <div className="grid gap-2 sm:grid-cols-2">
                        {activeFeatureImportance.map(([feat, weight]) => (
                          <div key={feat} className="rounded-md border border-border/70 bg-card p-2.5 text-xs">
                            <div className="flex items-center justify-between gap-2 font-mono">
                              <span className="truncate">{feat}</span>
                              <span className="font-semibold">{(weight * 100).toFixed(1)}%</span>
                            </div>
                            <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-muted">
                              <div
                                className="h-full rounded-full bg-primary"
                                style={{ width: `${Math.max(0, Math.min(100, weight * 100))}%` }}
                              />
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Metadata & Provenance */}
                  <div>
                    <h4 className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                      Receipt metadata &amp; provenance
                    </h4>
                    <dl className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 text-xs">
                      <div className="rounded-md border border-border/70 bg-card p-2.5">
                        <dt className="text-[10px] text-muted-foreground">Pool / Benchmark</dt>
                        <dd className="mt-1 break-all font-mono">
                          {activeReceipt.pool_id ?? '—'} · {activeReceipt.benchmark ?? '—'}
                        </dd>
                      </div>
                      <div className="rounded-md border border-border/70 bg-card p-2.5">
                        <dt className="text-[10px] text-muted-foreground">Cutoff / Generated</dt>
                        <dd className="mt-1 font-mono">
                          {activeEntry.cutoff ?? '—'}
                          {activeReceipt.generated_at_utc ? ` · ${activeReceipt.generated_at_utc.slice(0, 10)}` : ''}
                        </dd>
                      </div>
                      <div className="rounded-md border border-border/70 bg-card p-2.5">
                        <dt className="text-[10px] text-muted-foreground">Receipt hash</dt>
                        <dd className="mt-1 break-all font-mono text-[11px]">
                          {(activeReceipt.study_hash ?? activeEntry.receipt_hash).slice(0, 16)}
                        </dd>
                      </div>
                      <div className="rounded-md border border-border/70 bg-card p-2.5">
                        <dt className="text-[10px] text-muted-foreground">Git commit</dt>
                        <dd className="mt-1 break-all font-mono text-[11px]">
                          {activeReceipt.git_commit ? activeReceipt.git_commit.slice(0, 12) : '—'}
                        </dd>
                      </div>
                    </dl>
                  </div>
                </div>
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}
