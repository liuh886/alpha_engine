import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, CheckCircle2, Database, FileCheck2, ShieldAlert } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import {
  loadLocalDataReadiness,
  type GovernedSourceEntry,
  type LocalBridgeResult,
  type LocalDataReadinessSummary,
  type TrainingProfileComponentGate,
} from '@/lib/local-research-bridge';
import { loadSecurityCatalog, type SecurityCatalog } from '@/lib/security-evidence';
import { systemStateLabel, type SystemHealthSnapshot } from '@/lib/system-health';
import { cn } from '@/lib/utils';

type ModelDataSnapshot = SystemHealthSnapshot['model_data'];
type GovernanceTab = 'components' | 'profiles' | 'sources';
type MarketFilter = 'all' | 'us' | 'cn';
type BadgeVariant = 'positive' | 'warning' | 'negative' | 'info' | 'muted';

interface NormalizedComponent {
  componentId: string;
  market: string;
  kind: string;
  poolId: string | null;
  status: string;
  evidenceCutoff: string | null;
  firstDate: string | null;
  lastDate: string | null;
  readySymbols: number;
  totalSymbols: number;
  coverageRatio: number | null;
  missingSymbols: string[];
  invalidSymbols: string[];
  quarantinedSymbols: string[];
  notYetApplicableSymbols: string[];
  blockerReasons: string[];
  providers: string[];
}

interface NormalizedProfile {
  profileId: string;
  market: string;
  poolId: string;
  status: string;
  blockers: string[];
  candidateCount: number | null;
  references: string[];
  requiredComponents: TrainingProfileComponentGate[];
}

export interface DataGovernanceInspectorProps {
  modelData: ModelDataSnapshot | null | undefined;
  attempt?: number;
  loadLocal?: () => Promise<LocalBridgeResult<LocalDataReadinessSummary>>;
  loadCatalog?: (market: 'us' | 'cn') => Promise<SecurityCatalog>;
}

const KIND_LABELS: Readonly<Record<string, string>> = {
  corporate_action_coverage: 'Corporate actions',
  etf_reference_bundle: 'ETF reference bundle',
  factor_panel: 'Factor panel',
  fundamental_coverage: 'Fundamentals (PIT)',
  selected_pool_prices: 'Selected-pool prices',
};

function formatKind(kind: string): string {
  if (KIND_LABELS[kind]) return KIND_LABELS[kind];
  return kind
    .replace(/_/g, ' ')
    .replace(/^\w/, (ch) => ch.toUpperCase());
}

function statusVariant(status: string): BadgeVariant {
  switch (status) {
    case 'ready':
    case 'current':
      return 'positive';
    case 'partial':
    case 'scoped_blocked':
    case 'delayed':
      return 'warning';
    case 'blocked':
    case 'inconsistent':
      return 'negative';
    default:
      return 'muted';
  }
}

function statusLabel(status: string): string {
  if (status === 'ready') return 'Ready';
  if (status === 'partial') return 'Partial';
  if (status === 'blocked') return 'Blocked';
  return systemStateLabel(status);
}

function formatBlockerReason(raw: string): string {
  if (raw.startsWith('component:')) {
    const parts = raw.split(':');
    if (parts.length >= 3) {
      const comp = parts[1];
      const reason = parts.slice(2).join(':').replace(/_/g, ' ');
      return `${comp} — ${reason}`;
    }
  }
  return raw.replace(/_/g, ' ');
}

function normalizeComponents(
  modelData: ModelDataSnapshot | null | undefined,
  localData: LocalDataReadinessSummary | null,
): NormalizedComponent[] {
  const publicComponents = Array.isArray(modelData?.components) ? modelData.components : [];
  if (Array.isArray(localData?.components) && localData.components.length) {
    const publicReasons = new Map(
      publicComponents.map((comp) => [
        String(comp?.component_id ?? ''),
        Array.isArray(comp?.blocker_reasons) ? comp.blocker_reasons : [],
      ]),
    );
    return localData.components.map((comp) => ({
      componentId: String(comp.component_id ?? ''),
      market: String(comp.market ?? '').toLowerCase(),
      kind: String(comp.component_kind ?? ''),
      poolId: comp.pool_id ?? null,
      status: String(comp.status ?? 'unknown'),
      evidenceCutoff: comp.evidence_cutoff ?? null,
      firstDate: comp.first_date ?? null,
      lastDate: comp.last_date ?? null,
      readySymbols: typeof comp.ready_symbol_count === 'number' ? comp.ready_symbol_count : 0,
      totalSymbols: typeof comp.expected_symbol_count === 'number' ? comp.expected_symbol_count : 0,
      coverageRatio: typeof comp.coverage_ratio === 'number' ? comp.coverage_ratio : null,
      missingSymbols: Array.isArray(comp.missing_symbols) ? comp.missing_symbols : [],
      invalidSymbols: Array.isArray(comp.invalid_symbols) ? comp.invalid_symbols : [],
      quarantinedSymbols: Array.isArray(comp.quarantined_symbols) ? comp.quarantined_symbols : [],
      notYetApplicableSymbols: Array.isArray(comp.not_yet_applicable_symbols) ? comp.not_yet_applicable_symbols : [],
      blockerReasons: publicReasons.get(String(comp.component_id ?? '')) ?? [],
      providers: Array.isArray(comp.providers) ? comp.providers : [],
    }));
  }

  return publicComponents.map((comp) => {
    const readySymbols = typeof comp?.ready_symbols === 'number' ? comp.ready_symbols : 0;
    const totalSymbols = typeof comp?.total_symbols === 'number' ? comp.total_symbols : 0;
    return {
      componentId: String(comp?.component_id ?? ''),
      market: String(comp?.market ?? '').toLowerCase(),
      kind: String(comp?.kind ?? ''),
      poolId: null,
      status: String(comp?.status ?? 'unknown'),
      evidenceCutoff: comp?.evidence_cutoff ?? null,
      firstDate: null,
      lastDate: null,
      readySymbols,
      totalSymbols,
      coverageRatio: totalSymbols > 0 ? readySymbols / totalSymbols : null,
      missingSymbols: Array.isArray(comp?.missing_symbols) ? comp.missing_symbols : [],
      invalidSymbols: [],
      quarantinedSymbols: [],
      notYetApplicableSymbols: [],
      blockerReasons: Array.isArray(comp?.blocker_reasons) ? comp.blocker_reasons : [],
      providers: [],
    };
  });
}

function normalizeProfiles(
  modelData: ModelDataSnapshot | null | undefined,
  localData: LocalDataReadinessSummary | null,
): NormalizedProfile[] {
  const publicProfiles = Array.isArray(modelData?.profiles) ? modelData.profiles : [];
  if (Array.isArray(localData?.training_profiles) && localData.training_profiles.length) {
    const publicBlockers = new Map(
      publicProfiles.map((profile) => [
        String(profile?.profile_id ?? ''),
        Array.isArray(profile?.blockers) ? profile.blockers : [],
      ]),
    );
    return localData.training_profiles.map((profile) => {
      const requiredComponents = Array.isArray(profile.required_components) ? profile.required_components : [];
      const gateBlockers = requiredComponents
        .filter((gate) => gate.gate_status !== 'ready')
        .flatMap((gate) =>
          Array.isArray(gate.gate_reasons) && gate.gate_reasons.length
            ? gate.gate_reasons.map((reason) => `${gate.component_id}: ${reason}`)
            : [`${gate.component_id}: ${gate.gate_status}`],
        );
      const profileId = String(profile.profile_id ?? '');
      const failedGates = Array.isArray(profile.failed_gates) ? profile.failed_gates : [];
      return {
        profileId,
        market: String(profile.market ?? '').toLowerCase(),
        poolId: String(profile.candidate_pool_id ?? ''),
        status: String(profile.status ?? 'unknown'),
        blockers: gateBlockers.length ? gateBlockers : (publicBlockers.get(profileId) ?? failedGates),
        candidateCount: typeof profile.candidate_count === 'number' ? profile.candidate_count : null,
        references: Array.isArray(profile.references) ? profile.references : [],
        requiredComponents,
      };
    });
  }

  if (publicProfiles.length) {
    return publicProfiles.map((profile) => ({
      profileId: String(profile?.profile_id ?? ''),
      market: String(profile?.market ?? '').toLowerCase(),
      poolId: String(profile?.pool_id ?? ''),
      status: String(profile?.status ?? 'unknown'),
      blockers: Array.isArray(profile?.blockers) ? profile.blockers : [],
      candidateCount: null,
      references: [],
      requiredComponents: [],
    }));
  }

  const readyIds = Array.isArray(modelData?.ready_training_profiles) ? modelData.ready_training_profiles : [];
  const ready = readyIds.map((profileId) => ({
    profileId: String(profileId),
    market: String(profileId).startsWith('cn_') ? 'cn' : 'us',
    poolId: 'declared_pool',
    status: 'ready',
    blockers: [],
    candidateCount: null,
    references: [],
    requiredComponents: [],
  }));
  const rawBlocked = modelData?.scoped_blocked_training_profiles ?? modelData?.blocked_training_profiles;
  const blockedIds = Array.isArray(rawBlocked) ? rawBlocked : [];
  const blocked = blockedIds.map((profileId) => ({
    profileId: String(profileId),
    market: String(profileId).startsWith('cn_') ? 'cn' : 'us',
    poolId: 'declared_pool',
    status: 'blocked',
    blockers: [],
    candidateCount: null,
    references: [],
    requiredComponents: [],
  }));
  return [...ready, ...blocked];
}

function SymbolGapPills({
  market,
  symbols,
  label,
  catalogSymbols,
}: {
  market: string;
  symbols: string[];
  label: string;
  catalogSymbols: ReadonlyMap<'us' | 'cn', ReadonlySet<string>>;
}) {
  if (!symbols.length) return null;
  const knownMarket = market === 'us' || market === 'cn' ? market : null;
  const catalogSet = knownMarket ? catalogSymbols.get(knownMarket) : undefined;
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-xs">
      <span className="text-[11px] font-medium text-muted-foreground">{label}:</span>
      {symbols.map((sym) => {
        const inCatalog = Boolean(knownMarket && catalogSet?.has(sym));
        if (inCatalog && knownMarket) {
          return (
            <Link
              key={sym}
              to={`/securities/${knownMarket}/${encodeURIComponent(sym)}`}
              data-testid={`governance-symbol-link-${knownMarket}-${sym}`}
              className="inline-flex min-h-6 items-center rounded border border-warning/35 bg-warning/10 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-warning underline decoration-warning/40 underline-offset-2 transition-colors hover:bg-warning/20"
              title={`Inspect ${sym} governed price history (${knownMarket.toUpperCase()})`}
            >
              {sym}
            </Link>
          );
        }
        return (
          <span
            key={sym}
            data-testid={`governance-symbol-plain-${market}-${sym}`}
            className="inline-flex min-h-6 items-center rounded border border-border bg-muted/60 px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground"
            title={`${sym} is not in the published ${market.toUpperCase()} price catalog`}
          >
            {sym}
          </span>
        );
      })}
    </div>
  );
}

export function DataGovernanceInspector({
  modelData,
  attempt = 0,
  loadLocal = loadLocalDataReadiness,
  loadCatalog = loadSecurityCatalog,
}: DataGovernanceInspectorProps) {
  const [activeTab, setActiveTab] = useState<GovernanceTab>('components');
  const [marketFilter, setMarketFilter] = useState<MarketFilter>('all');
  const [localData, setLocalData] = useState<LocalDataReadinessSummary | null>(null);
  const [catalogSymbols, setCatalogSymbols] = useState<Map<'us' | 'cn', Set<string>>>(() => new Map());

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    void loadLocal().then((result) => {
      if (!active || controller.signal.aborted) return;
      if (result.mode === 'local' && result.available) {
        setLocalData(result.data);
      } else {
        setLocalData(null);
      }
    });
    return () => {
      active = false;
      controller.abort();
    };
  }, [attempt, loadLocal]);

  const components = useMemo(
    () => normalizeComponents(modelData, localData),
    [modelData, localData],
  );
  const profiles = useMemo(
    () => normalizeProfiles(modelData, localData),
    [modelData, localData],
  );
  const sources: GovernedSourceEntry[] = useMemo(
    () => localData?.governed_source_receipt.sources ?? [],
    [localData],
  );

  // Only load market catalogs for markets that actually report symbol gaps.
  const gapMarketsKey = useMemo(() => {
    const needed = new Set<'us' | 'cn'>();
    for (const comp of components) {
      if (
        (comp.market === 'us' || comp.market === 'cn')
        && (comp.missingSymbols.length > 0 || comp.invalidSymbols.length > 0 || comp.quarantinedSymbols.length > 0)
      ) {
        needed.add(comp.market);
      }
    }
    return [...needed].sort().join(',');
  }, [components]);

  useEffect(() => {
    if (!gapMarketsKey) return;
    const markets = gapMarketsKey.split(',') as Array<'us' | 'cn'>;
    let active = true;
    void Promise.all(
      markets.map(async (market) => {
        try {
          const catalog = await loadCatalog(market);
          return [market, new Set(catalog.symbols.map((row) => row.symbol))] as const;
        } catch {
          return null;
        }
      }),
    ).then((entries) => {
      if (!active) return;
      const next = new Map<'us' | 'cn', Set<string>>();
      for (const entry of entries) {
        if (entry) next.set(entry[0], entry[1]);
      }
      setCatalogSymbols(next);
    });
    return () => {
      active = false;
    };
  }, [gapMarketsKey, loadCatalog]);

  // Reset tab if local sources disappear after refresh.
  const effectiveTab: GovernanceTab = activeTab === 'sources' && !sources.length ? 'components' : activeTab;

  const filteredComponents = useMemo(
    () => components.filter((comp) => marketFilter === 'all' || comp.market === marketFilter),
    [components, marketFilter],
  );
  const filteredProfiles = useMemo(
    () => profiles.filter((profile) => marketFilter === 'all' || profile.market === marketFilter),
    [profiles, marketFilter],
  );
  const filteredSources = useMemo(
    () => sources.filter((source) => marketFilter === 'all' || source.market.toLowerCase() === marketFilter),
    [sources, marketFilter],
  );

  if (!modelData && !localData) return null;

  const localSummary = localData?.readiness?.summary;
  const publicSummary = modelData?.summary;

  const overallState = modelData?.state ?? (
    localSummary && (localSummary.blocked_training_profiles?.length ?? 0) > 0
      ? 'scoped_blocked'
      : 'current'
  );
  const evidenceCutoff = localData?.evidence_cutoff ?? localData?.readiness?.evidence_cutoff ?? modelData?.evidence_cutoff ?? null;
  const bundleId = localData?.bundle_id ?? localData?.readiness?.bundle_id ?? modelData?.bundle_id ?? null;

  const componentCount = localSummary?.component_count ?? publicSummary?.component_count ?? components.length;
  const readyComponentCount = localSummary?.ready_component_count
    ?? publicSummary?.ready_component_count
    ?? components.filter((c) => c.status === 'ready').length;
  const partialComponentCount = localSummary?.partial_component_count
    ?? publicSummary?.partial_component_count
    ?? components.filter((c) => c.status === 'partial').length;
  const blockedComponentCount = localSummary?.blocked_component_count
    ?? publicSummary?.blocked_component_count
    ?? components.filter((c) => c.status === 'blocked').length;

  const readyProfileCount = localSummary?.ready_training_profiles
    ? localSummary.ready_training_profiles.length
    : (publicSummary?.ready_training_profile_count ?? profiles.filter((p) => p.status === 'ready').length);
  const blockedProfileCount = localSummary?.blocked_training_profiles
    ? localSummary.blocked_training_profiles.length
    : (publicSummary?.scoped_blocked_training_profile_count
      ?? publicSummary?.blocked_training_profile_count
      ?? profiles.filter((p) => p.status !== 'ready').length);

  return (
    <section
      className="ae-surface p-4 sm:p-5"
      aria-label="Model data governance and readiness"
      data-testid="data-governance-inspector"
    >
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-border/70 pb-4">
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="ae-section-title flex items-center gap-2">
              <Database className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
              <span>Data governance &amp; model-data readiness</span>
            </h2>
            <Badge variant={statusVariant(overallState)} data-testid="governance-overall-state">
              {statusLabel(overallState)}
            </Badge>
            <Badge
              variant={localData ? 'info' : 'muted'}
              data-testid="governance-source-mode"
            >
              {localData ? 'Local full audit' : 'Published snapshot'}
            </Badge>
          </div>
          <p className="text-xs leading-5 text-muted-foreground">
            Selected-pool US87 / CN130 research input coverage and training-profile gates. Separate from active four-strategy operational health; research only, not trade ready.
          </p>
          <p className="text-[11px] text-muted-foreground">
            Evidence cutoff <span className="font-mono font-medium text-foreground">{evidenceCutoff || 'unknown'}</span>
            {bundleId ? <> · bundle <span className="font-mono">{bundleId.slice(0, 10)}</span></> : null}
          </p>
        </div>
      </header>

      <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-lg border border-border/70 bg-muted/25 p-3">
          <p className="ae-metric-label">Components ready</p>
          <p className="mt-1.5 font-mono text-lg font-semibold tabular-nums" data-testid="governance-components-kpi">
            {readyComponentCount}/{componentCount}
          </p>
          <p className="mt-1 text-[11px] text-muted-foreground">
            {partialComponentCount} partial · {blockedComponentCount} blocked
          </p>
        </div>
        <div className="rounded-lg border border-border/70 bg-muted/25 p-3">
          <p className="ae-metric-label">Ready profiles</p>
          <p className="mt-1.5 font-mono text-lg font-semibold tabular-nums text-positive" data-testid="governance-ready-profiles-kpi">
            {readyProfileCount}
          </p>
          <p className="mt-1 text-[11px] text-muted-foreground">Gates satisfied for research runs</p>
        </div>
        <div className="rounded-lg border border-border/70 bg-muted/25 p-3">
          <p className="ae-metric-label">Scoped blocked profiles</p>
          <p
            className={cn(
              'mt-1.5 font-mono text-lg font-semibold tabular-nums',
              blockedProfileCount > 0 ? 'text-warning' : 'text-foreground',
            )}
            data-testid="governance-blocked-profiles-kpi"
          >
            {blockedProfileCount}
          </p>
          <p className="mt-1 text-[11px] text-muted-foreground">Missing required training inputs</p>
        </div>
        <div className="rounded-lg border border-border/70 bg-muted/25 p-3">
          <p className="ae-metric-label">Audit depth</p>
          <p className="mt-1.5 text-sm font-semibold">
            {localData ? `${sources.length} governed receipts` : 'Public summary'}
          </p>
          <p className="mt-1 text-[11px] text-muted-foreground">
            {localData ? 'Untruncated local readiness bundle' : 'Zero local-only fetches on hosted Pages'}
          </p>
        </div>
      </div>

      <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-b border-border/70 pb-3">
        <div role="tablist" aria-label="Data governance views" className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            role="tab"
            aria-selected={effectiveTab === 'components'}
            onClick={() => setActiveTab('components')}
            data-testid="governance-tab-components"
            className={cn(
              'min-h-9 rounded-md border px-3 py-1.5 text-xs font-semibold transition-colors',
              effectiveTab === 'components'
                ? 'border-primary/40 bg-primary/10 text-primary'
                : 'border-border bg-card text-muted-foreground hover:text-foreground',
            )}
          >
            Components ({filteredComponents.length})
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={effectiveTab === 'profiles'}
            onClick={() => setActiveTab('profiles')}
            data-testid="governance-tab-profiles"
            className={cn(
              'min-h-9 rounded-md border px-3 py-1.5 text-xs font-semibold transition-colors',
              effectiveTab === 'profiles'
                ? 'border-primary/40 bg-primary/10 text-primary'
                : 'border-border bg-card text-muted-foreground hover:text-foreground',
            )}
          >
            Training profiles ({filteredProfiles.length})
          </button>
          {sources.length > 0 && (
            <button
              type="button"
              role="tab"
              aria-selected={effectiveTab === 'sources'}
              onClick={() => setActiveTab('sources')}
              data-testid="governance-tab-sources"
              className={cn(
                'min-h-9 rounded-md border px-3 py-1.5 text-xs font-semibold transition-colors',
                effectiveTab === 'sources'
                  ? 'border-primary/40 bg-primary/10 text-primary'
                  : 'border-border bg-card text-muted-foreground hover:text-foreground',
              )}
            >
              Source receipts ({filteredSources.length})
            </button>
          )}
        </div>

        <div role="group" aria-label="Filter governance by market" className="flex items-center gap-1">
          {(['all', 'us', 'cn'] as const).map((mkt) => (
            <button
              key={mkt}
              type="button"
              aria-pressed={marketFilter === mkt}
              onClick={() => setMarketFilter(mkt)}
              data-testid={`governance-market-${mkt}`}
              className={cn(
                'min-h-9 min-w-11 rounded-md border px-2.5 text-xs font-semibold uppercase transition-colors',
                marketFilter === mkt
                  ? 'border-primary/40 bg-primary/10 text-foreground'
                  : 'border-border bg-card text-muted-foreground hover:text-foreground',
              )}
            >
              {mkt === 'all' ? 'All' : mkt.toUpperCase()}
            </button>
          ))}
        </div>
      </div>

      {effectiveTab === 'components' && (
        <div role="tabpanel" aria-label="Model data components" className="mt-4 space-y-2.5">
          {filteredComponents.length === 0 ? (
            <p className="py-6 text-center text-xs text-muted-foreground">
              No component readiness records published for this selection.
            </p>
          ) : (
            filteredComponents.map((comp) => {
              const pct = comp.coverageRatio !== null
                ? Math.round(comp.coverageRatio * 1000) / 10
                : comp.totalSymbols > 0
                  ? Math.round((comp.readySymbols / comp.totalSymbols) * 1000) / 10
                  : 0;
              return (
                <article
                  key={comp.componentId}
                  data-testid={`governance-component-${comp.componentId}`}
                  className="rounded-lg border border-border/70 bg-card p-3.5"
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge variant="outline" className="font-mono text-[10px] uppercase">
                          {comp.market.toUpperCase()}
                        </Badge>
                        <span className="text-xs font-semibold text-foreground">{formatKind(comp.kind)}</span>
                        <Badge variant={statusVariant(comp.status)}>{statusLabel(comp.status)}</Badge>
                      </div>
                      <p className="break-all font-mono text-xs text-muted-foreground">{comp.componentId}</p>
                    </div>
                    <div className="text-right">
                      <p className="font-mono text-sm font-semibold tabular-nums">
                        {comp.readySymbols}/{comp.totalSymbols}
                        <span className="ml-1.5 text-xs font-normal text-muted-foreground">({pct.toFixed(1)}%)</span>
                      </p>
                      <p className="text-[11px] text-muted-foreground">
                        Cutoff <span className="font-mono">{comp.evidenceCutoff || 'unknown'}</span>
                      </p>
                    </div>
                  </div>

                  <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-muted">
                    <div
                      className={cn(
                        'h-full rounded-full transition-all',
                        comp.status === 'ready'
                          ? 'bg-positive'
                          : comp.status === 'partial'
                            ? 'bg-warning'
                            : 'bg-negative',
                      )}
                      style={{ width: `${Math.max(0, Math.min(100, pct))}%` }}
                    />
                  </div>

                  {(comp.providers.length > 0 || comp.firstDate || comp.lastDate) && (
                    <p className="mt-2 text-[11px] text-muted-foreground">
                      {comp.providers.length > 0 ? <>Providers: <span className="font-mono">{comp.providers.join(', ')}</span></> : null}
                      {comp.providers.length > 0 && comp.firstDate ? ' · ' : null}
                      {comp.firstDate ? <>Span <span className="font-mono">{comp.firstDate} – {comp.lastDate || comp.evidenceCutoff || 'present'}</span></> : null}
                    </p>
                  )}

                  {comp.blockerReasons.length > 0 && (
                    <div className="mt-2 flex flex-wrap items-center gap-1.5 text-xs">
                      <span className="text-[11px] font-medium text-muted-foreground">Blockers:</span>
                      {comp.blockerReasons.map((reason) => (
                        <span
                          key={reason}
                          title={reason}
                          className="rounded border border-border/80 bg-muted/40 px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground"
                        >
                          {formatBlockerReason(reason)}
                        </span>
                      ))}
                    </div>
                  )}

                  <div className="mt-2 space-y-1.5">
                    <SymbolGapPills
                      market={comp.market}
                      symbols={comp.missingSymbols}
                      label="Missing symbols"
                      catalogSymbols={catalogSymbols}
                    />
                    <SymbolGapPills
                      market={comp.market}
                      symbols={comp.invalidSymbols}
                      label="Invalid symbols"
                      catalogSymbols={catalogSymbols}
                    />
                    <SymbolGapPills
                      market={comp.market}
                      symbols={comp.quarantinedSymbols}
                      label="Quarantined symbols"
                      catalogSymbols={catalogSymbols}
                    />
                  </div>
                </article>
              );
            })
          )}
        </div>
      )}

      {effectiveTab === 'profiles' && (
        <div role="tabpanel" aria-label="Training profile readiness" className="mt-4 space-y-2.5">
          {filteredProfiles.length === 0 ? (
            <p className="py-6 text-center text-xs text-muted-foreground">
              No training profile records published for this selection.
            </p>
          ) : (
            filteredProfiles.map((profile) => {
              const isReady = profile.status === 'ready';
              return (
                <article
                  key={profile.profileId}
                  data-testid={`governance-profile-${profile.profileId}`}
                  className={cn(
                    'rounded-lg border p-3.5',
                    isReady
                      ? 'border-border/70 bg-card'
                      : 'border-negative/30 bg-negative/[0.03]',
                  )}
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {isReady ? (
                          <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-positive" aria-hidden="true" />
                        ) : (
                          <ShieldAlert className="h-3.5 w-3.5 shrink-0 text-negative" aria-hidden="true" />
                        )}
                        <Badge variant="outline" className="font-mono text-[10px] uppercase">
                          {profile.market.toUpperCase()}
                        </Badge>
                        <span className="break-all font-mono text-xs font-semibold text-foreground">
                          {profile.profileId}
                        </span>
                      </div>
                      <p className="break-all text-xs text-muted-foreground">
                        Pool <span className="font-mono">{profile.poolId}</span>
                        {profile.candidateCount !== null ? ` · ${profile.candidateCount} candidates` : ''}
                        {profile.references.length > 0 ? ` · refs: ${profile.references.join(', ')}` : ''}
                      </p>
                    </div>
                    <Badge variant={statusVariant(profile.status)} data-testid={`governance-profile-status-${profile.profileId}`}>
                      {statusLabel(profile.status)}
                    </Badge>
                  </div>

                  {profile.blockers.length > 0 && (
                    <div className="mt-2.5 space-y-1 rounded-md border border-negative/25 bg-card/80 p-2.5 text-xs">
                      <p className="flex items-center gap-1.5 text-[11px] font-semibold text-negative">
                        <AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                        <span>Blocking requirements</span>
                      </p>
                      <ul className="space-y-1 pl-5 text-[11px] text-muted-foreground list-disc">
                        {profile.blockers.map((blocker) => (
                          <li key={blocker} className="break-all font-mono" title={blocker}>
                            {formatBlockerReason(blocker)}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {profile.requiredComponents.length > 0 && (
                    <div className="mt-2.5 flex flex-wrap gap-1.5">
                      {profile.requiredComponents.map((gate) => (
                        <span
                          key={gate.component_id}
                          className={cn(
                            'inline-flex items-center gap-1 rounded border px-2 py-0.5 font-mono text-[10px]',
                            gate.gate_status === 'ready'
                              ? 'border-positive/25 bg-positive/10 text-positive'
                              : 'border-negative/30 bg-negative/10 text-negative',
                          )}
                        >
                          {gate.component_id} ({gate.gate_status})
                        </span>
                      ))}
                    </div>
                  )}
                </article>
              );
            })
          )}
        </div>
      )}

      {effectiveTab === 'sources' && sources.length > 0 && (
        <div role="tabpanel" aria-label="Governed source receipts" className="mt-4 space-y-2.5">
          {filteredSources.map((source) => (
            <article
              key={source.source_id}
              data-testid={`governance-source-${source.source_id}`}
              className="rounded-lg border border-border/70 bg-card p-3.5 text-xs"
            >
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <FileCheck2 className="h-3.5 w-3.5 shrink-0 text-primary" aria-hidden="true" />
                    <Badge variant="outline" className="font-mono text-[10px] uppercase">
                      {source.market.toUpperCase()}
                    </Badge>
                    <span className="font-mono font-semibold text-foreground">{source.source_id}</span>
                    <Badge variant="muted">{formatKind(source.source_kind)}</Badge>
                  </div>
                  <p className="break-all text-muted-foreground">
                    Pool <span className="font-mono">{source.pool_id}</span> · retrieval{' '}
                    <span className="font-mono">{source.retrieval_method}</span>
                  </p>
                </div>
                <div className="text-right text-[11px] text-muted-foreground">
                  <p>Cutoff <span className="font-mono text-foreground">{source.evidence_cutoff}</span></p>
                  {source.artifact_digest && (
                    <p className="font-mono" title={source.artifact_digest}>
                      {source.artifact_digest.slice(0, 14)}
                    </p>
                  )}
                </div>
              </div>
            </article>
          ))}
        </div>
      )}
    </section>
  );
}
