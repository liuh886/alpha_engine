import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createLightweightChartsHarness } from '@/test/lightweight-charts-harness';

const harness = vi.hoisted(() => ({ current: null as ReturnType<typeof createLightweightChartsHarness> | null }));

vi.mock('lightweight-charts', async () => {
  const { createLightweightChartsHarness: makeHarness } = await import('@/test/lightweight-charts-harness');
  const instance = makeHarness();
  harness.current = instance;
  return instance.moduleExports;
});

import { PerformanceCharts } from './PerformanceCharts';

beforeEach(() => {
  harness.current?.reset();
});

describe('PerformanceCharts provisional MTM', () => {
  it('uses the evidence-cutoff MTM date as the latest performance observation', () => {
    render(
      <PerformanceCharts report={[
        {
          date: '2026-07-16',
          holding_end_date: '2026-07-30',
          account: 1,
          bench_qqq: 1,
        },
        {
          date: '2026-07-30',
          holding_end_date: '2026-08-07',
          account: 1.02,
          bench_qqq: 1.01,
          provisional_mtm: true,
          settlement_status: 'provisional_mtm',
        },
      ]} />,
    );

    const curve = screen.getByTestId('equity-curve-container');
    expect(curve).toHaveAttribute('data-realized-through', '2026-08-07');
    expect(curve).toHaveAttribute('data-equity-status', 'provisional_mtm');
    expect(screen.getByText('Provisional MTM through 2026-08-07')).toBeInTheDocument();
  });
});
