import { vi } from 'vitest';

export interface MockPriceLine {
  options: Record<string, unknown>;
  applyOptions: ReturnType<typeof vi.fn>;
}

export interface MockSeries {
  definition: unknown;
  options: Record<string, unknown>;
  data: Array<Record<string, unknown>>;
  setData: ReturnType<typeof vi.fn>;
  applyOptions: ReturnType<typeof vi.fn>;
  createPriceLine: ReturnType<typeof vi.fn>;
  removePriceLine: ReturnType<typeof vi.fn>;
  priceToCoordinate: ReturnType<typeof vi.fn>;
  priceScale: () => { applyOptions: ReturnType<typeof vi.fn> };
  priceLines: MockPriceLine[];
}

export interface MockChart {
  container: HTMLElement;
  options: Record<string, unknown>;
  series: MockSeries[];
  addSeries: ReturnType<typeof vi.fn>;
  removeSeries: ReturnType<typeof vi.fn>;
  applyOptions: ReturnType<typeof vi.fn>;
  subscribeClick: ReturnType<typeof vi.fn>;
  unsubscribeClick: ReturnType<typeof vi.fn>;
  subscribeCrosshairMove: ReturnType<typeof vi.fn>;
  unsubscribeCrosshairMove: ReturnType<typeof vi.fn>;
  setCrosshairPosition: ReturnType<typeof vi.fn>;
  clearCrosshairPosition: ReturnType<typeof vi.fn>;
  remove: ReturnType<typeof vi.fn>;
  timeScale: () => {
    fitContent: ReturnType<typeof vi.fn>;
    setVisibleRange: ReturnType<typeof vi.fn>;
    setVisibleLogicalRange: ReturnType<typeof vi.fn>;
    subscribeVisibleTimeRangeChange: ReturnType<typeof vi.fn>;
    unsubscribeVisibleTimeRangeChange: ReturnType<typeof vi.fn>;
    subscribeVisibleLogicalRangeChange: ReturnType<typeof vi.fn>;
    unsubscribeVisibleLogicalRangeChange: ReturnType<typeof vi.fn>;
    timeToCoordinate: ReturnType<typeof vi.fn>;
  };
  emitClick: (param: { time?: string; point?: { x: number; y: number } }) => void;
  emitCrosshair: (param: { time?: string; point?: { x: number; y: number } }) => void;
}

export interface MockMarkersPlugin {
  series: MockSeries;
  markers: Array<Record<string, unknown>>;
  setMarkers: ReturnType<typeof vi.fn>;
}

export function createLightweightChartsHarness() {
  const charts: MockChart[] = [];
  const allSeries: MockSeries[] = [];
  const markerPlugins: MockMarkersPlugin[] = [];

  const createChart = vi.fn((container: HTMLElement, options: Record<string, unknown> = {}): MockChart => {
    const clickHandlers = new Set<(param: { time?: string; point?: { x: number; y: number } }) => void>();
    const crosshairHandlers = new Set<(param: { time?: string; point?: { x: number; y: number } }) => void>();
    const chartSeries: MockSeries[] = [];

    const timeScale = {
      fitContent: vi.fn(),
      setVisibleRange: vi.fn(),
      setVisibleLogicalRange: vi.fn(),
      subscribeVisibleTimeRangeChange: vi.fn(),
      unsubscribeVisibleTimeRangeChange: vi.fn(),
      subscribeVisibleLogicalRangeChange: vi.fn(),
      unsubscribeVisibleLogicalRangeChange: vi.fn(),
      timeToCoordinate: vi.fn(() => 48),
    };

    const chart: MockChart = {
      container,
      options,
      series: chartSeries,
      addSeries: vi.fn((definition: unknown, seriesOptions: Record<string, unknown> = {}) => {
        const priceLines: MockPriceLine[] = [];
        const series: MockSeries = {
          definition,
          options: { ...seriesOptions },
          data: [],
          setData: vi.fn((next: Array<Record<string, unknown>>) => {
            series.data = next;
          }),
          applyOptions: vi.fn((next: Record<string, unknown>) => {
            series.options = { ...series.options, ...next };
          }),
          createPriceLine: vi.fn((lineOptions: Record<string, unknown>) => {
            const line: MockPriceLine = {
              options: { ...lineOptions },
              applyOptions: vi.fn((next: Record<string, unknown>) => {
                line.options = { ...line.options, ...next };
              }),
            };
            priceLines.push(line);
            return line;
          }),
          removePriceLine: vi.fn((line: MockPriceLine) => {
            const idx = priceLines.indexOf(line);
            if (idx >= 0) priceLines.splice(idx, 1);
          }),
          priceToCoordinate: vi.fn(() => 64),
          priceScale: () => ({ applyOptions: vi.fn() }),
          priceLines,
        };
        chartSeries.push(series);
        allSeries.push(series);
        return series;
      }),
      removeSeries: vi.fn((target: MockSeries) => {
        const idx = chartSeries.indexOf(target);
        if (idx >= 0) chartSeries.splice(idx, 1);
      }),
      applyOptions: vi.fn((next: Record<string, unknown>) => {
        chart.options = { ...chart.options, ...next };
      }),
      subscribeClick: vi.fn((handler: (param: { time?: string; point?: { x: number; y: number } }) => void) => {
        clickHandlers.add(handler);
      }),
      unsubscribeClick: vi.fn((handler: (param: { time?: string; point?: { x: number; y: number } }) => void) => {
        clickHandlers.delete(handler);
      }),
      subscribeCrosshairMove: vi.fn((handler: (param: { time?: string; point?: { x: number; y: number } }) => void) => {
        crosshairHandlers.add(handler);
      }),
      unsubscribeCrosshairMove: vi.fn((handler: (param: { time?: string; point?: { x: number; y: number } }) => void) => {
        crosshairHandlers.delete(handler);
      }),
      setCrosshairPosition: vi.fn(),
      clearCrosshairPosition: vi.fn(),
      remove: vi.fn(),
      timeScale: () => timeScale,
      emitClick: (param) => {
        for (const handler of clickHandlers) handler(param);
      },
      emitCrosshair: (param) => {
        for (const handler of crosshairHandlers) handler(param);
      },
    };
    charts.push(chart);
    return chart;
  });

  const createSeriesMarkers = vi.fn((series: MockSeries, initial: Array<Record<string, unknown>> = []): MockMarkersPlugin => {
    const plugin: MockMarkersPlugin = {
      series,
      markers: [...initial],
      setMarkers: vi.fn((next: Array<Record<string, unknown>>) => {
        plugin.markers = [...next];
      }),
    };
    markerPlugins.push(plugin);
    return plugin;
  });

  const reset = () => {
    charts.length = 0;
    allSeries.length = 0;
    markerPlugins.length = 0;
    createChart.mockClear();
    createSeriesMarkers.mockClear();
  };

  const moduleExports = {
    AreaSeries: 'AreaSeries',
    CandlestickSeries: 'CandlestickSeries',
    HistogramSeries: 'HistogramSeries',
    LineSeries: 'LineSeries',
    ColorType: { Solid: 'solid' },
    CrosshairMode: { Normal: 0 },
    LineStyle: { Solid: 0, Dotted: 1, Dashed: 2, LargeDashed: 3, SparseDotted: 4 },
    LineType: { Simple: 0, WithSteps: 1, Curved: 2 },
    createChart,
    createSeriesMarkers,
  };

  return {
    charts,
    allSeries,
    markerPlugins,
    createChart,
    createSeriesMarkers,
    reset,
    moduleExports,
  };
}
