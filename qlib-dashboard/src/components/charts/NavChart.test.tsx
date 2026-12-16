import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { NavMarker, NavPoint } from '@/lib/nav-series';
import type { HorizonCoverage } from '@/lib/performancePeriods';
import { resolveCssTokenColor } from '@/lib/chart-theme';
import { createLightweightChartsHarness } from '@/test/lightweight-charts-harness';

const harness = vi.hoisted(() => ({ current: null as ReturnType<typeof createLightweightChartsHarness> | null }));

vi.mock('lightweight-charts', async () => {
  const { createLightweightChartsHarness: makeHarness } = await import('@/test/lightweight-charts-harness');
  const instance = makeHarness();
  harness.current = instance;
  return instance.moduleExports;
});

import {
  NavChart,
  NavChartTooltip,
  buildNavChartModel,
  type NavChartSeries,
  type NavChartTooltipProps,
} from './NavChart';

const strategy: NavPoint[] = [
  { date: '2026-01-01', value: 100 },
  { date: '2026-01-02', value: 110 },
  { date: '2026-01-03', value: 121 },
];
const benchmark: NavPoint[] = [
  { date: '2026-01-02', value: 200 },
  { date: '2026-01-03', value: 210 },
  { date: '2026-01-10', value: 220 },
];
const series: NavChartSeries[] = [
  { key: 'strategy', label: 'Strategy', nav: strategy, emphasis: 'primary' },
  { key: 'qqq', label: 'QQQ', nav: benchmark, emphasis: 'baseline' },
];

const marker: NavMarker = {
  date: '2026-01-02',
  side: 'buy',
  count: 2,
  instruments: ['AAPL', 'MSFT'],
  netWeightDelta: 0.04,
  reasons: ['rebalance'],
  trades: [
    { action: 'BUY', instrument: 'AAPL', previousWeight: 0, targetWeight: 0.02, reason: 'rebalance' },
    { action: 'BUY', instrument: 'MSFT', previousWeight: 0, targetWeight: 0.02, reason: 'rebalance' },
  ],
};

const hiddenMarker: NavMarker = {
  date: '2025-12-15',
  side: 'sell',
  count: 1,
  instruments: [],
  netWeightDelta: null,
  reasons: [],
  trades: [],
};

beforeEach(() => {
  harness.current?.reset();
});

describe('buildNavChartModel', () => {
  it('aligns exact dates only and rebases each series to 100 at the first common date', () => {
    const model = buildNavChartModel(series);
    expect(model.startDate).toBe('2026-01-02');
    expect(model.endDate).toBe('2026-01-03');
    expect(model.rows).toHaveLength(2);
    expect(model.rows[0]).toEqual({ date: '2026-01-02', strategy: 100, qqq: 100 });
    expect(model.rows[1].strategy).toBeCloseTo(110, 10);
    expect(model.rows[1].qqq).toBeCloseTo(105, 10);
  });

  it('keeps single-series dates and skips invalid observations', () => {
    const model = buildNavChartModel([{
      key: 'strategy',
      label: 'Strategy',
      nav: [
        { date: '2026-01-02', value: 50 },
        { date: '2026-01-01', value: 0 },
        { date: '2026-02-30', value: 60 },
        { date: '2026-01-03', value: 75 },
      ],
    }]);
    expect(model.rows).toEqual([
      { date: '2026-01-02', strategy: 100 },
      { date: '2026-01-03', strategy: 150 },
    ]);
  });

  it('intersects more than two series and returns no rows without a common date', () => {
    const third: NavChartSeries = {
      key: 'csi300',
      label: 'CSI 300',
      nav: [
        { date: '2026-01-03', value: 10 },
        { date: '2026-01-04', value: 11 },
      ],
    };
    const model = buildNavChartModel([...series, third]);
    expect(model.rows.map(row => row.date)).toEqual(['2026-01-03']);
    expect(model.rows[0].csi300).toBe(100);

    expect(buildNavChartModel([
      { key: 'a', label: 'A', nav: [{ date: '2026-01-01', value: 1 }] },
      { key: 'b', label: 'B', nav: [{ date: '2026-01-02', value: 1 }] },
    ])).toEqual({ rows: [], startDate: null, endDate: null });
  });
});

describe('NavChart', () => {
  it('plots the exact-date model on Lightweight Charts with foundation theme tokens and accessible labels', () => {
    render(<NavChart series={series} periodLabel="1M" />);
    const mock = harness.current!;
    expect(mock.createChart).toHaveBeenCalledTimes(1);
    const chart = mock.charts[0];
    expect(chart.series).toHaveLength(2);

    const [primary, baseline] = chart.series;
    expect(primary.data).toEqual([
      { time: '2026-01-02', value: 100 },
      { time: '2026-01-03', value: expect.closeTo(110, 10) },
    ]);
    expect(baseline.data).toEqual([
      { time: '2026-01-02', value: 100 },
      { time: '2026-01-03', value: expect.closeTo(105, 10) },
    ]);

    expect(primary.options.color).toBe(resolveCssTokenColor('chart-1', false));
    expect(primary.options.lineStyle).toBe(0); // Solid
    expect(primary.options.lineWidth).toBe(2);
    expect(baseline.options.color).toBe(resolveCssTokenColor('chart-2', false));
    expect(baseline.options.lineStyle).toBe(2); // Dashed
    expect(baseline.options.lineWidth).toBe(1);

    // Reference price line at 100.
    expect(primary.priceLines).toHaveLength(1);
    expect(primary.priceLines[0].options.price).toBe(100);

    expect(screen.getByText('Indexed to 100')).toBeInTheDocument();
    expect(screen.getByRole('figure', { name: '1M NAV chart indexed to 100' })).toBeInTheDocument();
  });

  it('honors only allowlisted color tokens and never emits raw colors', () => {
    render(
      <NavChart
        series={[
          { ...series[0], colorToken: '#ff0000' },
          { ...series[1], colorToken: 'positive' },
        ]}
        periodLabel="1M"
      />,
    );
    const chart = harness.current!.charts[0];
    expect(chart.series[0].options.color).toBe(resolveCssTokenColor('chart-1', false));
    expect(chart.series[1].options.color).toBe(resolveCssTokenColor('positive', false));
    for (const s of chart.series) {
      expect(String(s.options.color)).not.toContain('#');
    }
  });

  it('draws markers only on retained exact dates, routes clicks, and discloses hidden ones', () => {
    const onMarkerSelect = vi.fn();
    render(
      <NavChart
        series={series}
        markers={[marker, hiddenMarker]}
        periodLabel="1M"
        onMarkerSelect={onMarkerSelect}
      />,
    );

    const mock = harness.current!;
    expect(mock.markerPlugins).toHaveLength(1);
    expect(mock.markerPlugins[0].markers).toEqual([
      expect.objectContaining({
        time: '2026-01-02',
        position: 'belowBar',
        shape: 'arrowUp',
        color: resolveCssTokenColor('positive', false),
      }),
    ]);

    act(() => mock.charts[0].emitClick({ time: '2026-01-02', point: { x: 20, y: 20 } }));
    expect(onMarkerSelect).toHaveBeenCalledWith(marker);

    expect(screen.getByTestId('nav-chart-hidden-markers')).toHaveTextContent(
      '1 activity marker falls outside the aligned window or does not match a retained observation date and is not drawn.',
    );

    const details = screen.getByRole('list', { name: 'Activity marker details' });
    expect(within(details).getByText(/Buy \/ increase, 2 trades/)).toBeInTheDocument();
    fireEvent.click(within(details).getByRole('button', { name: /Buy \/ increase, 2 trades/ }));
    expect(onMarkerSelect).toHaveBeenCalledTimes(2);
  });

  it('encodes buy, sell and mixed activity with distinct shapes and positions, not color alone', () => {
    const sideMarkers: NavMarker[] = [
      { ...marker, date: '2026-01-01', side: 'buy' },
      { ...marker, date: '2026-01-02', side: 'sell' },
      { ...marker, date: '2026-01-03', side: 'mixed' },
    ];
    render(
      <NavChart
        series={[series[0]]}
        markers={sideMarkers}
        periodLabel="1M"
      />,
    );

    const markers = harness.current!.markerPlugins[0].markers;
    expect(markers.map(item => item.shape)).toEqual(['arrowUp', 'arrowDown', 'circle']);
    expect(markers.map(item => item.position)).toEqual(['belowBar', 'aboveBar', 'aboveBar']);
    expect(markers.map(item => item.color)).toEqual([
      resolveCssTokenColor('positive', false),
      resolveCssTokenColor('negative', false),
      resolveCssTokenColor('warning', false),
    ]);

    const key = screen.getByRole('list', { name: 'Activity marker key' });
    expect(within(key).getByText('Buy / increase')).toBeInTheDocument();
    expect(within(key).getByText('Sell / decrease')).toBeInTheDocument();
    expect(within(key).getByText('Buy and sell')).toBeInTheDocument();
  });

  it('announces the hovered date and shows/clears the horizontal hover guide line', () => {
    render(<NavChart series={series} markers={[marker]} periodLabel="1M" />);
    const chart = harness.current!.charts[0];

    expect(screen.queryByTestId('nav-chart-tooltip')).not.toBeInTheDocument();
    expect(document.querySelectorAll('.nav-chart-hover-line')).toHaveLength(0);

    act(() => chart.emitCrosshair({ time: '2026-01-02', point: { x: 100, y: 80 } }));
    expect(screen.getByTestId('nav-chart-tooltip-date')).toHaveTextContent('Jan 2, 2026');
    expect(screen.getByTestId('nav-chart-tooltip')).toHaveTextContent('Observation date');
    expect(screen.getByTestId('nav-chart-tooltip-marker')).toHaveTextContent('Buy / increase · 2 trades');
    expect(document.querySelectorAll('.nav-chart-hover-line')).toHaveLength(1);

    act(() => chart.emitCrosshair({}));
    expect(screen.queryByTestId('nav-chart-tooltip')).not.toBeInTheDocument();
    expect(document.querySelectorAll('.nav-chart-hover-line')).toHaveLength(0);
  });

  it('adds a spoken window and return summary when one is supplied', () => {
    render(
      <NavChart
        series={series}
        periodLabel="1Y"
        summaryLabel="1Y window 2026-01-02 – 2026-01-03 · Strategy +10.0% · QQQ +5.0%"
      />,
    );
    expect(screen.getByRole('figure')).toHaveAccessibleName(
      '1Y NAV chart indexed to 100 · 1Y window 2026-01-02 – 2026-01-03 · Strategy +10.0% · QQQ +5.0%',
    );
  });

  it('keeps model overlays solid with fixed identity tokens and labels the role', () => {
    render(
      <NavChart
        series={[
          series[0],
          { key: 'model-us-x1', label: 'US x1.3', nav: benchmark, emphasis: 'model', dashed: false, colorToken: 'chart-6' },
          { ...series[1], colorToken: 'chart-2' },
        ]}
        periodLabel="1M"
      />,
    );
    const chart = harness.current!.charts[0];
    expect(chart.series[1].options.color).toBe(resolveCssTokenColor('chart-6', false));
    expect(chart.series[1].options.lineStyle).toBe(0); // Solid
    expect(chart.series[2].options.color).toBe(resolveCssTokenColor('chart-2', false));
    expect(chart.series[2].options.lineStyle).toBe(2); // Dashed
    const legend = screen.getByRole('list', { name: 'Chart series' });
    expect(within(legend).getByText('Model')).toBeInTheDocument();
    expect(within(legend).getByText('Baseline')).toBeInTheDocument();
  });

  it('accepts the documented muted overflow token without emitting a raw color', () => {
    render(
      <NavChart
        series={[
          series[0],
          { key: 'overflow', label: 'Overflow', nav: benchmark, emphasis: 'model', dashed: false, colorToken: 'muted-foreground' },
        ]}
        periodLabel="1M"
      />,
    );
    expect(harness.current!.charts[0].series[1].options.color)
      .toBe(resolveCssTokenColor('muted-foreground', false));
  });

  it('describes the indexed window and the exact-date comparison basis', () => {
    render(<NavChart series={series} periodLabel="1M" />);
    expect(screen.getByTestId('nav-chart-window')).toHaveTextContent(
      '1M · 2026-01-02 – 2026-01-03 · Indexed to 100 at 2026-01-02',
    );
    expect(screen.getByRole('figure')).toHaveTextContent('Exact-date observations only');
    expect(screen.getByRole('figure')).toHaveTextContent('Compare within one market');
    const legend = screen.getByRole('list', { name: 'Chart series' });
    expect(within(legend).getByText('Primary')).toBeInTheDocument();
    expect(within(legend).getByText('Baseline')).toBeInTheDocument();
  });

  it('discloses partial and unavailable coverage instead of hiding it', () => {
    const partial: HorizonCoverage = {
      state: 'partial',
      asOf: '2026-01-03',
      requestedStart: '2026-01-01',
      firstObservation: '2026-01-02',
      observations: 2,
      missingDays: 1,
      cadenceDays: 1,
      reason: 'short_history',
    };
    const { rerender } = render(<NavChart series={series} periodLabel="1M" coverage={partial} />);
    const note = screen.getByTestId('nav-chart-coverage');
    expect(note).toHaveAttribute('data-coverage-state', 'partial');
    expect(note).toHaveTextContent('Partial coverage: first observation 2026-01-02.');
    expect(note).toHaveTextContent('History starts after the requested window.');

    rerender(
      <NavChart
        series={series}
        periodLabel="1M"
        coverage={{ ...partial, state: 'none', firstObservation: null, reason: 'invalid_dates' }}
      />,
    );
    expect(screen.getByTestId('nav-chart-coverage')).toHaveTextContent(
      'Coverage unavailable: first observation unavailable. No valid observation dates are retained.',
    );

    rerender(<NavChart series={series} periodLabel="1M" coverage={{ ...partial, state: 'full', reason: 'covered' }} />);
    expect(screen.queryByTestId('nav-chart-coverage')).not.toBeInTheDocument();
  });

  it('reports an empty comparison with the caller reason', () => {
    render(
      <NavChart
        series={[
          { key: 'a', label: 'A', nav: [{ date: '2026-01-01', value: 100 }] },
          { key: 'b', label: 'B', nav: [{ date: '2026-01-01', value: 100 }] },
        ]}
        periodLabel="1W"
        emptyReason="Only one exact-date observation is retained."
      />,
    );
    const empty = screen.getByTestId('nav-chart-empty');
    expect(empty).toHaveAttribute('role', 'status');
    expect(empty).toHaveTextContent('Only one exact-date observation is retained.');
    expect(harness.current!.createChart).not.toHaveBeenCalled();
    expect(screen.getByTestId('nav-chart-window')).toHaveTextContent('1W · No aligned observations');
  });
});

describe('NavChartTooltip', () => {
  function renderTooltip(overrides: Partial<NavChartTooltipProps> = {}) {
    render(
      <NavChartTooltip
        active
        payload={[
          { dataKey: 'strategy', name: 'Strategy', value: 112.5 },
          { dataKey: 'qqq', name: 'QQQ', value: 105 },
        ]}
        label="2026-01-03"
        labels={{ strategy: 'Strategy (primary)', qqq: 'QQQ' }}
        {...overrides}
      />,
    );
  }

  it('formats every retained value and names the series', () => {
    renderTooltip();
    const tooltip = screen.getByTestId('nav-chart-tooltip');
    expect(tooltip).toHaveTextContent('Jan 3, 2026');
    expect(screen.getByTestId('nav-chart-tooltip-date')).toHaveTextContent('Jan 3, 2026');
    expect(screen.getByTestId('nav-chart-tooltip-date')).toHaveClass('font-semibold');
    expect(tooltip).toHaveTextContent('Observation date');
    expect(tooltip).toHaveTextContent('Strategy (primary)');
    expect(tooltip).toHaveTextContent('112.50 · +12.50%');
    expect(tooltip).toHaveTextContent('QQQ');
    expect(tooltip).toHaveTextContent('105.00 · +5.00%');
  });

  it('shows marker context when the hovered date has activity', () => {
    renderTooltip({ markers: [marker], label: '2026-01-02' });
    const block = screen.getByTestId('nav-chart-tooltip-marker');
    expect(block).toHaveTextContent('Buy / increase · 2 trades');
    expect(block).toHaveTextContent('Instruments: AAPL, MSFT');
    expect(block).toHaveTextContent('Reasons: rebalance');
    expect(block).toHaveTextContent('Net weight change: +4.00%');
  });

  it('marks missing values instead of inventing a number', () => {
    renderTooltip({ payload: [{ dataKey: 'qqq', name: 'QQQ', value: null }] });
    expect(screen.getByTestId('nav-chart-tooltip')).toHaveTextContent('—');
  });

  it('renders nothing when inactive or empty', () => {
    const { container } = render(
      <NavChartTooltip active={false} payload={[{ dataKey: 'qqq', value: 100 }]} label="2026-01-03" />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
