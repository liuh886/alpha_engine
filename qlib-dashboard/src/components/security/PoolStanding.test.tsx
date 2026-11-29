import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import type { SecurityEvidence } from '@/lib/security-evidence';
import { STOCK_RANKING_PERIODS, type StockRankingMarket } from '@/lib/stock-rankings';
import { PoolStanding } from './PoolStanding';

const boundary = {
  schema_version: 'stock_rankings_projection_v1',
  view: 'stock_rankings_v1',
  research_only: true,
  trade_ready: false,
  periods: [...STOCK_RANKING_PERIODS],
};

function cells(value: number | null, reason: string | null = null) {
  return Object.fromEntries(STOCK_RANKING_PERIODS.map(period => [period, { value, reason }]));
}

function rankingRow(symbol: string, value: number | null, asOf = '2026-11-13', reason: string | null = null) {
  return {
    symbol,
    name: symbol,
    as_of: asOf,
    cutoff: '2026-11-13',
    returns: cells(value, reason),
  };
}

function projection(market: StockRankingMarket, rows: unknown[]) {
  return { ...boundary, market, cutoff: '2026-11-13', rows };
}

function stubFetch(payload: unknown, status = 200) {
  const fetchMock = vi.fn(async (_input: RequestInfo | URL) => ({
    ok: status >= 200 && status < 300,
    status,
    text: async () => typeof payload === 'string' ? payload : JSON.stringify(payload),
  }));
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function evidence(overrides: Partial<SecurityEvidence> = {}): SecurityEvidence {
  return {
    market: 'us',
    symbol: 'AAPL',
    name: 'Apple',
    cutoff: '2026-11-19',
    source_sha256: 'a'.repeat(64),
    provider_manifest_sha256: 'b'.repeat(64),
    bars: [{ time: '2026-11-19', open: 100, high: 101, low: 99, close: 100, volume: 10 }],
    events: [],
    bindings: [],
    roles: ['selected_pool_candidate'],
    benchmark: 'QQQ',
    formal_event_count: 7,
    ...overrides,
  };
}

const usRows = [
  rankingRow('NVDA', 0.3),
  rankingRow('AAPL', 0.2),
  rankingRow('MSFT', 0.1),
];

afterEach(() => { vi.unstubAllGlobals(); });

describe('instrument selected-pool standing', () => {
  it('shows a candidate’s rank, percentile and formal event count from same-market data', async () => {
    const fetchMock = stubFetch(projection('us', usRows));
    render(<PoolStanding evidence={evidence()} />);

    expect(screen.getByTestId('pool-standing-membership')).toHaveTextContent('Selected pool candidate');
    expect(screen.getByTestId('pool-formal-events')).toHaveTextContent('7');

    expect(await screen.findByTestId('pool-rank-1m')).toHaveTextContent('2 of 3');
    expect(screen.getByTestId('pool-percentile-1m')).toHaveTextContent('50th percentile');
    expect(screen.getByTestId('pool-rank-1w')).toHaveTextContent('2 of 3');
    expect(screen.getByTestId('pool-ranking-cutoff')).toHaveTextContent('2026-11-13');
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(String(fetchMock.mock.calls[0][0])).toContain('data/stock-rankings/us.json');
  });

  it('names a benchmark as outside the selected pool and never assigns a rank', async () => {
    stubFetch(projection('us', usRows));
    render(<PoolStanding evidence={evidence({ symbol: 'QQQ', name: 'QQQ', roles: ['benchmark', 'formal_traded'], formal_event_count: 48 })} />);

    expect(screen.getByTestId('pool-standing-membership')).toHaveTextContent('Market benchmark');
    expect(screen.getByText('Benchmark context, not a selected-pool candidate.')).toBeInTheDocument();
    const absent = await screen.findByTestId('pool-standing-absent');
    expect(absent).toHaveTextContent('not in the published US selected-pool ranking');
    expect(absent).toHaveTextContent('No rank or percentile is assigned');
    expect(screen.queryByTestId('pool-rank-1m')).not.toBeInTheDocument();
    expect(screen.getByTestId('pool-formal-events')).toHaveTextContent('48');
  });

  it('names an auxiliary reference explicitly outside the selected pool', async () => {
    stubFetch(projection('us', usRows));
    render(<PoolStanding evidence={evidence({ symbol: 'SPX', name: 'S&P 500', roles: ['formal_auxiliary'], formal_event_count: null })} />);

    expect(screen.getByTestId('pool-standing-membership')).toHaveTextContent('Governed reference');
    expect(screen.getByText('Auxiliary comparison context, not a selected-pool candidate.')).toBeInTheDocument();
    expect(await screen.findByTestId('pool-standing-absent')).toHaveTextContent('not in the published US selected-pool ranking');
    expect(screen.getByTestId('pool-formal-events')).toHaveTextContent('Not published');
  });

  it('states an unavailable ranking source without inventing a rank', async () => {
    stubFetch('', 404);
    render(<PoolStanding evidence={evidence()} />);

    const unavailable = await screen.findByTestId('pool-standing-unavailable');
    expect(unavailable).toHaveTextContent('Selected-pool ranking unavailable');
    expect(unavailable).toHaveTextContent('No rank is substituted');
    expect(screen.queryByTestId('pool-rank-1m')).not.toBeInTheDocument();
  });

  it('states a horizon-specific reason while still ranking a present symbol', async () => {
    stubFetch(projection('us', [
      rankingRow('NVDA', 0.3),
      { ...rankingRow('AAPL', null, '2026-11-13', 'Only 1 observation in the 1M window.'), returns: {
        ...cells(0.2), '1m': { value: null, reason: 'Only 1 observation in the 1M window.' },
      } },
    ]));
    render(<PoolStanding evidence={evidence()} />);

    expect(await screen.findByTestId('pool-rank-1w')).toHaveTextContent('2 of 2');
    expect(screen.getByTestId('pool-standing-rankings')).toHaveTextContent('No measured 1M return is published for this instrument');
    expect(screen.queryByTestId('pool-rank-1m')).not.toBeInTheDocument();
  });

  it('reads only the instrument’s own market projection', async () => {
    const fetchMock = stubFetch(projection('cn', [rankingRow('000001', 0.4)]));
    render(<PoolStanding evidence={evidence({
      market: 'cn', symbol: '000001', name: 'Ping An Bank', benchmark: '000300',
    })} />);

    expect(await screen.findByTestId('pool-rank-1m')).toHaveTextContent('1 of 1');
    expect(String(fetchMock.mock.calls[0][0])).toContain('data/stock-rankings/cn.json');
    expect(String(fetchMock.mock.calls[0][0])).not.toContain('us.json');
  });
});
