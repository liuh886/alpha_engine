import { render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { GovernedRunSummary } from '@/lib/governed-run';
import { FormalRebalanceLog } from './FormalRebalanceLog';

const mocks = vi.hoisted(() => ({
  loadRunSection: vi.fn(),
  loadSecurityCatalog: vi.fn(),
}));

vi.mock('@/lib/governed-run', async importOriginal => {
  const actual = await importOriginal<typeof import('@/lib/governed-run')>();
  return { ...actual, loadRunSection: mocks.loadRunSection };
});

vi.mock('@/lib/security-evidence', async importOriginal => {
  const actual = await importOriginal<typeof import('@/lib/security-evidence')>();
  return { ...actual, loadSecurityCatalog: mocks.loadSecurityCatalog };
});

const sha = 'a'.repeat(64);
const boundary = { view: 'security_detail_v1', research_only: true as const, trade_ready: false as const };
const symbol = (market: 'us' | 'cn', name: string, aliases: string[] = []) => ({
  symbol: name,
  name,
  instrument_id: `${market}:${name}`,
  path: `symbols/${name}.json`,
  sha256: sha,
  source_sha256: sha,
  source_instruments: [name, ...aliases],
  roles: [],
});

const usCatalog = {
  ...boundary,
  market: 'us' as const,
  evidence_type: 'market_evidence_catalog',
  cutoff: '2026-11-19',
  provider_manifest_sha256: sha,
  symbols: [symbol('us', 'BIG'), symbol('us', 'QQQI'), symbol('us', 'SMALL')],
  formal_bindings: [],
};
const cnCatalog = {
  ...boundary,
  market: 'cn' as const,
  evidence_type: 'market_evidence_catalog',
  cutoff: '2026-11-27',
  provider_manifest_sha256: sha,
  symbols: [symbol('cn', '515180', ['515180.SH']), symbol('cn', '601899')],
  formal_bindings: [],
};

function run(modelVersionId: string, market: string, title: string): GovernedRunSummary {
  return {
    key: `formal:${modelVersionId}`,
    modelFamilyId: modelVersionId,
    modelVersionId,
    runId: `${modelVersionId}-run`,
    bundleId: 'b'.repeat(64),
    title,
    modelKind: 'rules_based_allocation',
    channel: 'formal',
    publicationStatus: 'accepted_formal_baseline',
    market,
    benchmark: 'qqq',
    generatedAt: '2026-11-20T00:00:00Z',
    evidenceCutoff: '2026-11-19',
    evidenceStatus: 'complete',
    decisionStatus: 'supported',
    manifestPath: null,
    manifestSha256: 'c'.repeat(64),
    summary: {},
    manifest: null,
    loadWarnings: [],
  };
}

const usRun = run('us_x1_3', 'us', 'US Ranker');
const cnRun = run('cn_27_v1_3', 'cn', 'CN 27 Rotation');

const usTrades = [
  { date: '2026-11-06', action: 'HOLD', instrument: 'QQQI', previous_weight: 0.5, target_weight: 0.5 },
  { date: '2026-11-06', action: 'BUY', instrument: 'BIG', previous_weight: 0, target_weight: 0.25, reason: 'rank_and_project' },
];
const cnTrades = [
  { date: '2026-08-26', action: 'buy', instrument: '515180.SH', previous_weight: 0, target_weight: 0.25 },
  { date: '2026-08-26', action: 'BUY', instrument: '601899', previous_weight: 0, target_weight: 0.08 },
];

function renderLog(runs: GovernedRunSummary[], loading = false) {
  return render(
    <MemoryRouter>
      <FormalRebalanceLog runs={runs} loading={loading} />
    </MemoryRouter>,
  );
}

describe('FormalRebalanceLog', () => {
  beforeEach(() => {
    mocks.loadRunSection.mockReset();
    mocks.loadSecurityCatalog.mockReset();
    mocks.loadSecurityCatalog.mockImplementation((market: 'us' | 'cn') => (
      Promise.resolve(market === 'us' ? usCatalog : cnCatalog)
    ));
    mocks.loadRunSection.mockImplementation((target: GovernedRunSummary) => {
      if (target.modelVersionId === 'cn_27_v1_3') return Promise.resolve(cnTrades);
      return Promise.resolve(usTrades);
    });
  });

  it('renders each strategy with its latest retained date and changed names', async () => {
    renderLog([usRun, cnRun]);
    const section = await screen.findByRole('region', { name: 'Formal rebalance change log' });
    expect(section).toHaveAttribute('aria-busy', 'false');
    expect(mocks.loadRunSection).toHaveBeenCalledWith(expect.objectContaining({ key: usRun.key }), 'trades');
    expect(mocks.loadRunSection).toHaveBeenCalledWith(expect.objectContaining({ key: cnRun.key }), 'trades');

    const us = await screen.findByTestId('formal-rebalance-entry-us_x1_3');
    expect(within(us).getByTestId('formal-rebalance-date-us_x1_3')).toHaveTextContent('2026-11-06');
    const usChange = within(us).getByTestId('formal-rebalance-change-us_x1_3-BIG');
    expect(usChange).toHaveTextContent('Buy');
    expect(usChange).toHaveTextContent('+25.0%');
    expect(usChange).toHaveTextContent('0.0% → +25.0%');
    expect(usChange).toHaveTextContent('Rank and project');
    // HOLD has no retained weight change and is not listed as a changed name.
    expect(within(us).queryByTestId('formal-rebalance-change-us_x1_3-QQQI')).not.toBeInTheDocument();

    const cn = screen.getByTestId('formal-rebalance-entry-cn_27_v1_3');
    expect(within(cn).getByTestId('formal-rebalance-date-cn_27_v1_3')).toHaveTextContent('2026-08-26');
    const cnChange = within(cn).getByTestId('formal-rebalance-change-cn_27_v1_3-515180.SH');
    expect(cnChange).toHaveTextContent('Buy');
  });

  it('states the honest stale-history boundary and still shows an old slow-cadence date', async () => {
    renderLog([cnRun]);
    const section = await screen.findByRole('region', { name: 'Formal rebalance change log' });
    expect(section).toHaveTextContent('Latest retained formal rebalance per strategy — formal history, not current operations.');
    expect(await screen.findByTestId('formal-rebalance-date-cn_27_v1_3')).toHaveTextContent('2026-08-26');
    expect(section).not.toHaveTextContent('current holdings');
  });

  it('links changed instruments through the market-aware SecurityLink', async () => {
    renderLog([usRun, cnRun]);
    const us = await screen.findByTestId('formal-rebalance-entry-us_x1_3');
    const usLink = await within(us).findByRole('link', { name: 'View BIG price and model events' });
    expect(usLink).toHaveAttribute('href', '#/securities/us/BIG?model=us_x1_3');

    const cn = screen.getByTestId('formal-rebalance-entry-cn_27_v1_3');
    const cnLink = await within(cn).findByRole('link', { name: 'View 515180.SH price and model events' });
    expect(cnLink).toHaveAttribute('href', '#/securities/cn/515180?model=cn_27_v1_3');
  });

  it('shows a per-run failure explicitly without hiding other strategies', async () => {
    mocks.loadRunSection.mockImplementation((target: GovernedRunSummary) => (
      target.modelVersionId === 'cn_27_v1_3'
        ? Promise.reject(new Error('trades is not_retained'))
        : Promise.resolve(usTrades)
    ));
    renderLog([usRun, cnRun]);

    const failure = await screen.findByTestId('formal-rebalance-unavailable-cn_27_v1_3');
    expect(failure).toHaveTextContent('Trades section unavailable: trades is not_retained');
    expect(screen.getByTestId('formal-rebalance-date-us_x1_3')).toHaveTextContent('2026-11-06');
  });

  it('shows an empty state when a run retains no trade rows', async () => {
    mocks.loadRunSection.mockResolvedValue([]);
    renderLog([usRun]);
    expect(await screen.findByTestId('formal-rebalance-empty-us_x1_3'))
      .toHaveTextContent("No retained trade rows in this run's trades section.");
  });

  it('shows a loading state before reads resolve', () => {
    mocks.loadRunSection.mockReturnValue(new Promise(() => {}));
    renderLog([usRun], true);
    expect(screen.getByRole('region', { name: 'Formal rebalance change log' })).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByRole('status')).toHaveTextContent('Reading retained formal trades…');
    expect(mocks.loadRunSection).toHaveBeenCalledTimes(1);
  });

  it('does not duplicate the section read when runs are re-rendered', async () => {
    const { rerender } = renderLog([usRun]);
    await screen.findByTestId('formal-rebalance-entry-us_x1_3');
    rerender(
      <MemoryRouter>
        <FormalRebalanceLog runs={[{ ...usRun }]} />
      </MemoryRouter>,
    );
    await waitFor(() => expect(mocks.loadRunSection).toHaveBeenCalledTimes(1));
  });
});
