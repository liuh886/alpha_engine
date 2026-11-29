import { useEffect, useMemo, useState } from 'react';
import type { SecurityEvidence } from '@/lib/security-evidence';
import {
  STOCK_RANKING_MARKET_LABELS,
  STOCK_RANKING_PERIODS,
  formatStockRankingPeriod,
  parseStockRankingsProjection,
  rankPositionFor,
  type RankPosition,
  type StockRankingMarket,
  type StockRankingsProjection,
} from '@/lib/stock-rankings';
import { cn } from '@/lib/utils';

/**
 * Cross-sectional standing for the instrument detail page. It reads only the
 * same-market published ranking projection and repeats the governed catalog
 * roles/count already loaded with the instrument. Nothing is fetched from
 * another market, and an absent symbol or horizon is stated with its reason
 * rather than assigned a borrowed rank.
 */

type RankingsState =
  | { status: 'loading' }
  | { status: 'ready'; projection: StockRankingsProjection }
  | { status: 'unavailable'; reason: string };

const rankingsRoot = () => `${import.meta.env.BASE_URL}data/stock-rankings/`;

interface PoolMembership {
  label: string;
  reason: string | null;
}

function poolMembership(roles: readonly string[]): PoolMembership {
  const governed = new Set(roles);
  if (governed.has('selected_pool_candidate')) {
    return { label: 'Selected pool candidate', reason: null };
  }
  if (governed.has('benchmark')) {
    return {
      label: 'Market benchmark',
      reason: 'Benchmark context, not a selected-pool candidate.',
    };
  }
  if (governed.has('formal_auxiliary') || governed.has('comparison_reference')) {
    return {
      label: 'Governed reference',
      reason: 'Auxiliary comparison context, not a selected-pool candidate.',
    };
  }
  return {
    label: 'Unclassified instrument',
    reason: 'The catalog publishes no selected-pool candidate role for this instrument.',
  };
}

function formatPercentile(value: number): string {
  const rounded = Math.round(value);
  const tens = rounded % 100;
  const suffix = tens >= 11 && tens <= 13
    ? 'th'
    : rounded % 10 === 1
      ? 'st'
      : rounded % 10 === 2
        ? 'nd'
        : rounded % 10 === 3
          ? 'rd'
          : 'th';
  return `${rounded}${suffix}`;
}

function formatReturn(value: number): string {
  const percent = value * 100;
  const sign = percent > 0 ? '+' : '';
  return `${sign}${percent.toFixed(1)}%`;
}

function HorizonCell({ position }: { position: RankPosition }) {
  if (!position.present) {
    return <span className="text-muted-foreground">{position.reason}</span>;
  }
  return (
    <span className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
      <span
        data-testid={`pool-rank-${position.period}`}
        className="font-mono text-sm font-semibold tabular-nums"
      >
        {position.rank} of {position.total}
      </span>
      <span
        data-testid={`pool-percentile-${position.period}`}
        className="text-[11px] text-muted-foreground"
      >
        {formatPercentile(position.percentile)} percentile
      </span>
      <span
        className={cn(
          'font-mono text-[11px] tabular-nums',
          position.value > 0 ? 'text-positive' : position.value < 0 ? 'text-negative' : 'text-muted-foreground',
        )}
      >
        {formatReturn(position.value)}
      </span>
    </span>
  );
}

export function PoolStanding({ evidence }: { evidence: SecurityEvidence }) {
  const market: StockRankingMarket = evidence.market;
  const [state, setState] = useState<RankingsState>({ status: 'loading' });
  const membership = useMemo(() => poolMembership(evidence.roles), [evidence.roles]);

  useEffect(() => {
    let active = true;
    setState({ status: 'loading' });
    const url = `${rankingsRoot()}${market}.json`;
    void fetch(url, { cache: 'no-cache' })
      .then(async response => {
        if (!response.ok) throw new Error(`the ${market.toUpperCase()} ranking source is unavailable (${response.status}).`);
        return parseStockRankingsProjection(JSON.parse(await response.text()), market);
      })
      .then(projection => { if (active) setState({ status: 'ready', projection }); })
      .catch(error => {
        if (active) {
          setState({
            status: 'unavailable',
            reason: error instanceof Error ? error.message : String(error),
          });
        }
      });
    return () => { active = false; };
  }, [market]);

  const projection = state.status === 'ready' ? state.projection : null;
  const ranked =
    projection !== null && projection.rows.some(row => row.symbol === evidence.symbol);
  const positions = useMemo(
    () => (projection && ranked
      ? STOCK_RANKING_PERIODS.map(period => rankPositionFor(projection, evidence.symbol, period))
      : null),
    [projection, ranked, evidence.symbol],
  );
  const absent = projection && !ranked
    ? rankPositionFor(projection, evidence.symbol, STOCK_RANKING_PERIODS[0])
    : null;
  const absentReason = absent && !absent.present ? absent.reason : null;

  return (
    <section
      className="research-surface p-4 sm:p-5"
      aria-label="Selected-pool standing"
      data-testid="security-pool-standing"
    >
      <h2 className="ae-section-title">Selected-pool standing</h2>
      <p className="mt-1 text-[11px] leading-4 text-muted-foreground">
        Published {STOCK_RANKING_MARKET_LABELS[market]} selected-pool and formal-event context. Rank and
        percentile are display-only cross-sectional position, not a signal or recommendation.
      </p>

      <dl className="mt-3 grid gap-3 sm:grid-cols-2">
        <div>
          <dt className="ae-metric-label">Pool membership</dt>
          <dd data-testid="pool-standing-membership" className="mt-1 text-sm font-semibold">
            {membership.label}
          </dd>
          {membership.reason && (
            <p className="mt-0.5 text-[11px] leading-4 text-muted-foreground">{membership.reason}</p>
          )}
        </div>
        <div>
          <dt className="ae-metric-label">Formal model events</dt>
          <dd data-testid="pool-formal-events" className="mt-1 font-mono text-sm font-semibold tabular-nums">
            {evidence.formal_event_count == null ? 'Not published' : evidence.formal_event_count}
          </dd>
          <p className="mt-0.5 text-[11px] leading-4 text-muted-foreground">
            {evidence.formal_event_count == null
              ? 'This catalog does not publish a formal event count for the instrument.'
              : 'Retained formal model events in this instrument’s published history.'}
          </p>
        </div>
      </dl>

      <div className="mt-4" data-testid="pool-standing-rankings">
        {state.status === 'loading' && (
          <p className="text-xs text-muted-foreground" data-testid="pool-standing-loading">
            Loading published {STOCK_RANKING_MARKET_LABELS[market]} selected-pool rankings…
          </p>
        )}
        {state.status === 'unavailable' && (
          <p role="status" className="rounded-md border border-dashed p-2 text-xs leading-5 text-muted-foreground" data-testid="pool-standing-unavailable">
            Selected-pool ranking unavailable: {state.reason} No rank is substituted.
          </p>
        )}
        {state.status === 'ready' && absentReason && (
          <p
            role="status"
            className="rounded-md border border-dashed p-2 text-xs leading-5 text-muted-foreground"
            data-testid="pool-standing-absent"
          >
            {absentReason} No rank or percentile is assigned for this instrument.
          </p>
        )}
        {state.status === 'ready' && positions && (
          <>
            <p className="text-[11px] leading-4 text-muted-foreground">
              Ranking cutoff <span data-testid="pool-ranking-cutoff" className="font-mono">{state.projection.cutoff}</span>
              {' '}· percentile is the share of measured pool entries ranked below this instrument (100th = top).
            </p>
            <table aria-label="Selected-pool rank by horizon" className="ae-data-table mt-2 min-w-full text-left">
              <thead>
                <tr>
                  <th className="whitespace-nowrap">Horizon</th>
                  <th>Rank · percentile · published return</th>
                </tr>
              </thead>
              <tbody>
                {positions.map(position => (
                  <tr key={position.period} className="align-top">
                    <td className="whitespace-nowrap font-mono text-[11px]">
                      {formatStockRankingPeriod(position.period)}
                    </td>
                    <td>
                      <HorizonCell position={position} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
      </div>
    </section>
  );
}
