import { act, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createLightweightChartsHarness } from '@/test/lightweight-charts-harness';

const harness = vi.hoisted(() => ({ current: null as ReturnType<typeof createLightweightChartsHarness> | null }));

vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: ({ count }: { count: number }) => ({
    getTotalSize: () => count * 52,
    getVirtualItems: () => Array.from({ length: count }, (_, index) => ({ index, size: 52, start: index * 52 })),
  }),
}));

vi.mock('lightweight-charts', async () => {
  const { createLightweightChartsHarness: makeHarness } = await import('@/test/lightweight-charts-harness');
  const instance = makeHarness();
  harness.current = instance;
  return instance.moduleExports;
});

import { PositionsTable } from './PositionsTable';

beforeEach(() => {
  harness.current?.reset();
});

function turnoverBars() {
  return harness.current!.charts[0]?.series[0]?.data ?? [];
}

describe('PositionsTable snapshot diagnostics', () => {
  it('shows retained turnover, transaction cost and changes versus the previous snapshot', () => {
    render(
      <PositionsTable
        positions={[
          { date: '2026-01-01', instrument: 'A', weight: 0.6, trade_status: 'trade', transaction_cost: 0.001 },
          { date: '2026-01-01', instrument: 'B', weight: 0.4, trade_status: 'trade', transaction_cost: 0.001 },
          { date: '2026-01-11', instrument: 'A', weight: 0.5, trade_status: 'trade', trade_action: 'DECREASE', transaction_cost: 0.001 },
          { date: '2026-01-11', instrument: 'C', weight: 0.5, trade_status: 'trade', trade_action: 'BUY', transaction_cost: 0.002 },
        ]}
        report={[
          { date: '2026-01-01', account: 1, turnover: 0.2, transaction_cost: 0.002 },
          { date: '2026-01-11', account: 1.05, turnover: 0.3, transaction_cost: 0.003 },
        ]}
      />,
    );

    const snapshot = screen.getByTestId('holdings-snapshot');
    expect(snapshot).toHaveTextContent('Net exposure');
    expect(snapshot).toHaveTextContent('100.0%');
    expect(snapshot).toHaveTextContent('Top 5 concentration');
    expect(snapshot).toHaveTextContent('Turnover');
    expect(snapshot).toHaveTextContent('30.0%');
    expect(snapshot).toHaveTextContent('Transaction cost');
    expect(snapshot).toHaveTextContent('0.300%');
    expect(snapshot).toHaveTextContent('Transaction costs are retained source values; the browser does not reconstruct them.');
    expect(snapshot).toHaveTextContent('1 added · 1 resized · 1 exited');
    expect(screen.getByText('-10.00%')).toBeInTheDocument();
    expect(screen.getByText('+50.00%')).toBeInTheDocument();
    expect(screen.getByText('0.100%')).toBeInTheDocument();
    expect(screen.getByText('0.200%')).toBeInTheDocument();
    expect(screen.getByText('DECREASE')).toBeInTheDocument();
    expect(screen.getByText('BUY')).toBeInTheDocument();

    // Clicking the earlier bar jumps the holdings snapshot to that date.
    act(() => harness.current!.charts[0].emitClick({ time: '2026-01-01', point: { x: 20, y: 20 } }));
    expect(screen.getByTestId('holdings-snapshot')).toHaveTextContent('2026-01-01 · first retained snapshot');
  });

  it('shows the retained Chinese holding name alongside its instrument code', () => {
    render(
      <PositionsTable
        positions={[
          { date: '2026-08-10', instrument: '300408', name: '\u4e09\u73af\u96c6\u56e2', weight: 1 },
        ]}
      />,
    );

    expect(screen.getByText('\u4e09\u73af\u96c6\u56e2')).toBeInTheDocument();
    expect(screen.getByText('300408')).toBeInTheDocument();
  });

  it('derives turnover from adjacent snapshots when the latest signal has no performance row', () => {
    render(
      <PositionsTable
        positions={[
          { date: '2026-07-16', instrument: 'A', weight: 0.5 },
          { date: '2026-07-16', instrument: 'B', weight: 0.5 },
          { date: '2026-07-30', instrument: 'A', weight: 0.5 },
          { date: '2026-07-30', instrument: 'C', weight: 0.5 },
        ]}
        report={[{ date: '2026-07-16', holding_end_date: '2026-07-30', account: 1.05, turnover: 0.1 }]}
      />,
    );

    expect(screen.getByTestId('holdings-snapshot')).toHaveTextContent('50.0%');
    expect(turnoverBars()).toContainEqual(expect.objectContaining({ time: '2026-07-30', value: 0.5 }));
  });

  it('keeps provisional MTM separate from the rebalance timeline', () => {
    render(
      <PositionsTable
        positions={[
          { date: '2026-07-16', instrument: 'A', weight: 0.5 },
          { date: '2026-07-16', instrument: 'B', weight: 0.5 },
          { date: '2026-07-30', instrument: 'A', weight: 0.5 },
          { date: '2026-07-30', instrument: 'C', weight: 0.5 },
        ]}
        report={[
          { date: '2026-07-16', holding_end_date: '2026-07-30', account: 1.05, turnover: 0.1 },
          {
            date: '2026-08-12',
            signal_date: '2026-07-30',
            holding_end_date: '2026-08-12',
            account: 1.1,
            turnover: 0.4,
            rebalance_turnover: 0.4,
            provisional_mtm: true,
            settlement_status: 'provisional_mtm',
            mtm_as_of: '2026-08-12',
          },
        ]}
      />,
    );

    const bars = turnoverBars();
    expect(bars).not.toContainEqual(expect.objectContaining({ time: '2026-08-12' }));
    expect(bars).toContainEqual(expect.objectContaining({ time: '2026-07-30', value: 0.5 }));
    expect(screen.getByTestId('holdings-snapshot')).toHaveTextContent('2026-07-30');
    expect(screen.getByTestId('holdings-snapshot')).toHaveTextContent('50.0%');
    expect(screen.getByTestId('mtm-observation')).toHaveTextContent('MTM 2026-08-12');
    expect(screen.getByTestId('mtm-observation')).toHaveTextContent('No rebalance');
    expect(screen.getByTestId('mtm-observation')).toHaveTextContent('Source signal: 2026-07-30');
  });

  it('distinguishes a retained no-trade holding from missing trade evidence', () => {
    render(
      <PositionsTable
        positions={[
          { date: '2026-08-12', instrument: 'A', weight: 0.5, trade_status: 'no_trade' },
          { date: '2026-08-12', instrument: 'B', weight: 0.5 },
        ]}
        report={[{ date: '2026-08-12', account: 1, turnover: 0, transaction_cost: 0 }]}
      />,
    );

    expect(screen.getByText('No trade')).toBeInTheDocument();
  });
});
