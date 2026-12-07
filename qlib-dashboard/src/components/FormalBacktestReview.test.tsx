import { useEffect, useState } from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { FormalRunEvidence } from '@/lib/formal-run-evidence';
import type { GovernedRunSummary } from '@/lib/governed-run';
import type { PerformancePeriod } from '@/lib/performancePeriods';
import type { ReportRow } from '@/lib/types';

const mocks = vi.hoisted(() => ({
  loadFormalRunEvidence: vi.fn(),
  loadFormalNav: vi.fn(),
  loadRunSection: vi.fn(),
  readMarketEvidence: vi.fn(),
}));

vi.mock('lightweight-charts', async () => {
  const { createLightweightChartsHarness } = await import('@/test/lightweight-charts-harness');
  return createLightweightChartsHarness().moduleExports;
});

vi.mock('@/lib/formal-run-evidence', async importOriginal => {
  const actual = await importOriginal<typeof import('@/lib/formal-run-evidence')>();
  return {
    ...actual,
    loadFormalRunEvidence: mocks.loadFormalRunEvidence,
  };
});

vi.mock('@/lib/formal-nav', () => ({ loadFormalNav: mocks.loadFormalNav }));
vi.mock('@/lib/governed-run', () => ({ loadRunSection: mocks.loadRunSection }));
vi.mock('@/lib/market-evidence-cache', () => ({ readMarketEvidence: mocks.readMarketEvidence }));

import { FormalBacktestReview } from './FormalBacktestReview';
import { StrategyChartHero } from './StrategyChartHero';

const DAY_MS = 86_400_000;

function makeRun(key: string, modelVersionId: string, title: string): GovernedRunSummary {
  return {
    key,
    modelFamilyId: `${modelVersionId}-family`,
    modelVersionId,
    runId: `run-${modelVersionId}`,
    bundleId: 'a'.repeat(64),
    title,
    modelKind: 'rules_based_allocation',
    channel: 'formal',
    publicationStatus: 'accepted_formal_baseline',
    market: 'cn',
    benchmark: '000300',
    generatedAt: '2026-01-12T00:00:00Z',
    evidenceCutoff: '2026-01-11',
    evidenceStatus: 'complete',
    decisionStatus: 'supported',
    manifestPath: null,
    manifestSha256: null,
    summary: {},
    manifest: null,
    loadWarnings: [],
  };
}

function makeReport(): ReportRow[] {
  const startMs = Date.parse('2025-01-01T00:00:00Z');
  return Array.from({ length: 76 }, (_, index) => ({
    date: new Date(startMs + index * 5 * DAY_MS).toISOString().slice(0, 10),
    account: 100 + index,
    bench_hs300: 200 + index * 0.5,
  }));
}

function makeEvidence(run: GovernedRunSummary, report: ReportRow[]): FormalRunEvidence {
  return {
    run,
    metrics: [],
    performance: {
      benchmark: run.benchmark,
      dateRange: { start: report[0].date, end: report[report.length - 1].date },
      report,
      traceFrequency: 'periodic',
      semantics: {},
      sourceContext: null,
    },
    risk: { metrics: [], interpretationLimit: '' },
    robustness: { windowSummary: [], interpretationLimit: '' },
    portfolio: { contract: {}, positions: [], signals: [], latestSignal: null },
    trades: [],
    tradeAnalytics: {},
    tradeSemantics: { price: '', amount: '' },
    attribution: [],
    diagnostics: { completeness: {}, interpretationNotes: [] },
    lineage: {},
    sectionReasons: {},
  };
}

const runA = makeRun('cn:model_a', 'model_a', 'Model A');
const runB = makeRun('cn:model_b', 'model_b', 'Model B');
const report = makeReport();

beforeEach(() => {
  mocks.loadFormalRunEvidence.mockReset().mockImplementation(async (run: GovernedRunSummary) => makeEvidence(run, report));
  mocks.loadFormalNav.mockReset().mockResolvedValue({ rows: report });
  mocks.loadRunSection.mockReset().mockResolvedValue([]);
  mocks.readMarketEvidence.mockReset().mockRejectedValue(new Error('not requested'));
});

function SyncedStrategyHarness({ run }: { run: GovernedRunSummary }) {
  const [syncedPeriod, setSyncedPeriod] = useState<PerformancePeriod | null>(null);
  useEffect(() => {
    setSyncedPeriod(null);
  }, [run.key]);

  return (
    <MemoryRouter>
      <StrategyChartHero
        key={`hero:${run.key}`}
        run={run}
        runs={[runA, runB]}
        selectedPeriod={syncedPeriod ?? undefined}
        onPeriodChange={setSyncedPeriod}
      />
      <FormalBacktestReview
        key={`review:${run.key}`}
        run={run}
        selectedPeriod={syncedPeriod ?? undefined}
        onPeriodChange={setSyncedPeriod}
      />
    </MemoryRouter>
  );
}

describe('FormalBacktestReview period reset across run.key navigation', () => {
  it('resets internalPeriod to all when switching run.key even if FormalBacktestReview stays mounted', async () => {
    const { rerender } = render(<FormalBacktestReview run={runA} />);
    const equity = await screen.findByTestId('equity-curve-container');
    expect(equity).toHaveAttribute('data-range', 'all');

    fireEvent.click(screen.getByRole('button', { name: '3M' }));
    expect(equity).toHaveAttribute('data-range', '3m');

    rerender(<FormalBacktestReview run={runB} />);
    await waitFor(() => expect(screen.getByTestId('equity-curve-container')).toHaveAttribute('data-range', 'all'));
  });

  it('resets Hero to 1Y and Evidence to All when navigating from Strategy A after picking 3M in Evidence', async () => {
    const { rerender } = render(<SyncedStrategyHarness run={runA} />);
    await screen.findByTestId('strategy-nav-chart');
    const equityA = await screen.findByTestId('equity-curve-container');

    const heroGroupA = screen.getByRole('group', { name: 'Chart horizon' });
    expect(heroGroupA.querySelector('button[aria-pressed="true"]')).toHaveTextContent('1Y');
    expect(equityA).toHaveAttribute('data-range', 'all');

    // Click 3M inside Evidence (PerformanceCharts) -> both Hero and Evidence sync to 3M.
    const evidence3m = equityA.querySelector('button[aria-pressed="false"]:nth-of-type(2)') as HTMLButtonElement;
    expect(evidence3m).toHaveTextContent('3M');
    fireEvent.click(evidence3m);
    expect(equityA).toHaveAttribute('data-range', '3m');
    expect(heroGroupA.querySelector('button[aria-pressed="true"]')).toHaveTextContent('3M');

    // Navigate to Strategy B -> syncedPeriod clears, Hero resets to 1Y, Evidence resets to all.
    rerender(<SyncedStrategyHarness run={runB} />);
    await screen.findByTestId('strategy-nav-chart');
    const equityB = await screen.findByTestId('equity-curve-container');
    const heroGroupB = screen.getByRole('group', { name: 'Chart horizon' });
    expect(heroGroupB.querySelector('button[aria-pressed="true"]')).toHaveTextContent('1Y');
    expect(equityB).toHaveAttribute('data-range', 'all');
  });
});
