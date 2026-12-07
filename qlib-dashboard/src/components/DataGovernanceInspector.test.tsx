import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { DataGovernanceInspector } from './DataGovernanceInspector';
import type { LocalDataReadinessSummary } from '@/lib/local-research-bridge';
import type { SecurityCatalog } from '@/lib/security-evidence';
import type { SystemHealthSnapshot } from '@/lib/system-health';

const SHA64 = 'a'.repeat(64);

function makePublicModelData(): SystemHealthSnapshot['model_data'] {
  return {
    state: 'scoped_blocked',
    scope: 'research_training_profiles',
    evidence_cutoff: '2026-11-27',
    bundle_id: SHA64,
    summary: {
      component_count: 3,
      ready_component_count: 1,
      partial_component_count: 2,
      blocked_component_count: 0,
      ready_training_profile_count: 1,
      blocked_training_profile_count: 1,
      scoped_blocked_training_profile_count: 1,
    },
    ready_training_profiles: ['cn_selected_alpha158_v1'],
    blocked_training_profiles: ['us_selected_alpha158_v1'],
    scoped_blocked_training_profiles: ['us_selected_alpha158_v1'],
    components: [
      {
        component_id: 'fundamentals.us_selected_equities_v2',
        market: 'us',
        kind: 'fundamental_coverage',
        status: 'partial',
        evidence_cutoff: '2026-11-10',
        ready_symbols: 86,
        total_symbols: 87,
        missing_symbols: ['SBGSY', 'UNLISTED_X'],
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
      {
        component_id: 'prices.cn_selected_equities_v3',
        market: 'cn',
        kind: 'selected_pool_prices',
        status: 'ready',
        evidence_cutoff: '2026-11-27',
        ready_symbols: 130,
        total_symbols: 130,
        missing_symbols: [],
        blocker_reasons: [],
      },
    ],
    profiles: [
      {
        profile_id: 'cn_selected_alpha158_v1',
        market: 'cn',
        pool_id: 'cn_selected_equities_v3',
        status: 'ready',
        blockers: [],
      },
      {
        profile_id: 'us_selected_alpha158_v1',
        market: 'us',
        pool_id: 'us_selected_equities_v2',
        status: 'blocked',
        blockers: ['component:factors.qlib_alpha158.panel.us.v1:required_component_missing'],
      },
    ],
  };
}

function makeCatalog(market: 'us' | 'cn', symbols: string[]): SecurityCatalog {
  return {
    market,
    cutoff: '2026-11-27',
    provider_manifest_sha256: SHA64,
    formal_bindings: [],
    benchmark: market === 'us' ? 'QQQ' : '000300',
    symbols: symbols.map((symbol) => ({
      symbol,
      name: symbol,
      instrument_id: `${market}:${symbol}`,
      path: `symbols/${symbol}.json`,
      sha256: SHA64,
      source_sha256: SHA64,
      source_instruments: [symbol],
      roles: ['selected_pool_candidate'],
      formal_event_count: 0,
    })),
  };
}

function makeLocalSummary(): LocalDataReadinessSummary {
  return {
    schema_version: '1.0',
    research_only: true,
    trade_ready: false,
    bundle_id: SHA64,
    built_at: '2026-11-27T18:37:35+00:00',
    evidence_cutoff: '2026-11-27',
    readiness: {
      built_at: '2026-11-27T18:37:35+00:00',
      bundle_id: SHA64,
      evidence_cutoff: '2026-11-27',
      schema_version: '1.1',
      research_only: true,
      trade_ready: false,
      source_receipts: [{ path: 'sources/governed-source-receipt.json', sha256: SHA64, source_ids: ['us_events'] }],
      summary: {
        component_count: 1,
        ready_component_count: 0,
        partial_component_count: 1,
        blocked_component_count: 0,
        ready_training_profiles: ['cn_selected_alpha158_v1'],
        blocked_training_profiles: ['us_selected_alpha158_v1'],
      },
    },
    components: [
      {
        component_id: 'fundamentals.us_selected_equities_v2',
        component_kind: 'fundamental_coverage',
        market: 'us',
        pool_id: 'us_selected_equities_v2',
        status: 'partial',
        evidence_cutoff: '2026-11-10',
        first_date: '2009-06-04',
        last_date: '2026-11-10',
        expected_symbol_count: 87,
        ready_symbol_count: 86,
        coverage_ratio: 86 / 87,
        missing_symbols: ['SBGSY'],
        invalid_symbols: [],
        quarantined_symbols: [],
        not_yet_applicable_symbols: [],
        providers: ['SEC_COMPANYFACTS'],
        details: {},
        research_only: true,
        trade_ready: false,
      },
    ],
    training_profiles: [
      {
        profile_id: 'us_selected_alpha158_v1',
        market: 'us',
        candidate_pool_id: 'us_selected_equities_v2',
        candidate_count: 87,
        references: ['QQQ'],
        status: 'blocked',
        failed_gates: ['factors.qlib_alpha158.panel.us.v1'],
        required_components: [
          {
            component_id: 'factors.qlib_alpha158.panel.us.v1',
            accepted_statuses: ['ready'],
            allow_not_yet_applicable: false,
            applicable_coverage_ratio: null,
            coverage_basis: 'all_symbols',
            minimum_coverage_ratio: 1,
            gate_status: 'blocked',
            gate_reasons: ['component_missing'],
            observed: null,
          },
        ],
        research_only: true,
        trade_ready: false,
      },
    ],
    governed_source_receipt: {
      schema_version: '1.0',
      repository: 'liuh886/alpha_engine',
      research_only: true,
      trade_ready: false,
      sources: [
        {
          source_id: 'us_events',
          source_kind: 'selected_pool_events',
          market: 'us',
          pool_id: 'us_selected_equities_v2',
          evidence_cutoff: '2026-11-10',
          retrieval_method: 'durable_release',
          artifact_digest: `sha256:${SHA64}`,
          research_only: true,
          trade_ready: false,
        },
      ],
    },
  };
}

describe('DataGovernanceInspector', () => {
  it('renders public snapshot cleanly on hosted origins and links only catalog-verified missing symbols', async () => {
    const loadLocal = vi.fn().mockResolvedValue({ mode: 'hosted', available: false });
    const loadCatalog = vi.fn(async (market: 'us' | 'cn') =>
      market === 'us' ? makeCatalog('us', ['SBGSY', 'AAPL']) : makeCatalog('cn', ['301309']),
    );

    render(
      <MemoryRouter>
        <DataGovernanceInspector
          modelData={makePublicModelData()}
          loadLocal={loadLocal}
          loadCatalog={loadCatalog}
        />
      </MemoryRouter>,
    );

    expect(screen.getByTestId('governance-overall-state')).toHaveTextContent('Scoped blocked');
    expect(screen.getByTestId('governance-source-mode')).toHaveTextContent('Published snapshot');
    expect(screen.getByTestId('governance-components-kpi')).toHaveTextContent('1/3');
    expect(screen.getByTestId('governance-ready-profiles-kpi')).toHaveTextContent('1');
    expect(screen.getByTestId('governance-blocked-profiles-kpi')).toHaveTextContent('1');

    // Catalog-verified missing symbol links to its market route; uncataloged stays plain text.
    const sbgsyLink = await screen.findByTestId('governance-symbol-link-us-SBGSY');
    expect(sbgsyLink).toHaveAttribute('href', '/securities/us/SBGSY');
    const cnLink = await screen.findByTestId('governance-symbol-link-cn-301309');
    expect(cnLink).toHaveAttribute('href', '/securities/cn/301309');
    expect(screen.getByTestId('governance-symbol-plain-us-UNLISTED_X').tagName).toBe('SPAN');

    // Filter by market.
    fireEvent.click(screen.getByTestId('governance-market-us'));
    expect(screen.getByTestId('governance-component-fundamentals.us_selected_equities_v2')).toBeInTheDocument();
    expect(screen.queryByTestId('governance-component-fundamentals.cn_selected_equities_v3')).not.toBeInTheDocument();

    // Switch to Training profiles and verify us_selected_alpha158_v1 is honestly marked Blocked.
    fireEvent.click(screen.getByTestId('governance-market-all'));
    fireEvent.click(screen.getByTestId('governance-tab-profiles'));
    expect(screen.getByTestId('governance-profile-status-us_selected_alpha158_v1')).toHaveTextContent('Blocked');
    expect(screen.getByTestId('governance-profile-us_selected_alpha158_v1')).toHaveTextContent(
      'factors.qlib_alpha158.panel.us.v1',
    );
    expect(screen.getByTestId('governance-profile-status-cn_selected_alpha158_v1')).toHaveTextContent('Ready');
    expect(screen.queryByTestId('governance-tab-sources')).not.toBeInTheDocument();
  });

  it('enriches with Local full audit and governed source receipts when localhost bridge succeeds', async () => {
    const loadLocal = vi.fn().mockResolvedValue({
      mode: 'local',
      available: true,
      data: makeLocalSummary(),
    });
    const loadCatalog = vi.fn(async () => makeCatalog('us', ['SBGSY']));

    render(
      <MemoryRouter>
        <DataGovernanceInspector
          modelData={makePublicModelData()}
          loadLocal={loadLocal}
          loadCatalog={loadCatalog}
        />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByTestId('governance-source-mode')).toHaveTextContent('Local full audit');
    });

    expect(screen.getByText('SEC_COMPANYFACTS')).toBeInTheDocument();
    expect(screen.getByTestId('governance-tab-sources')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('governance-tab-sources'));
    expect(screen.getByTestId('governance-source-us_events')).toHaveTextContent('durable_release');
  });

  it('renders nothing when modelData is null and local readiness is unavailable', () => {
    const loadLocal = vi.fn().mockResolvedValue({ mode: 'hosted', available: false });
    const { container } = render(
      <MemoryRouter>
        <DataGovernanceInspector modelData={null} loadLocal={loadLocal} />
      </MemoryRouter>,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('handles partial/malformed modelData without summary or optional arrays without crashing', () => {
    const loadLocal = vi.fn().mockResolvedValue({ mode: 'hosted', available: false });
    const malformed = {
      state: 'scoped_blocked',
      scope: 'research_training_profiles',
      evidence_cutoff: null,
      bundle_id: null,
      components: [
        {
          component_id: 'prices.us_selected_equities_v2',
          market: 'us',
          kind: 'selected_pool_prices',
          status: 'ready',
          evidence_cutoff: '2026-11-19',
          ready_symbols: 87,
          total_symbols: 87,
        },
      ],
      profiles: [
        {
          profile_id: 'us_selected_alpha158_v1',
          market: 'us',
          pool_id: 'us_selected_equities_v2',
          status: 'blocked',
        },
      ],
    } as unknown as SystemHealthSnapshot['model_data'];

    render(
      <MemoryRouter>
        <DataGovernanceInspector modelData={malformed} loadLocal={loadLocal} />
      </MemoryRouter>,
    );

    expect(screen.getByTestId('data-governance-inspector')).toBeInTheDocument();
    expect(screen.getByTestId('governance-components-kpi')).toHaveTextContent('1/1');
    expect(screen.getByTestId('governance-ready-profiles-kpi')).toHaveTextContent('0');
    expect(screen.getByTestId('governance-blocked-profiles-kpi')).toHaveTextContent('1');
  });
});
