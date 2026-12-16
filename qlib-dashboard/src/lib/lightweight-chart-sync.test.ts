import { describe, expect, it, vi } from 'vitest';
import type { IChartApi, ISeriesApi, LogicalRange, SeriesType } from 'lightweight-charts';
import { resolveCssTokenColor } from './chart-theme';
import {
  clampTooltipPosition,
  createChartSyncGroup,
  findLatestDateAtOrBefore,
  lightweightTimeToDate,
} from './lightweight-chart-sync';

function makeMockChart() {
  const timeScale = {
    setVisibleRange: vi.fn(),
    setVisibleLogicalRange: vi.fn(),
  };
  return {
    chart: {
      setCrosshairPosition: vi.fn(),
      clearCrosshairPosition: vi.fn(),
      timeScale: () => timeScale,
    } as unknown as IChartApi,
    timeScale,
    series: {} as ISeriesApi<SeriesType>,
  };
}

describe('lightweight-chart-sync', () => {
  it('converts Lightweight Charts time formats into YYYY-MM-DD strings', () => {
    expect(lightweightTimeToDate('2026-04-15')).toBe('2026-04-15');
    expect(lightweightTimeToDate({ year: 2026, month: 4, day: 5 })).toBe('2026-04-05');
    expect(lightweightTimeToDate(Date.UTC(2026, 0, 2) / 1000 as never)).toBe('2026-01-02');
    expect(lightweightTimeToDate(undefined)).toBeNull();
  });

  it('finds exact or latest preceding date for cross-cadence sync', () => {
    const dates = ['2026-01-02', '2026-01-09', '2026-01-16', '2026-01-23'];
    expect(findLatestDateAtOrBefore(dates, '2026-01-09')).toBe('2026-01-09');
    expect(findLatestDateAtOrBefore(dates, '2026-01-14')).toBe('2026-01-09');
    expect(findLatestDateAtOrBefore(dates, '2026-01-30')).toBe('2026-01-23');
    expect(findLatestDateAtOrBefore(dates, '2026-01-01')).toBeNull();
    expect(findLatestDateAtOrBefore([], '2026-01-09')).toBeNull();
  });

  it('syncs crosshair and visible time range between companion panes without re-entering', () => {
    const group = createChartSyncGroup('time');
    const nav = makeMockChart();
    const vix = makeMockChart();
    const vixHover = vi.fn();

    const unsubNav = group.register('nav', {
      chart: nav.chart,
      getPrimarySeries: () => nav.series,
      resolveHoverPoint: date => ({ time: date, price: 105 }),
    });
    const unsubVix = group.register('vix', {
      chart: vix.chart,
      getPrimarySeries: () => vix.series,
      resolveHoverPoint: date => ({ time: date, price: 18.4 }),
      onSyncHover: vixHover,
    });

    group.notifyCrosshair('nav', '2026-01-10');
    expect(vix.chart.setCrosshairPosition).toHaveBeenCalledWith(18.4, '2026-01-10', vix.series);
    expect(vixHover).toHaveBeenCalledWith('2026-01-10');
    expect(nav.chart.setCrosshairPosition).not.toHaveBeenCalled();

    group.notifyCrosshair('nav', null);
    expect(vix.chart.clearCrosshairPosition).toHaveBeenCalledTimes(1);
    expect(vixHover).toHaveBeenCalledWith(null);

    const range = { from: '2026-01-01' as never, to: '2026-06-01' as never };
    group.notifyTimeRange('nav', range);
    expect(vix.timeScale.setVisibleRange).toHaveBeenCalledWith(range);
    expect(nav.timeScale.setVisibleRange).not.toHaveBeenCalled();

    unsubNav();
    unsubVix();
  });

  it('syncs logical ranges in logical mode', () => {
    const group = createChartSyncGroup('logical');
    const equity = makeMockChart();
    const drawdown = makeMockChart();
    group.register('equity', {
      chart: equity.chart,
      getPrimarySeries: () => equity.series,
      resolveHoverPoint: () => null,
    });
    group.register('drawdown', {
      chart: drawdown.chart,
      getPrimarySeries: () => drawdown.series,
      resolveHoverPoint: () => null,
    });

    const logicalRange = { from: 10, to: 50 } as unknown as LogicalRange;
    group.notifyLogicalRange('equity', logicalRange);
    expect(drawdown.timeScale.setVisibleLogicalRange).toHaveBeenCalledWith(logicalRange);
    expect(equity.timeScale.setVisibleLogicalRange).not.toHaveBeenCalled();
  });

  it('clamps tooltip position inside the container bounds', () => {
    const nearRight = clampTooltipPosition(620, 40, 640, 320, 200, 120);
    expect(nearRight.left).toBeLessThanOrEqual(640 - 200 - 8);
    expect(nearRight.left).toBeGreaterThanOrEqual(8);
    const nearBottom = clampTooltipPosition(100, 310, 640, 320, 200, 120);
    expect(nearBottom.top).toBeLessThanOrEqual(320 - 120 - 8);
  });

  it('resolves CSS token colors to canvas-safe hsl/hsla strings in light and dark modes', () => {
    expect(resolveCssTokenColor('primary', false)).toMatch(/^hsl\(/);
    expect(resolveCssTokenColor('primary', true, 0.2)).toMatch(/^hsla\(.*0\.2\)$/);
    expect(resolveCssTokenColor('indicator-3', false)).not.toBe(resolveCssTokenColor('indicator-3', true));
  });
});
