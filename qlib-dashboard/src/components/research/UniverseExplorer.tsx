import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, CheckCircle2, Layers, Search, ShieldAlert, SlidersHorizontal } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { INDICATOR_REGISTRY } from '@/lib/indicators';
import {
  loadLocalDataReadiness,
  type LocalBridgeResult,
  type LocalDataReadinessSummary,
} from '@/lib/local-research-bridge';
import { STALE_AFTER_DAYS, formatDate, formatReturn, staleDays } from '@/lib/metrics';
import { loadSecurityCatalog, type SecurityCatalog, type SecuritySymbol } from '@/lib/security-evidence';
import {
  STOCK_RANKING_PERIODS,
  formatStockRankingPeriod,
  parseStockRankingsProjection,
  rankStockRows,
  stockRankingHref,
  type StockRankingMarket,
  type StockRankingPeriod,
  type StockRankingRow,
  type StockRankingsProjection,
} from '@/lib/stock-rankings';
import { fetchSystemHealth, type LiveSystemHealth } from '@/lib/system-health';
import { cn } from '@/lib/utils';

type SortMode = 'top' | 'bottom' | 'symbol';
type LinkageFilter = 'all' | 'formal' | 'gap';

interface UniverseRow {
  symbol: string;
  name: string;
  instrumentId: string;
  market: StockRankingMarket;
  href: string;
  roles: string[];
  sourceInstruments: string[];
  isCandidate: boolean;
  roleKind: 'candidate' | 'benchmark' | 'reference';
  roleLabel: string;
  formalTraded: boolean;
  formalEventCount: number;
  rankingRow: StockRankingRow | null;
  poolRank: number | null;
  asOf: string | null;
  cutoff: string;
  stale: boolean;
  staleDays: number;
  gapReasons: string[];
}

interface ProfileReadinessRow {
  profileId: string;
  poolId: string;
  status: string;
  blockers: string[];
}

export interface UniverseExplorerProps {
  attempt?: number;
  initialMarket?: StockRankingMarket;
  loadCatalog?: (market: StockRankingMarket) => Promise<SecurityCatalog>;
  loadRankings?: (market: StockRankingMarket) => Promise<StockRankingsProjection>;
  loadHealth?: () => Promise<LiveSystemHealth>;
  loadLocalReadiness?: () => Promise<LocalBridgeResult<LocalDataReadinessSummary>>;
}

const MARKET_META: Readonly<Record<StockRankingMarket, { short: string; label: string; poolId: string }>> = {
  us: { short: 'US 87', label: 'US selected equities', poolId: 'us_selected_equities_v2' },
  cn: { short: 'CN 130', label: 'China A-share selected equities', poolId: 'cn_selected_equities_v3' },
};

const INDICATOR_LABELS: Readonly<Record<string, string>> = {
  instrument_sma_20: 'SMA 20',
  instrument_sma_50: 'SMA 50',
  instrument_sma_200: 'SMA 200',
  instrument_ema_12: 'EMA 12',
  instrument_ema_26: 'EMA 26',
  instrument_rsi_14: 'RSI 14',
  instrument_macd_12_26_9: 'MACD 12/26/9',
  instrument_bollinger_20_2: 'Bollinger 20/2',
  instrument_volume_sma_20: 'Volume SMA 20',
  market_us_vix: 'US VIX',
  market_us_vix_sma_20: 'US VIX SMA 20',
  market_cn_rdi_reserved: 'CN RDI (reserved)',
};

async function defaultLoadRankings(market: StockRankingMarket): Promise<StockRankingsProjection> {
  const base = import.meta.env.BASE_URL.endsWith('/') ? import.meta.env.BASE_URL : `${import.meta.env.BASE_URL}/`;
  const response = await fetch(`${base}data/stock-rankings/${market}.json`, { cache: 'no-cache' });
  if (!response.ok) throw new Error(`Stock rankings unavailable (${response.status}).`);
  return parseStockRankingsProjection(JSON.parse(await response.text()), market);
}

function classifyRole(roles: string[]): {
  isCandidate: boolean;
  roleKind: UniverseRow['roleKind'];
  roleLabel: string;
} {
  if (roles.includes('selected_pool_candidate')) {
    return { isCandidate: true, roleKind: 'candidate', roleLabel: 'Selected pool' };
  }
  if (roles.includes('benchmark')) {
    return { isCandidate: false, roleKind: 'benchmark', roleLabel: 'Benchmark' };
  }
  return { isCandidate: false, roleKind: 'reference', roleLabel: 'Reference' };
}

function signedTone(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value) || value === 0) {
    return 'text-muted-foreground';
  }
  return value > 0 ? 'text-positive' : 'text-negative';
}

function buildGapMap(
  market: StockRankingMarket,
  localReadiness: LocalDataReadinessSummary | null,
  health: LiveSystemHealth | null,
): Map<string, string[]> {
  const map = new Map<string, string[]>();
  const addGap = (symbol: string, reason: string) => {
    const existing = map.get(symbol);
    if (existing) {
      if (!existing.includes(reason)) existing.push(reason);
    } else {
      map.set(symbol, [reason]);
    }
  };

  if (localReadiness) {
    for (const comp of localReadiness.components ?? []) {
      if (String(comp?.market ?? '').toLowerCase() !== market) continue;
      for (const sym of comp.missing_symbols ?? []) addGap(sym, `${comp.component_id}: missing`);
      for (const sym of comp.invalid_symbols ?? []) addGap(sym, `${comp.component_id}: invalid`);
      for (const sym of comp.quarantined_symbols ?? []) addGap(sym, `${comp.component_id}: quarantined`);
    }
    return map;
  }

  for (const comp of health?.health?.model_data?.components ?? []) {
    if (String(comp?.market ?? '').toLowerCase() !== market) continue;
    for (const sym of comp.missing_symbols ?? []) addGap(sym, `${comp.component_id}: missing`);
  }
  return map;
}

function buildMarketProfiles(
  market: StockRankingMarket,
  localReadiness: LocalDataReadinessSummary | null,
  health: LiveSystemHealth | null,
): ProfileReadinessRow[] {
  if (localReadiness) {
    return (localReadiness.training_profiles ?? [])
      .filter((profile) => String(profile?.market ?? '').toLowerCase() === market)
      .map((profile) => ({
        profileId: String(profile.profile_id ?? ''),
        poolId: String(profile.candidate_pool_id ?? ''),
        status: String(profile.status ?? 'unknown'),
        blockers: Array.isArray(profile.failed_gates) ? profile.failed_gates : [],
      }));
  }
  return (health?.health?.model_data?.profiles ?? [])
    .filter((profile) => String(profile?.market ?? '').toLowerCase() === market)
    .map((profile) => ({
      profileId: String(profile.profile_id ?? ''),
      poolId: String(profile.pool_id ?? ''),
      status: String(profile.status ?? 'unknown'),
      blockers: Array.isArray(profile.blockers) ? profile.blockers : [],
    }));
}

function matchesSearch(row: UniverseRow, rawQuery: string): boolean {
  const query = rawQuery.trim().toLowerCase();
  if (!query) return true;
  if (row.symbol.toLowerCase().includes(query)) return true;
  if (row.name.toLowerCase().includes(query)) return true;
  if (row.instrumentId.toLowerCase().includes(query)) return true;
  return row.sourceInstruments.some((alias) => alias.toLowerCase().includes(query));
}

export function UniverseExplorer({
  attempt = 0,
  initialMarket = 'us',
  loadCatalog = loadSecurityCatalog,
  loadRankings = defaultLoadRankings,
  loadHealth = fetchSystemHealth,
  loadLocalReadiness = loadLocalDataReadiness,
}: UniverseExplorerProps) {
  const [market, setMarket] = useState<StockRankingMarket>(initialMarket);
  const [period, setPeriod] = useState<StockRankingPeriod>('1m');
  const [sortMode, setSortMode] = useState<SortMode>('top');
  const [linkageFilter, setLinkageFilter] = useState<LinkageFilter>('all');
  const [includeReferences, setIncludeReferences] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');

  const [catalog, setCatalog] = useState<SecurityCatalog | null>(null);
  const [projection, setProjection] = useState<StockRankingsProjection | null>(null);
  const [loadingMarket, setLoadingMarket] = useState(true);
  const [marketError, setMarketError] = useState<string | null>(null);
  const [rankingsError, setRankingsError] = useState<string | null>(null);

  const [health, setHealth] = useState<LiveSystemHealth | null>(null);
  const [localReadiness, setLocalReadiness] = useState<LocalDataReadinessSummary | null>(null);

  // Load strictly ONE market's catalog + rankings at a time.
  useEffect(() => {
    let active = true;
    setLoadingMarket(true);
    setMarketError(null);
    setRankingsError(null);
    setCatalog(null);
    setProjection(null);

    void Promise.all([
      loadCatalog(market)
        .then((data) => ({ ok: true as const, data }))
        .catch((error: unknown) => ({
          ok: false as const,
          error: error instanceof Error ? error.message : 'Market catalog unavailable.',
        })),
      loadRankings(market)
        .then((data) => ({ ok: true as const, data }))
        .catch((error: unknown) => ({
          ok: false as const,
          error: error instanceof Error ? error.message : 'Stock rankings unavailable.',
        })),
    ]).then(([catalogResult, rankingsResult]) => {
      if (!active) return;
      if (catalogResult.ok) {
        setCatalog(catalogResult.data);
      } else {
        setMarketError(catalogResult.error);
      }
      if (rankingsResult.ok) {
        setProjection(rankingsResult.data);
      } else {
        setRankingsError(rankingsResult.error);
      }
      setLoadingMarket(false);
    });

    return () => {
      active = false;
    };
  }, [market, attempt, loadCatalog, loadRankings]);

  // Load system health + optional localhost readiness overlay (0 network requests on hosted).
  useEffect(() => {
    let active = true;
    void loadHealth().then((value) => {
      if (active) setHealth(value);
    });
    void loadLocalReadiness().then((result) => {
      if (!active) return;
      if (result.mode === 'local' && result.available) {
        setLocalReadiness(result.data);
      } else {
        setLocalReadiness(null);
      }
    });
    return () => {
      active = false;
    };
  }, [attempt, loadHealth, loadLocalReadiness]);

  const gapMap = useMemo(
    () => buildGapMap(market, localReadiness, health),
    [market, localReadiness, health],
  );

  const marketProfiles = useMemo(
    () => buildMarketProfiles(market, localReadiness, health),
    [market, localReadiness, health],
  );

  // Build deterministic rows strictly for the active market.
  const allMarketRows: UniverseRow[] = useMemo(() => {
    if (!catalog) return [];
    const rankingBySymbol = new Map<string, StockRankingRow>();
    const rankBySymbol = new Map<string, number>();

    if (projection) {
      for (const row of projection.rows) {
        rankingBySymbol.set(row.symbol, row);
      }
      const ranked = rankStockRows(projection, period, projection.rows.length);
      for (const item of ranked) {
        if (item.selected.value !== null) {
          rankBySymbol.set(item.symbol, item.rank);
        }
      }
    }

    return catalog.symbols.map((sym: SecuritySymbol) => {
      const { isCandidate, roleKind, roleLabel } = classifyRole(sym.roles);
      const rankingRow = isCandidate ? (rankingBySymbol.get(sym.symbol) ?? null) : null;
      const asOf = rankingRow?.asOf ?? null;
      const cutoff = rankingRow?.cutoff ?? catalog.cutoff;
      const days = asOf ? (staleDays(cutoff, asOf) ?? 0) : 0;
      return {
        symbol: sym.symbol,
        name: sym.name,
        instrumentId: sym.instrument_id,
        market,
        href: stockRankingHref(market, sym.symbol),
        roles: sym.roles,
        sourceInstruments: sym.source_instruments,
        isCandidate,
        roleKind,
        roleLabel,
        formalTraded: sym.roles.includes('formal_traded') || (sym.formal_event_count ?? 0) > 0,
        formalEventCount: sym.formal_event_count ?? 0,
        rankingRow,
        poolRank: isCandidate ? (rankBySymbol.get(sym.symbol) ?? null) : null,
        asOf,
        cutoff,
        stale: Boolean(asOf && days > STALE_AFTER_DAYS),
        staleDays: days,
        gapReasons: gapMap.get(sym.symbol) ?? [],
      };
    });
  }, [catalog, projection, period, market, gapMap]);

  const counts = useMemo(() => {
    const candidates = allMarketRows.filter((row) => row.isCandidate);
    const references = allMarketRows.filter((row) => !row.isCandidate);
    const baseScope = includeReferences ? allMarketRows : candidates;
    const formalCount = baseScope.filter((row) => row.formalTraded).length;
    const gapCount = baseScope.filter((row) => row.gapReasons.length > 0).length;
    return {
      candidates: candidates.length,
      references: references.length,
      formal: formalCount,
      gap: gapCount,
    };
  }, [allMarketRows, includeReferences]);

  // Reset gap filter if user switches to a market with no gaps while not on localhost.
  const showGapFilter = Boolean(localReadiness) || counts.gap > 0;
  const effectiveLinkageFilter: LinkageFilter = linkageFilter === 'gap' && !showGapFilter ? 'all' : linkageFilter;

  const displayedRows = useMemo(() => {
    const base = allMarketRows.filter((row) => {
      if (!includeReferences && !row.isCandidate) return false;
      if (effectiveLinkageFilter === 'formal' && !row.formalTraded) return false;
      if (effectiveLinkageFilter === 'gap' && row.gapReasons.length === 0) return false;
      return matchesSearch(row, searchQuery);
    });

    return [...base].sort((left, right) => {
      if (sortMode === 'symbol') {
        if (left.isCandidate !== right.isCandidate) return left.isCandidate ? -1 : 1;
        return left.symbol.localeCompare(right.symbol);
      }
      // Keep reference rows cleanly separated below ranked candidates when sorting by return.
      if (left.isCandidate !== right.isCandidate) return left.isCandidate ? -1 : 1;
      const leftVal = left.rankingRow?.returns[period]?.value ?? null;
      const rightVal = right.rankingRow?.returns[period]?.value ?? null;
      if (leftVal === null && rightVal === null) return left.symbol.localeCompare(right.symbol);
      if (leftVal === null) return 1;
      if (rightVal === null) return -1;
      if (leftVal !== rightVal) {
        return sortMode === 'top' ? rightVal - leftVal : leftVal - rightVal;
      }
      return left.symbol.localeCompare(right.symbol);
    });
  }, [allMarketRows, includeReferences, effectiveLinkageFilter, searchQuery, sortMode, period]);

  // Governed indicators applicable strictly to this market.
  const governedIndicators = useMemo(() => {
    const instrument = INDICATOR_REGISTRY.filter(
      (entry) => entry.scope === 'instrument' && entry.status === 'governed',
    );
    const marketScoped = INDICATOR_REGISTRY.filter(
      (entry) => entry.scope === 'market' && entry.market === market,
    );
    return { instrument, marketScoped };
  }, [market]);

  const handleMarketSwitch = (nextMarket: StockRankingMarket) => {
    if (nextMarket === market) return;
    setMarket(nextMarket);
    setSearchQuery('');
    setLinkageFilter('all');
  };

  const meta = MARKET_META[market];

  return (
    <section
      aria-label="Selected-pool universe explorer"
      data-testid="universe-explorer"
      data-market={market}
      className="space-y-5"
    >
      <div className="ae-surface p-4 sm:p-5">
        <div className="flex flex-wrap items-start justify-between gap-4 border-b border-border/70 pb-4">
          <div className="min-w-0 space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="ae-section-title flex items-center gap-2">
                <Layers className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
                <span>Universe Explorer · {meta.label}</span>
              </h2>
              <Badge variant="outline" className="font-mono text-[10px]">
                {meta.poolId}
              </Badge>
              {localReadiness && (
                <Badge variant="info" data-testid="universe-local-overlay-badge">
                  Local readiness overlay
                </Badge>
              )}
            </div>
            <p className="text-xs leading-5 text-muted-foreground">
              Full selected-pool coverage with single-market isolation (US and CN are never mixed). Close-to-close price returns only; research only, not trade ready.
            </p>
            {catalog && (
              <p className="text-[11px] text-muted-foreground">
                Catalog cutoff <span className="font-mono font-medium text-foreground">{formatDate(catalog.cutoff)}</span>
                {' · '}
                <span className="tabular-nums">{counts.candidates} selected-pool equities</span>
                {' · '}
                <span className="tabular-nums">{counts.references} governed references</span>
                {catalog.benchmark ? <> · benchmark <span className="font-mono">{catalog.benchmark}</span></> : null}
              </p>
            )}
          </div>

          <div
            role="group"
            aria-label="Select universe market"
            className="flex items-center gap-1.5"
          >
            {(['us', 'cn'] as const).map((candidate) => (
              <button
                key={candidate}
                type="button"
                aria-pressed={market === candidate}
                data-testid={`universe-market-${candidate}`}
                onClick={() => handleMarketSwitch(candidate)}
                className={cn(
                  'min-h-10 rounded-md border px-3.5 text-xs font-semibold transition-colors',
                  market === candidate
                    ? 'border-primary/40 bg-primary text-primary-foreground shadow-sm'
                    : 'border-border bg-card text-muted-foreground hover:text-foreground',
                )}
              >
                {MARKET_META[candidate].short}
              </button>
            ))}
          </div>
        </div>

        {/* Interactive filter & sort toolbar */}
        <div className="mt-4 space-y-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <div className="relative min-w-0 flex-1 basis-56">
              <Search
                className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground"
                aria-hidden="true"
              />
              <input
                type="text"
                value={searchQuery}
                onChange={(event) => setSearchQuery(event.target.value)}
                aria-label="Filter instruments by ticker or name"
                data-testid="universe-search-input"
                placeholder={`Filter ${meta.short} tickers or names…`}
                className="min-h-9 w-full rounded-md border border-input bg-background py-1.5 pl-8 pr-3 text-xs text-foreground placeholder:text-muted-foreground"
              />
            </div>

            <div role="group" aria-label="Return horizon" className="flex flex-wrap items-center gap-1">
              <span className="px-1 text-[10px] font-semibold uppercase tracking-[0.12em] text-muted-foreground">
                Horizon
              </span>
              {STOCK_RANKING_PERIODS.map((candidate) => (
                <button
                  key={candidate}
                  type="button"
                  aria-pressed={period === candidate}
                  data-testid={`universe-horizon-${candidate}`}
                  onClick={() => setPeriod(candidate)}
                  className={cn(
                    'min-h-9 min-w-9 rounded-md border px-2 text-xs font-semibold transition-colors',
                    period === candidate
                      ? 'border-primary/40 bg-primary/10 text-foreground'
                      : 'border-border bg-card text-muted-foreground hover:text-foreground',
                  )}
                >
                  {formatStockRankingPeriod(candidate)}
                </button>
              ))}
            </div>

            <div role="group" aria-label="Sort order" className="flex flex-wrap items-center gap-1">
              <span className="px-1 text-[10px] font-semibold uppercase tracking-[0.12em] text-muted-foreground">
                Sort
              </span>
              {(
                [
                  { id: 'top', label: 'Top' },
                  { id: 'bottom', label: 'Bottom' },
                  { id: 'symbol', label: 'Symbol' },
                ] as const
              ).map((option) => (
                <button
                  key={option.id}
                  type="button"
                  aria-pressed={sortMode === option.id}
                  data-testid={`universe-sort-${option.id}`}
                  onClick={() => setSortMode(option.id)}
                  className={cn(
                    'min-h-9 rounded-md border px-2.5 text-xs font-semibold transition-colors',
                    sortMode === option.id
                      ? 'border-primary/40 bg-primary/10 text-foreground'
                      : 'border-border bg-card text-muted-foreground hover:text-foreground',
                  )}
                >
                  {option.label}
                </button>
              ))}
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2.5 border-t border-border/60 pt-3">
            <div role="group" aria-label="Filter by linkage" className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                aria-pressed={effectiveLinkageFilter === 'all'}
                data-testid="universe-filter-all"
                onClick={() => setLinkageFilter('all')}
                className={cn(
                  'min-h-9 rounded-md border px-2.5 text-xs font-medium transition-colors',
                  effectiveLinkageFilter === 'all'
                    ? 'border-primary/40 bg-primary/10 font-semibold text-foreground'
                    : 'border-border bg-card text-muted-foreground hover:text-foreground',
                )}
              >
                All ({includeReferences ? counts.candidates + counts.references : counts.candidates})
              </button>
              <button
                type="button"
                aria-pressed={effectiveLinkageFilter === 'formal'}
                data-testid="universe-filter-formal"
                onClick={() => setLinkageFilter('formal')}
                className={cn(
                  'min-h-9 rounded-md border px-2.5 text-xs font-medium transition-colors',
                  effectiveLinkageFilter === 'formal'
                    ? 'border-primary/40 bg-primary/10 font-semibold text-foreground'
                    : 'border-border bg-card text-muted-foreground hover:text-foreground',
                )}
              >
                Formal-traded ({counts.formal})
              </button>
              {showGapFilter && (
                <button
                  type="button"
                  aria-pressed={effectiveLinkageFilter === 'gap'}
                  data-testid="universe-filter-gap"
                  onClick={() => setLinkageFilter('gap')}
                  className={cn(
                    'min-h-9 rounded-md border px-2.5 text-xs font-medium transition-colors',
                    effectiveLinkageFilter === 'gap'
                      ? 'border-warning/40 bg-warning/10 font-semibold text-warning'
                      : 'border-border bg-card text-muted-foreground hover:text-foreground',
                  )}
                >
                  Data gap ({counts.gap})
                </button>
              )}
            </div>

            <label className="inline-flex min-h-9 cursor-pointer items-center gap-2 rounded-md border border-border bg-card px-2.5 text-xs font-medium text-foreground">
              <input
                type="checkbox"
                checked={includeReferences}
                onChange={(event) => setIncludeReferences(event.target.checked)}
                data-testid="universe-include-references"
                className="h-4 w-4 rounded border-input accent-primary"
              />
              <span>Include references ({counts.references})</span>
            </label>
          </div>
        </div>

        {/* Status / error banners */}
        {loadingMarket && (
          <p role="status" className="py-8 text-center text-sm text-muted-foreground">
            Loading {meta.short} governed catalog and returns…
          </p>
        )}

        {!loadingMarket && marketError && (
          <div role="alert" className="mt-4 rounded-lg border border-negative/30 bg-negative/5 p-4 text-sm text-negative">
            {marketError}
          </div>
        )}

        {!loadingMarket && !marketError && rankingsError && (
          <div role="alert" className="mt-4 rounded-lg border border-warning/30 bg-warning/10 p-3 text-xs text-warning">
            {rankingsError} Showing governed catalog instruments without return projections.
          </div>
        )}

        {/* Full pool table (single responsive DOM per symbol) */}
        {!loadingMarket && !marketError && (
          <div className="mt-4">
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
              <span data-testid="universe-result-count" className="tabular-nums">
                Showing {displayedRows.length} of {includeReferences ? counts.candidates + counts.references : counts.candidates} {market.toUpperCase()} instruments
              </span>
              <span>Click any symbol to open Instrument Evidence</span>
            </div>

            {displayedRows.length === 0 ? (
              <div className="ae-empty" data-testid="universe-empty">
                No {market.toUpperCase()} instruments match the current filter.
              </div>
            ) : (
              <div className="overflow-hidden rounded-lg border border-border/80">
                <table className="ae-data-table" aria-label={`${meta.label} universe table`}>
                  <thead className="bg-muted/35">
                    <tr>
                      <th scope="col" className="w-12 text-right">#</th>
                      <th scope="col">Instrument</th>
                      {STOCK_RANKING_PERIODS.map((colPeriod) => (
                        <th
                          key={colPeriod}
                          scope="col"
                          className={cn(
                            'text-right',
                            colPeriod !== period && 'hidden md:table-cell',
                            colPeriod === period && 'text-foreground',
                          )}
                        >
                          {formatStockRankingPeriod(colPeriod)}
                        </th>
                      ))}
                      <th scope="col" className="hidden text-right sm:table-cell">As of</th>
                    </tr>
                  </thead>
                  <tbody>
                    {displayedRows.map((row) => (
                      <tr
                        key={row.instrumentId}
                        data-testid={`universe-row-${row.market}-${row.symbol}`}
                        data-role={row.roleKind}
                        className={cn(row.stale && 'bg-warning/[0.04]')}
                      >
                        <td className="text-right font-mono text-xs text-muted-foreground">
                          {row.poolRank !== null ? row.poolRank : '—'}
                        </td>
                        <td>
                          <div className="min-w-0 space-y-0.5">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <Link
                                to={row.href}
                                data-testid={`universe-link-${row.market}-${row.symbol}`}
                                className="inline-flex min-h-6 items-center font-mono text-sm font-semibold text-primary underline decoration-primary/30 underline-offset-4 hover:decoration-primary"
                              >
                                {row.symbol}
                              </Link>
                              {row.name && row.name !== row.symbol && (
                                <span className="max-w-[140px] truncate text-xs text-muted-foreground sm:max-w-[200px]" title={row.name}>
                                  {row.name}
                                </span>
                              )}
                              {!row.isCandidate && (
                                <Badge
                                  variant={row.roleKind === 'benchmark' ? 'info' : 'muted'}
                                  className="text-[10px]"
                                >
                                  {row.roleLabel}
                                </Badge>
                              )}
                              {row.formalTraded && (
                                <Badge variant="secondary" className="text-[10px]">
                                  Formal ({row.formalEventCount})
                                </Badge>
                              )}
                              {row.gapReasons.length > 0 && (
                                <Badge
                                  variant="warning"
                                  className="text-[10px]"
                                  title={row.gapReasons.join('; ')}
                                  data-testid={`universe-gap-${row.market}-${row.symbol}`}
                                >
                                  <AlertTriangle className="h-3 w-3" aria-hidden="true" />
                                  Data gap
                                </Badge>
                              )}
                            </div>
                            <div className="flex flex-wrap items-center gap-x-2 text-[11px] text-muted-foreground sm:hidden">
                              <span>As of {formatDate(row.asOf ?? row.cutoff)}</span>
                              {!row.isCandidate && <span>· {row.roleLabel}</span>}
                            </div>
                            {row.stale && (
                              <span className="inline-block text-[10px] font-medium text-warning">
                                Stale · {row.staleDays}d behind cutoff
                              </span>
                            )}
                          </div>
                        </td>
                        {STOCK_RANKING_PERIODS.map((colPeriod) => {
                          const cell = row.rankingRow?.returns[colPeriod] ?? null;
                          const value = cell?.value ?? null;
                          const title = !row.isCandidate
                            ? 'Reference instrument (not ranked in selected candidate pool)'
                            : (cell?.reason ?? undefined);
                          return (
                            <td
                              key={colPeriod}
                              title={title}
                              className={cn(
                                'text-right font-mono text-xs',
                                colPeriod !== period && 'hidden md:table-cell',
                                colPeriod === period && 'font-semibold',
                                signedTone(value),
                              )}
                            >
                              {formatReturn(value)}
                            </td>
                          );
                        })}
                        <td className="hidden text-right font-mono text-xs text-muted-foreground sm:table-cell">
                          {formatDate(row.asOf ?? row.cutoff)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </div>

      {/* Compact read-only Governed Indicators & Factor Profiles summary panel */}
      <div
        className="ae-surface grid gap-5 p-4 sm:p-5 lg:grid-cols-2"
        aria-label="Governed indicators and training profiles"
        data-testid="universe-indicators-panel"
      >
        <div className="space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="flex items-center gap-2 text-sm font-semibold">
              <SlidersHorizontal className="h-4 w-4 text-primary" aria-hidden="true" />
              <span>Governed chart indicators ({market.toUpperCase()})</span>
            </h3>
            <Badge variant="muted">Read-only registry</Badge>
          </div>
          <p className="text-xs leading-5 text-muted-foreground">
            Available on Instrument Detail from observed OHLCV bars. No fabricated live scores or unvalidated factor signals are emitted.
          </p>
          <div className="flex flex-wrap gap-1.5">
            {governedIndicators.instrument.map((entry) => (
              <span
                key={entry.indicator_id}
                title={entry.description}
                className="inline-flex items-center gap-1 rounded-md border border-border bg-muted/40 px-2 py-1 text-[11px] font-medium text-foreground"
              >
                {INDICATOR_LABELS[entry.indicator_id] ?? entry.indicator_id}
              </span>
            ))}
            {governedIndicators.marketScoped.map((entry) => (
              <span
                key={entry.indicator_id}
                title={entry.description}
                className={cn(
                  'inline-flex items-center gap-1 rounded-md border px-2 py-1 text-[11px] font-medium',
                  entry.status === 'governed'
                    ? 'border-info/30 bg-info/10 text-info'
                    : 'border-border bg-muted/60 text-muted-foreground',
                )}
              >
                {INDICATOR_LABELS[entry.indicator_id] ?? entry.indicator_id}
              </span>
            ))}
          </div>
        </div>

        <div className="space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold">
              {market.toUpperCase()} training-profile readiness
            </h3>
            <Link
              to="/system"
              className="text-xs font-medium text-primary underline underline-offset-2"
            >
              Inspect on System
            </Link>
          </div>
          {marketProfiles.length === 0 ? (
            <p className="text-xs text-muted-foreground">
              No training profile readiness records published for {market.toUpperCase()}.
            </p>
          ) : (
            <ul className="space-y-1.5 text-xs">
              {marketProfiles.map((profile) => {
                const isReady = profile.status === 'ready';
                return (
                  <li
                    key={profile.profileId}
                    data-testid={`universe-profile-${profile.profileId}`}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border/70 bg-muted/20 px-2.5 py-2"
                  >
                    <span className="flex min-w-0 items-center gap-1.5">
                      {isReady ? (
                        <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-positive" aria-hidden="true" />
                      ) : (
                        <ShieldAlert className="h-3.5 w-3.5 shrink-0 text-negative" aria-hidden="true" />
                      )}
                      <span className="truncate font-mono text-[11px] font-medium text-foreground" title={profile.profileId}>
                        {profile.profileId}
                      </span>
                    </span>
                    <Badge variant={isReady ? 'positive' : 'negative'}>
                      {isReady ? 'Ready' : 'Blocked'}
                    </Badge>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </div>
    </section>
  );
}
