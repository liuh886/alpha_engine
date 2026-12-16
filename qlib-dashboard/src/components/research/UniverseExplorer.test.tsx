import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { UniverseExplorer } from './UniverseExplorer';
import type { SecurityCatalog } from '@/lib/security-evidence';
import type { StockRankingsProjection } from '@/lib/stock-rankings';
import type { LiveSystemHealth } from '@/lib/system-health';

const SHA64 = 'c'.repeat(64);

function makeCatalog(market: 'us' | 'cn'): SecurityCatalog {
  if (market === 'us') {
    return {
      market: 'us',
      cutoff: '2026-11-19',
      provider_manifest_sha256: SHA64,
      formal_bindings: [],
      benchmark: 'QQQ',
      symbols: [
        {
          symbol: 'AAPL',
          name: 'AAPL',
          instrument_id: 'us:AAPL',
          path: 'symbols/AAPL.json',
          sha256: SHA64,
          source_sha256: SHA64,
          source_instruments: [],
          roles: ['selected_pool_candidate'],
          formal_event_count: 0,
        },
        {
          symbol: 'NVDA',
          name: 'NVDA',
          instrument_id: 'us:NVDA',
          path: 'symbols/NVDA.json',
          sha256: SHA64,
          source_sha256: SHA64,
          source_instruments: ['NVDA'],
          roles: ['selected_pool_candidate', 'formal_traded'],
          formal_event_count: 10,
        },
        {
          symbol: 'SBGSY',
          name: 'SBGSY',
          instrument_id: 'us:SBGSY',
          path: 'symbols/SBGSY.json',
          sha256: SHA64,
          source_sha256: SHA64,
          source_instruments: ['SBGSY'],
          roles: ['selected_pool_candidate', 'formal_traded'],
          formal_event_count: 2,
        },
        {
          symbol: 'QQQ',
          name: 'QQQ',
          instrument_id: 'us:QQQ',
          path: 'symbols/QQQ.json',
          sha256: SHA64,
          source_sha256: SHA64,
          source_instruments: ['QQQ'],
          roles: ['benchmark', 'formal_traded'],
          formal_event_count: 48,
        },
      ],
    };
  }
  return {
    market: 'cn',
    cutoff: '2026-11-27',
    provider_manifest_sha256: SHA64,
    formal_bindings: [],
    benchmark: '000300',
    symbols: [
      {
        symbol: '002594',
        name: 'BYD',
        instrument_id: 'cn:002594',
        path: 'symbols/002594.json',
        sha256: SHA64,
        source_sha256: SHA64,
        source_instruments: ['002594', 'BYD'],
        roles: ['selected_pool_candidate', 'formal_traded'],
        formal_event_count: 115,
      },
      {
        symbol: '301309',
        name: '301309',
        instrument_id: 'cn:301309',
        path: 'symbols/301309.json',
        sha256: SHA64,
        source_sha256: SHA64,
        source_instruments: [],
        roles: ['selected_pool_candidate'],
        formal_event_count: 0,
      },
      {
        symbol: '000300',
        name: '000300',
        instrument_id: 'cn:000300',
        path: 'symbols/000300.json',
        sha256: SHA64,
        source_sha256: SHA64,
        source_instruments: [],
        roles: ['benchmark'],
        formal_event_count: 0,
      },
    ],
  };
}

function makeRankings(market: 'us' | 'cn'): StockRankingsProjection {
  if (market === 'us') {
    return {
      market: 'us',
      cutoff: '2026-11-19',
      rows: [
        {
          symbol: 'AAPL',
          name: 'AAPL',
          asOf: '2026-11-19',
          cutoff: '2026-11-19',
          returns: {
            '1w': { value: 0.01, reason: null },
            '1m': { value: -0.05, reason: null },
            '3m': { value: 0.04, reason: null },
            '1y': { value: 0.15, reason: null },
          },
        },
        {
          symbol: 'NVDA',
          name: 'NVDA',
          asOf: '2026-11-19',
          cutoff: '2026-11-19',
          returns: {
            '1w': { value: 0.05, reason: null },
            '1m': { value: 0.18, reason: null },
            '3m': { value: 0.35, reason: null },
            '1y': { value: 0.85, reason: null },
          },
        },
        {
          symbol: 'SBGSY',
          name: 'SBGSY',
          asOf: '2026-11-19',
          cutoff: '2026-11-19',
          returns: {
            '1w': { value: -0.02, reason: null },
            '1m': { value: 0.02, reason: null },
            '3m': { value: 0.08, reason: null },
            '1y': { value: 0.12, reason: null },
          },
        },
      ],
    };
  }
  return {
    market: 'cn',
    cutoff: '2026-11-27',
    rows: [
      {
        symbol: '002594',
        name: 'BYD',
        asOf: '2026-11-27',
        cutoff: '2026-11-27',
        returns: {
          '1w': { value: 0.03, reason: null },
          '1m': { value: 0.11, reason: null },
          '3m': { value: 0.22, reason: null },
          '1y': { value: 0.42, reason: null },
        },
      },
      {
        symbol: '301309',
        name: '301309',
        asOf: '2026-11-27',
        cutoff: '2026-11-27',
        returns: {
          '1w': { value: -0.04, reason: null },
          '1m': { value: -0.09, reason: null },
          '3m': { value: -0.12, reason: null },
          '1y': { value: 0.01, reason: null },
        },
      },
    ],
  };
}

function makeHealth(): LiveSystemHealth {
  return {
    status: 'current',
    deploymentStatus: 'not_applicable',
    message: 'ok',
    health: {
      schema_version: '1.0.0',
      generated_at: '2026-11-27T00:00:00Z',
      state: 'current',
      markets: [],
      strategies: [],
      deployment: {
        state: 'not_applicable',
        expected_commit_sha: null,
        workflow_run_id: null,
        live_acceptance: 'verified_after_deployment',
        receipt: 'deployment.json',
      },
      model_data: {
        state: 'scoped_blocked',
        scope: 'research_training_profiles',
        evidence_cutoff: '2026-11-27',
        bundle_id: SHA64,
        summary: {
          component_count: 2,
          ready_component_count: 0,
          partial_component_count: 2,
          blocked_component_count: 0,
          ready_training_profile_count: 1,
          blocked_training_profile_count: 1,
        },
        components: [
          {
            component_id: 'fundamentals.us_selected_equities_v2',
            market: 'us',
            kind: 'fundamental_coverage',
            status: 'partial',
            evidence_cutoff: '2026-11-10',
            ready_symbols: 86,
            total_symbols: 87,
            missing_symbols: ['SBGSY'],
            blocker_reasons: ['identity_missing:1'],
          },
          {
            component_id: 'fundamentals.cn_selected_equities_v3',
            market: 'cn',
            kind: 'fundamental_coverage',
            status: 'partial',
            evidence_cutoff: '2026-11-10',
            ready_symbols: 129,
            total_symbols: 130,
            missing_symbols: ['301309'],
            blocker_reasons: ['provider_missing:1'],
          },
        ],
        profiles: [
          {
            profile_id: 'us_selected_alpha158_v1',
            market: 'us',
            pool_id: 'us_selected_equities_v2',
            status: 'blocked',
            blockers: ['component:factors.qlib_alpha158.panel.us.v1:required_component_missing'],
          },
          {
            profile_id: 'cn_selected_alpha158_v1',
            market: 'cn',
            pool_id: 'cn_selected_equities_v3',
            status: 'ready',
            blockers: [],
          },
        ],
      },
      research_only: true,
      trade_ready: false,
    },
  };
}

describe('UniverseExplorer', () => {
  it('enforces single-market isolation, supports Top/Bottom sorting, reference inclusion, and filters', async () => {
    const loadCatalog = vi.fn(async (market: 'us' | 'cn') => makeCatalog(market));
    const loadRankings = vi.fn(async (market: 'us' | 'cn') => makeRankings(market));
    const loadHealth = vi.fn(async () => makeHealth());
    const loadLocalReadiness = vi.fn().mockResolvedValue({ mode: 'hosted', available: false });

    render(
      <MemoryRouter>
        <UniverseExplorer
          loadCatalog={loadCatalog}
          loadRankings={loadRankings}
          loadHealth={loadHealth}
          loadLocalReadiness={loadLocalReadiness}
        />
      </MemoryRouter>,
    );

    // Initially loads only US candidates (3 rows, QQQ reference excluded by default).
    await waitFor(() => {
      expect(screen.getByTestId('universe-row-us-NVDA')).toBeInTheDocument();
    });
    expect(screen.getByTestId('universe-row-us-AAPL')).toBeInTheDocument();
    expect(screen.getByTestId('universe-row-us-SBGSY')).toBeInTheDocument();
    expect(screen.queryByTestId('universe-row-us-QQQ')).not.toBeInTheDocument();
    expect(screen.queryByTestId('universe-row-cn-002594')).not.toBeInTheDocument();

    // Top sort puts NVDA (+18.0%) first; Bottom sort puts AAPL (-5.0%) first.
    const rowsBefore = screen.getAllByTestId(/^universe-row-us-/);
    expect(rowsBefore[0]).toHaveAttribute('data-testid', 'universe-row-us-NVDA');

    fireEvent.click(screen.getByTestId('universe-sort-bottom'));
    const rowsBottom = screen.getAllByTestId(/^universe-row-us-/);
    expect(rowsBottom[0]).toHaveAttribute('data-testid', 'universe-row-us-AAPL');

    // Include references reveals QQQ clearly role-badged.
    fireEvent.click(screen.getByTestId('universe-include-references'));
    expect(screen.getByTestId('universe-row-us-QQQ')).toHaveAttribute('data-role', 'benchmark');
    expect(screen.getByTestId('universe-link-us-QQQ')).toHaveAttribute('href', '/securities/us/QQQ');

    // Data gap filter isolates SBGSY.
    fireEvent.click(screen.getByTestId('universe-filter-gap'));
    expect(screen.getByTestId('universe-row-us-SBGSY')).toBeInTheDocument();
    expect(screen.queryByTestId('universe-row-us-AAPL')).not.toBeInTheDocument();

    // US indicators show VIX; US profile shows us_selected_alpha158_v1 blocked.
    const panel = screen.getByTestId('universe-indicators-panel');
    expect(panel).toHaveTextContent('US VIX');
    expect(panel).not.toHaveTextContent('CN RDI');
    expect(screen.getByTestId('universe-profile-us_selected_alpha158_v1')).toHaveTextContent('Blocked');

    // Switch strictly to CN 130: no US rows remain, CN indicators never show US VIX.
    fireEvent.click(screen.getByTestId('universe-market-cn'));
    await waitFor(() => {
      expect(screen.getByTestId('universe-row-cn-002594')).toBeInTheDocument();
    });
    expect(screen.queryByTestId('universe-row-us-NVDA')).not.toBeInTheDocument();
    expect(screen.getByTestId('universe-link-cn-002594')).toHaveAttribute('href', '/securities/cn/002594');
    expect(screen.getByTestId('universe-indicators-panel')).not.toHaveTextContent('US VIX');
    expect(screen.getByTestId('universe-indicators-panel')).toHaveTextContent('CN RDI (reserved)');
    expect(screen.getByTestId('universe-profile-cn_selected_alpha158_v1')).toHaveTextContent('Ready');
  });
});
