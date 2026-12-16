import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useInRouterContext } from 'react-router-dom';
import { ChevronDown, ChevronRight, History } from 'lucide-react';
import type { ProjectionClient, RaceEntry, RaceMarket, RaceProjection, RunnerDetail as Detail } from '@/lib/racetrack-projection';
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog';
import {
  isLocalResearchHost,
  loadLocalRacetrackRebalanceHistory,
  type LocalBridgeMarket,
  type LocalBridgeRequestOptions,
  type LocalBridgeResult,
  type LocalRacetrackRebalanceHistory,
} from '@/lib/local-research-bridge';
import { loadSecurityCatalog, resolveSecurity, type SecurityCatalog } from '@/lib/security-evidence';

export const percent = (value: number | null, digits = 1) => value === null ? 'Unavailable' : `${(value * 100).toFixed(digits)}%`;

const NON_EQUITY_SYMBOL_RE = /^(cash|usd|cny|rmb|hkd|eur|money_market|reserve)$/i;

export function isPseudoHoldingSymbol(symbol: string): boolean {
  return NON_EQUITY_SYMBOL_RE.test(symbol.trim());
}

function resolveCatalogSymbol(catalog: SecurityCatalog | null, symbol: string): string | null {
  if (!catalog || isPseudoHoldingSymbol(symbol)) return null;
  try {
    return resolveSecurity(catalog, symbol).symbol;
  } catch {
    return null;
  }
}

function HoldingSymbol({
  market,
  symbol,
  catalog,
  className,
}: {
  market: RaceMarket;
  symbol: string;
  catalog: SecurityCatalog | null;
  className?: string;
}) {
  const inRouter = useInRouterContext();
  const resolved = resolveCatalogSymbol(catalog, symbol);
  if (!resolved) {
    return (
      <span
        data-testid={`runner-holding-plain-${symbol}`}
        className={className ?? 'font-mono font-medium'}
        title={isPseudoHoldingSymbol(symbol) ? 'Non-equity cash reserve slot' : `${symbol} is not in the published ${market.toUpperCase()} price catalog`}
      >
        {symbol}
      </span>
    );
  }
  const to = `/securities/${market}/${encodeURIComponent(resolved)}`;
  const linkClass = `${className ?? 'font-mono font-medium'} text-primary underline decoration-primary/35 underline-offset-2 hover:decoration-primary`;
  if (inRouter) {
    return (
      <Link
        to={to}
        data-testid={`runner-holding-link-${market}-${resolved}`}
        className={linkClass}
        aria-label={`Inspect ${symbol} governed price history (${market.toUpperCase()})`}
      >
        {symbol}
      </Link>
    );
  }
  return (
    <a
      href={`#${to}`}
      data-testid={`runner-holding-link-${market}-${resolved}`}
      className={linkClass}
      aria-label={`Inspect ${symbol} governed price history (${market.toUpperCase()})`}
    >
      {symbol}
    </a>
  );
}

export interface RunnerDetailProps {
  projection: RaceProjection;
  entry: RaceEntry;
  client: ProjectionClient;
  onClose: () => void;
  hostname?: string;
  loadCatalog?: (market: 'us' | 'cn') => Promise<SecurityCatalog>;
  loadRebalanceHistory?: (
    market: LocalBridgeMarket,
    versionSha: string,
    runnerId: string,
    options?: LocalBridgeRequestOptions,
  ) => Promise<LocalBridgeResult<LocalRacetrackRebalanceHistory>>;
}

export function RunnerDetail({
  projection,
  entry,
  client,
  onClose,
  hostname,
  loadCatalog = loadSecurityCatalog,
  loadRebalanceHistory,
}: RunnerDetailProps) {
  const [result, setResult] = useState<{ id: string; detail?: Detail; error?: string } | null>(null);
  const [catalog, setCatalog] = useState<SecurityCatalog | null>(null);
  const [rebalanceState, setRebalanceState] = useState<
    | { status: 'hosted' }
    | { status: 'loading' }
    | { status: 'ready'; history: LocalRacetrackRebalanceHistory }
    | { status: 'empty'; reason: string }
  >(() => (isLocalResearchHost(hostname) ? { status: 'loading' } : { status: 'hosted' }));
  const [rebalanceOpen, setRebalanceOpen] = useState(true);
  const [showAllSnapshots, setShowAllSnapshots] = useState(false);
  const [expandedSnapshotDates, setExpandedSnapshotDates] = useState<Record<string, boolean>>({});
  const origin = useRef(document.activeElement as HTMLElement | null);
  const market = projection.manifest.market;
  const versionSha = projection.manifest.release_id;

  useEffect(() => {
    const controller = new AbortController(); setResult(null);
    void client.runner(projection, entry, controller.signal).then(
      detail => { if (!controller.signal.aborted) setResult({ id: entry.runner_id, detail }); },
      error => { if (!controller.signal.aborted) setResult({ id: entry.runner_id, error: error instanceof Error ? error.message : 'Runner detail could not be verified.' }); },
    );
    return () => controller.abort();
  }, [projection, entry.runner_id, entry.runner_version, client]);

  useEffect(() => {
    let active = true;
    void loadCatalog(market).then(
      loaded => { if (active) setCatalog(loaded); },
      () => { if (active) setCatalog(null); },
    );
    return () => { active = false; };
  }, [market, loadCatalog]);

  const hasDeclaredLocalEvidence = Boolean(projection.manifest.local_evidence?.[entry.runner_id]);

  useEffect(() => {
    if (!isLocalResearchHost(hostname)) {
      setRebalanceState({ status: 'hosted' });
      return;
    }
    if (!versionSha || (!hasDeclaredLocalEvidence && !loadRebalanceHistory)) {
      setRebalanceState({ status: 'empty', reason: 'No retained rebalance ledger for this runner.' });
      return;
    }
    const controller = new AbortController();
    setRebalanceState({ status: 'loading' });
    const fetcher = loadRebalanceHistory ?? loadLocalRacetrackRebalanceHistory;
    void fetcher(market, versionSha, entry.runner_id, { signal: controller.signal, hostname }).then(res => {
      if (controller.signal.aborted) return;
      if (res.mode === 'hosted') {
        setRebalanceState({ status: 'hosted' });
      } else if (res.available && res.data.snapshots.length > 0) {
        setRebalanceState({ status: 'ready', history: res.data });
      } else {
        setRebalanceState({ status: 'empty', reason: 'No retained rebalance ledger for this runner.' });
      }
    });
    return () => controller.abort();
  }, [entry.runner_id, hasDeclaredLocalEvidence, hostname, loadRebalanceHistory, market, versionSha]);

  const current = result?.id === entry.runner_id ? result : null;

  const rebalanceStats = useMemo(() => {
    if (rebalanceState.status !== 'ready') return null;
    const snapshots = [...rebalanceState.history.snapshots].reverse();
    const avgTurnover = snapshots.reduce((sum, item) => sum + item.turnover, 0) / Math.max(1, snapshots.length);
    const latest = snapshots[0];
    const earliest = snapshots[snapshots.length - 1];
    return {
      snapshots,
      avgTurnover,
      latestCash: latest?.cash_weight ?? 0,
      firstDate: earliest?.date ?? '',
      lastDate: latest?.date ?? '',
    };
  }, [rebalanceState]);

  const visibleSnapshots = useMemo(() => {
    if (!rebalanceStats) return [];
    return showAllSnapshots ? rebalanceStats.snapshots : rebalanceStats.snapshots.slice(0, 10);
  }, [rebalanceStats, showAllSnapshots]);

  return <Dialog open onOpenChange={open => { if (!open) onClose(); }}>
    <DialogContent className="max-h-[85dvh] overflow-y-auto sm:max-w-3xl [&>button:last-child]:hidden"
      onCloseAutoFocus={event => { event.preventDefault(); origin.current?.focus(); }}>
    <section className="min-w-0" aria-label="Runner detail">
    <header className="flex items-start justify-between gap-3 border-b pb-4">
      <div className="min-w-0"><p className="text-[10px] font-semibold uppercase tracking-[.2em] text-muted-foreground">Research runner</p>
        <DialogTitle className="mt-1 break-all text-lg font-semibold">{entry.runner_id}</DialogTitle>
        <DialogDescription className="mt-1 text-xs text-muted-foreground">Version {entry.runner_version} · model snapshot {projection.manifest.as_of_session}</DialogDescription>
        {projection.scoreboard.first_season?.roles[entry.runner_id] === 'internal_benchmark_racer' && <p className="mt-2 text-xs font-medium">Internal benchmark, also racing · same replay and friction</p>}
        {projection.scoreboard.first_season?.roles[entry.runner_id] === 'strategy_racer' && <p className="mt-2 text-xs font-medium text-info">Independent research challenger · evaluated on common replay</p>}
      </div>
      <button onClick={onClose} className="research-touch min-h-9 rounded-md border px-3 text-xs" aria-label="Close runner detail">Close</button>
    </header>
    {!current && <p role="status" className="py-6 text-sm text-muted-foreground">Verifying runner detail…</p>}
    {current?.error && <div className="mt-4 space-y-3 text-sm"><p role="alert">{current.error}</p><h4 className="font-semibold">Published summary only</h4><p>{entry.thesis_summary || 'No thesis summary published.'}</p></div>}
    {current?.detail && <div className="mt-4 space-y-5 text-sm">
      <div><h4 className="font-semibold">Investment thesis</h4><p className="mt-2 whitespace-pre-wrap leading-relaxed text-muted-foreground">{current.detail.thesis}</p></div>
      <div><h4 className="font-semibold">Selection logic</h4><p className="mt-2 text-muted-foreground">{current.detail.selection_logic.trim() || 'Not documented in this publication.'}</p></div>
      <div><h4 className="font-semibold">Rebalance logic</h4><p className="mt-2 text-muted-foreground">{current.detail.rebalance_logic.trim() || 'Not documented in this publication.'}</p></div>
      <div><h4 className="font-semibold">Published risk and reference comparison</h4>
        <dl className="mt-3 grid grid-cols-2 gap-3 text-xs tabular-nums">
          <div><dt className="text-muted-foreground">Replay drawdown</dt><dd className="mt-1 font-medium">{percent(entry.max_drawdown)}</dd></div>
          <div><dt className="text-muted-foreground">Replay Sharpe</dt><dd className="mt-1 font-medium">{entry.sharpe_ratio.toFixed(2)}</dd></div>
          <div><dt className="text-muted-foreground">Excess vs {projection.manifest.benchmark_symbol === '000300' ? 'CSI 300' : projection.manifest.benchmark_symbol}</dt><dd className="mt-1 font-medium">{percent(entry.excess_vs_qqq)}</dd></div>
          <div><dt className="text-muted-foreground">Excess vs pool</dt><dd className="mt-1 font-medium">{percent(entry.excess_vs_pool)}</dd></div>
        </dl>
        <p className="mt-2 text-[11px] text-muted-foreground">Excess uses the publisher's 1Y period when available, otherwise the full replay; it does not follow the chart window.</p>
      </div>
      <div><h4 className="font-semibold">Hypothetical model weights</h4><p className="mt-1 text-xs text-muted-foreground">Replay cutoff allocations. Governed {market.toUpperCase()} equities link to their price history. These are not account holdings or live targets.</p>
        <dl className="mt-3 grid grid-cols-2 gap-2 text-xs tabular-nums">
          {current.detail.model_weights.map(row => (
            <div key={row.symbol} className="flex justify-between gap-2 rounded-md bg-muted/40 px-3 py-2">
              <dt><HoldingSymbol market={market} symbol={row.symbol} catalog={catalog} /></dt>
              <dd>{percent(row.weight)}</dd>
            </div>
          ))}
          <div className="flex justify-between gap-2 rounded-md bg-muted/40 px-3 py-2"><dt>Cash</dt><dd>{percent(current.detail.cash_weight)}</dd></div>
        </dl>
      </div>

      {/* Localhost-only Rebalance & Weight Evolution Ledger */}
      <div className="rounded-lg border border-border/80 bg-muted/15 p-3.5" data-testid="runner-rebalance-history-section">
        <button
          type="button"
          onClick={() => setRebalanceOpen(open => !open)}
          aria-expanded={rebalanceOpen}
          className="flex w-full items-center justify-between gap-2 text-left text-xs font-semibold text-foreground"
        >
          <span className="flex items-center gap-1.5">
            {rebalanceOpen ? <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" /> : <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />}
            <History className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
            <span>Local rebalance history</span>
          </span>
          <span className="font-mono text-[11px] font-normal text-muted-foreground">
            {rebalanceState.status === 'ready'
              ? `${rebalanceState.history.rebalance_count} rebalances`
              : rebalanceState.status === 'hosted'
                ? 'Localhost only'
                : rebalanceState.status === 'loading'
                  ? 'Verifying…'
                  : 'Not retained'}
          </span>
        </button>

        {rebalanceOpen && (
          <div className="mt-3 space-y-3 text-xs">
            {rebalanceState.status === 'hosted' && (
              <p data-testid="runner-rebalance-hosted" className="text-muted-foreground">
                Rebalance ledger stays on localhost loopback storage. Zero local bridge requests are issued on hosted Pages.
              </p>
            )}
            {rebalanceState.status === 'loading' && (
              <p className="text-muted-foreground">Verifying hash-bound local rebalance ledger…</p>
            )}
            {rebalanceState.status === 'empty' && (
              <p data-testid="runner-rebalance-empty" className="text-muted-foreground">
                {rebalanceState.reason}
              </p>
            )}
            {rebalanceState.status === 'ready' && rebalanceStats && (
              <>
                <div className="flex flex-wrap gap-3 rounded-md border border-border/70 bg-card px-3 py-2 text-[11px] tabular-nums">
                  <span>Rebalances: <strong className="font-mono">{rebalanceState.history.rebalance_count}</strong></span>
                  <span>Avg turnover: <strong className="font-mono">{percent(rebalanceStats.avgTurnover)}</strong></span>
                  <span>Latest cash: <strong className="font-mono">{percent(rebalanceStats.latestCash)}</strong></span>
                  <span className="text-muted-foreground">Span: <span className="font-mono">{rebalanceStats.firstDate} – {rebalanceStats.lastDate}</span></span>
                </div>
                <div className="max-h-64 overflow-auto rounded-md border border-border/70 bg-card">
                  <table className="w-full text-left text-xs tabular-nums" data-testid="runner-rebalance-table">
                    <thead className="sticky top-0 border-b bg-card text-[11px] text-muted-foreground">
                      <tr>
                        <th className="px-2.5 py-2">Date</th>
                        <th className="px-2.5 py-2 text-right">Turnover</th>
                        <th className="px-2.5 py-2 text-right">Cash</th>
                        <th className="px-2.5 py-2">Top weights</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border/60">
                      {visibleSnapshots.map(snap => {
                        const entries = Object.entries(snap.weights).sort((a, b) => b[1] - a[1]);
                        const expanded = Boolean(expandedSnapshotDates[snap.date]);
                        const shown = expanded ? entries : entries.slice(0, 6);
                        const extraCount = entries.length - shown.length;
                        return (
                          <tr key={snap.date} className="align-top">
                            <td className="whitespace-nowrap px-2.5 py-2 font-mono">{snap.date}</td>
                            <td className="whitespace-nowrap px-2.5 py-2 text-right font-mono">{percent(snap.turnover)}</td>
                            <td className="whitespace-nowrap px-2.5 py-2 text-right font-mono">{percent(snap.cash_weight)}</td>
                            <td className="px-2.5 py-2">
                              <div className="flex flex-wrap items-center gap-1.5">
                                {shown.map(([sym, weight]) => (
                                  <span key={sym} className="inline-flex items-center gap-1 rounded bg-muted/50 px-1.5 py-0.5 text-[11px]">
                                    <HoldingSymbol market={market} symbol={sym} catalog={catalog} className="font-mono text-[11px] font-medium" />
                                    <span className="font-mono text-muted-foreground">{percent(weight)}</span>
                                  </span>
                                ))}
                                {extraCount > 0 && (
                                  <button
                                    type="button"
                                    onClick={() => setExpandedSnapshotDates(prev => ({ ...prev, [snap.date]: true }))}
                                    className="rounded border border-border px-1.5 py-0.5 text-[10px] text-muted-foreground hover:bg-muted"
                                  >
                                    +{extraCount} more
                                  </button>
                                )}
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
                {rebalanceStats.snapshots.length > 10 && (
                  <button
                    type="button"
                    onClick={() => setShowAllSnapshots(value => !value)}
                    className="text-[11px] font-medium text-primary underline underline-offset-2"
                  >
                    {showAllSnapshots
                      ? 'Show latest 10 rebalances'
                      : `Show all ${rebalanceStats.snapshots.length} rebalances`}
                  </button>
                )}
              </>
            )}
          </div>
        )}
      </div>

      <div><h4 className="font-semibold">Monthly rank history</h4><div className="mt-2 max-h-48 overflow-auto">
        <table className="w-full text-left text-xs tabular-nums"><thead><tr className="text-muted-foreground"><th className="py-2">Month</th><th>Rank</th><th>Points</th><th>Net return</th></tr></thead>
          <tbody>{current.detail.monthly_ranks.map(row => <tr key={row.month} className="border-t"><td className="py-2">{row.month}</td><td>{row.rank} / {row.total_runners}</td><td>{projection.scoreboard.first_season ? row.points_earned.toFixed(2) : row.points_earned}</td><td>{percent(row.monthly_net_return)}</td></tr>)}</tbody>
        </table>
      </div></div>
      <p className="text-xs text-muted-foreground">{projection.scoreboard.first_season ? 'Q ledger retained locally and hash-bound to this release; raw ledger chunks are not browser artifacts. Monthly points remain provisional. Measured indicator associations are not published.' : 'Rebalance ledger and measured indicator associations: not published in this contract.'}</p>
      <ul className="space-y-2 border-t pt-4 text-xs leading-relaxed text-muted-foreground">{current.detail.limitations.map(line => <li key={line}>{line}</li>)}</ul>
    </div>}
  </section></DialogContent></Dialog>;
}
