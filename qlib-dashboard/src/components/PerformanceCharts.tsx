import { useEffect, useMemo, useRef, useState } from 'react';
import {
  AreaSeries,
  HistogramSeries,
  LineSeries,
  LineStyle,
  LineType,
  createChart,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type LogicalRange,
  type MouseEventParams,
  type Time,
} from 'lightweight-charts';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { ChartBenchmarkControl } from '@/components/ChartBenchmarkControl';
import { cn } from '@/lib/utils';
import { chartTheme, isDarkTheme, resolveCssTokenColor } from '@/lib/chart-theme';
import {
  applyBaseChartTheme,
  clampTooltipPosition,
  createBaseChartOptions,
  createChartSyncGroup,
  lightweightTimeToDate,
  observeDocumentTheme,
  type ChartSyncGroup,
} from '@/lib/lightweight-chart-sync';
import {
  declaredBenchmarkDescriptor,
  discoverBenchmarkOptions,
  effectivePerformanceDate,
  type BenchmarkKey,
  type NormalizedSeries,
} from '@/lib/performanceBenchmarks';
import { buildPerformanceComparisonOptions } from '@/lib/performanceComparisons';
import {
  initialAccount,
  isPerformanceDate,
  periodStartIndex,
  type PerformancePeriod,
} from '@/lib/performancePeriods';
import type { ReportRow } from '@/lib/types';

type RangeKey = PerformancePeriod;

export type PerformanceChartRow = {
  date: string;
  strategy: number;
  excess: number;
  pos_ratio: number;
  turnover: number;
  provisional_mtm: boolean;
  primary_benchmark_key: string | null;
  [key: string]: string | number | boolean | null;
};

type DrawdownRow = {
  date: string;
  drawdown: number | null;
};

const RANGE_OPTIONS: Array<{ key: RangeKey; label: string }> = [
  { key: '1m', label: '1M' },
  { key: '3m', label: '3M' },
  { key: '6m', label: '6M' },
  { key: '1y', label: '1Y' },
  { key: '3y', label: '3Y' },
  { key: 'all', label: 'All' },
];

const COMPARISON_TOKENS = ['chart-2', 'chart-4', 'chart-3', 'chart-5', 'chart-1'] as const;

function periodReturn(startValue: unknown, endValue: unknown) {
  const start = Number(startValue);
  const end = Number(endValue);
  if (
    startValue === null || startValue === undefined || endValue === null || endValue === undefined
    || !Number.isFinite(start) || !Number.isFinite(end) || start <= -1
  ) return null;
  return ((1 + end) / (1 + start)) - 1;
}

/** Convert rows into strictly ascending valid-date Lightweight Charts points. */
function toTimePoints<T extends { date: string }>(
  rows: readonly T[],
  valueOf: (row: T) => number | null | undefined,
): Array<{ time: Time; value: number }> {
  const byDate = new Map<string, number>();
  for (const row of rows) {
    if (!isPerformanceDate(row.date)) continue;
    const value = valueOf(row);
    if (typeof value === 'number' && Number.isFinite(value)) {
      byDate.set(row.date, value);
    }
  }
  return [...byDate.entries()]
    .sort(([left], [right]) => left.localeCompare(right))
    .map(([date, value]) => ({ time: date as Time, value }));
}

function formatAxisPercent(digits: number) {
  return (value: number) => `${(value * 100).toFixed(digits)}%`;
}

interface TooltipItem {
  key: string;
  name: string;
  value: number | null;
  color: string;
}

function PerformanceTooltipCard({ date, items }: { date: string; items: TooltipItem[] }) {
  if (!items.length) return null;
  return (
    <div className="min-w-[155px] rounded-md border bg-popover/95 p-2.5 text-[10px] text-popover-foreground shadow-card">
      <p className="mb-1.5 border-b pb-1 font-semibold tabular-nums">{date}</p>
      {items.map(item => (
        <div key={item.key} className="flex justify-between gap-4 py-0.5">
          <span className="flex items-center gap-1.5 text-muted-foreground">
            <span aria-hidden="true" className="inline-block h-1.5 w-1.5 rounded-full" style={{ backgroundColor: item.color }} />
            {item.name}
          </span>
          <span className="font-mono tabular-nums" style={{ color: item.color }}>
            {item.value !== null && Number.isFinite(item.value) ? `${(item.value * 100).toFixed(2)}%` : '—'}
          </span>
        </div>
      ))}
    </div>
  );
}

interface ComparisonDescriptor {
  key: string;
  label: string;
  isPrimary: boolean;
  tokenName: string;
}

function EquityLightweightPane({
  rows,
  comparisons,
  hiddenSeries,
  syncGroup,
}: {
  rows: PerformanceChartRow[];
  comparisons: ComparisonDescriptor[];
  hiddenSeries: Record<string, boolean>;
  syncGroup: ChartSyncGroup;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const strategySeriesRef = useRef<ISeriesApi<'Area'> | null>(null);
  const zeroLineRef = useRef<IPriceLine | null>(null);
  const comparisonSeriesRef = useRef<Map<string, ISeriesApi<'Line'>>>(new Map());
  const [canvasSupported, setCanvasSupported] = useState(true);
  const [themeTick, setThemeTick] = useState(0);
  const [hoverState, setHoverState] = useState<{ date: string; x: number; y: number } | null>(null);

  const rowByDate = useMemo(() => new Map(rows.filter(r => isPerformanceDate(r.date)).map(r => [r.date, r])), [rows]);
  const rowByDateRef = useRef(rowByDate);
  rowByDateRef.current = rowByDate;
  const syncGroupRef = useRef(syncGroup);
  syncGroupRef.current = syncGroup;

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const dark = isDarkTheme();
    const theme = chartTheme(dark);

    let chart: IChartApi;
    try {
      chart = createChart(container, createBaseChartOptions(theme, {
        localization: { priceFormatter: formatAxisPercent(0) },
      }));
    } catch {
      setCanvasSupported(false);
      return;
    }
    setCanvasSupported(true);
    chartRef.current = chart;

    const strategySeries = chart.addSeries(AreaSeries, {
      lineColor: resolveCssTokenColor('primary', dark),
      topColor: resolveCssTokenColor('primary', dark, 0.16),
      bottomColor: resolveCssTokenColor('primary', dark, 0),
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: false,
      priceFormat: { type: 'custom', formatter: formatAxisPercent(0), minMove: 0.0001 },
    });
    const zeroLine = strategySeries.createPriceLine({
      price: 0,
      color: theme.grid,
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      axisLabelVisible: false,
      title: '',
    });
    strategySeriesRef.current = strategySeries;
    zeroLineRef.current = zeroLine;

    const handleCrosshair = (param: MouseEventParams) => {
      if (!param.point) {
        setHoverState(null);
        syncGroupRef.current.notifyCrosshair('equity', null);
        return;
      }
      const date = lightweightTimeToDate(param.time);
      if (!date || !rowByDateRef.current.has(date)) {
        setHoverState(null);
        syncGroupRef.current.notifyCrosshair('equity', null);
        return;
      }
      setHoverState({ date, x: param.point.x, y: param.point.y });
      syncGroupRef.current.notifyCrosshair('equity', date);
    };

    const handleLogicalRange = (range: LogicalRange | null) => {
      syncGroupRef.current.notifyLogicalRange('equity', range);
    };

    chart.subscribeCrosshairMove(handleCrosshair);
    chart.timeScale().subscribeVisibleLogicalRangeChange(handleLogicalRange);

    const stopTheme = observeDocumentTheme((_nextDark, nextTheme) => {
      applyBaseChartTheme(chart, nextTheme);
      setThemeTick(tick => tick + 1);
    });

    const liveComparisons = comparisonSeriesRef.current;
    return () => {
      stopTheme();
      chart.unsubscribeCrosshairMove(handleCrosshair);
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(handleLogicalRange);
      chart.remove();
      chartRef.current = null;
      strategySeriesRef.current = null;
      zeroLineRef.current = null;
      liveComparisons.clear();
      setHoverState(null);
    };
  }, []);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    return syncGroup.register('equity', {
      chart,
      getPrimarySeries: () => strategySeriesRef.current,
      resolveHoverPoint: (date: string) => {
        const row = rowByDateRef.current.get(date);
        return row && Number.isFinite(row.strategy) ? { time: date, price: row.strategy } : null;
      },
      onSyncHover: (date: string | null) => {
        if (!date || !rowByDateRef.current.has(date)) {
          setHoverState(null);
          return;
        }
        const row = rowByDateRef.current.get(date)!;
        const x = chart.timeScale().timeToCoordinate(date as Time);
        const y = Number.isFinite(row.strategy) ? strategySeriesRef.current?.priceToCoordinate(row.strategy) ?? 20 : 20;
        setHoverState({
          date,
          x: typeof x === 'number' && Number.isFinite(x) ? x : 24,
          y: typeof y === 'number' && Number.isFinite(y) ? y : 24,
        });
      },
    });
  }, [syncGroup]);

  useEffect(() => {
    const chart = chartRef.current;
    const strategySeries = strategySeriesRef.current;
    if (!chart || !strategySeries) return;

    const dark = isDarkTheme();
    const theme = chartTheme(dark);

    strategySeries.applyOptions({
      lineColor: resolveCssTokenColor('primary', dark),
      topColor: resolveCssTokenColor('primary', dark, 0.16),
      bottomColor: resolveCssTokenColor('primary', dark, 0),
      visible: !hiddenSeries.strategy,
    });
    zeroLineRef.current?.applyOptions({ color: theme.grid });
    strategySeries.setData(toTimePoints(rows, row => row.strategy));

    const live = comparisonSeriesRef.current;
    const wanted = new Set(comparisons.map(option => option.key));
    for (const [key, handle] of [...live.entries()]) {
      if (!wanted.has(key)) {
        chart.removeSeries(handle);
        live.delete(key);
      }
    }

    for (const option of comparisons) {
      const color = resolveCssTokenColor(option.tokenName, dark);
      const lineOptions = {
        color,
        lineWidth: (option.isPrimary ? 2 : 1) as 1 | 2 | 3 | 4,
        lineStyle: option.isPrimary ? LineStyle.Dashed : LineStyle.Solid,
        priceLineVisible: false,
        lastValueVisible: false,
        visible: !hiddenSeries[option.key],
        priceFormat: { type: 'custom' as const, formatter: formatAxisPercent(0), minMove: 0.0001 },
      };
      let handle = live.get(option.key);
      if (!handle) {
        handle = chart.addSeries(LineSeries, lineOptions);
        live.set(option.key, handle);
      } else {
        handle.applyOptions(lineOptions);
      }
      handle.setData(toTimePoints(rows, row => {
        const value = row[option.key];
        return typeof value === 'number' ? value : null;
      }));
    }
  }, [comparisons, hiddenSeries, rows, themeTick]);

  const equityFirstDate = rows[0]?.date ?? '';
  const equityLastDate = rows[rows.length - 1]?.date ?? '';
  useEffect(() => {
    if (rows.length < 2) return;
    try {
      chartRef.current?.timeScale().fitContent();
    } catch {
      // Ignore fitContent on degenerate data.
    }
  }, [rows.length, equityFirstDate, equityLastDate]);

  const hoverItems = useMemo<TooltipItem[]>(() => {
    if (!hoverState) return [];
    const row = rowByDate.get(hoverState.date);
    if (!row) return [];
    const items: TooltipItem[] = [];
    if (!hiddenSeries.strategy) {
      items.push({
        key: 'strategy',
        name: 'Alpha Engine',
        value: Number.isFinite(row.strategy) ? row.strategy : null,
        color: 'hsl(var(--primary))',
      });
    }
    for (const option of comparisons) {
      if (hiddenSeries[option.key]) continue;
      const raw = row[option.key];
      items.push({
        key: option.key,
        name: option.label,
        value: typeof raw === 'number' && Number.isFinite(raw) ? raw : null,
        color: `hsl(var(--${option.tokenName}))`,
      });
    }
    return items;
  }, [comparisons, hiddenSeries, hoverState, rowByDate]);

  const tooltipPos = useMemo(() => {
    if (!hoverState) return null;
    const width = containerRef.current?.clientWidth || 640;
    const height = containerRef.current?.clientHeight || 320;
    return clampTooltipPosition(hoverState.x, hoverState.y, width, height, 200, 120);
  }, [hoverState]);

  return (
    <div
      data-testid="equity-curve-canvas"
      className="relative h-full w-full"
      onMouseLeave={() => {
        setHoverState(null);
        syncGroup.notifyCrosshair('equity', null);
      }}
    >
      <div ref={containerRef} className="h-full w-full" />
      {!canvasSupported && (
        <div className="absolute inset-0 flex items-center justify-center rounded-md border bg-card/90 p-4 text-center text-xs text-muted-foreground">
          Canvas 2D rendering is not available in this environment. Period summary metrics remain readable above.
        </div>
      )}
      {hoverState && tooltipPos && hoverItems.length > 0 && (
        <div className="pointer-events-none absolute z-20" style={{ left: tooltipPos.left, top: tooltipPos.top }}>
          <PerformanceTooltipCard date={hoverState.date} items={hoverItems} />
        </div>
      )}
    </div>
  );
}

function DrawdownLightweightPane({
  rows,
  syncGroup,
}: {
  rows: DrawdownRow[];
  syncGroup: ChartSyncGroup;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const areaSeriesRef = useRef<ISeriesApi<'Area'> | null>(null);
  const zeroLineRef = useRef<IPriceLine | null>(null);
  const [canvasSupported, setCanvasSupported] = useState(true);
  const [themeTick, setThemeTick] = useState(0);
  const [hoverState, setHoverState] = useState<{ date: string; x: number; y: number } | null>(null);

  const rowByDate = useMemo(() => new Map(rows.filter(r => isPerformanceDate(r.date)).map(r => [r.date, r])), [rows]);
  const rowByDateRef = useRef(rowByDate);
  rowByDateRef.current = rowByDate;
  const syncGroupRef = useRef(syncGroup);
  syncGroupRef.current = syncGroup;

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const dark = isDarkTheme();
    const theme = chartTheme(dark);

    let chart: IChartApi;
    try {
      chart = createChart(container, createBaseChartOptions(theme, {
        localization: { priceFormatter: formatAxisPercent(0) },
      }));
    } catch {
      setCanvasSupported(false);
      return;
    }
    setCanvasSupported(true);
    chartRef.current = chart;

    const areaSeries = chart.addSeries(AreaSeries, {
      lineColor: resolveCssTokenColor('negative', dark),
      topColor: resolveCssTokenColor('negative', dark, 0.2),
      bottomColor: resolveCssTokenColor('negative', dark, 0.02),
      invertFilledArea: true,
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: false,
      priceFormat: { type: 'custom', formatter: formatAxisPercent(0), minMove: 0.0001 },
    });
    const zeroLine = areaSeries.createPriceLine({
      price: 0,
      color: theme.grid,
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      axisLabelVisible: false,
      title: '',
    });
    areaSeriesRef.current = areaSeries;
    zeroLineRef.current = zeroLine;

    const handleCrosshair = (param: MouseEventParams) => {
      if (!param.point) {
        setHoverState(null);
        syncGroupRef.current.notifyCrosshair('drawdown', null);
        return;
      }
      const date = lightweightTimeToDate(param.time);
      if (!date || !rowByDateRef.current.has(date)) {
        setHoverState(null);
        syncGroupRef.current.notifyCrosshair('drawdown', null);
        return;
      }
      setHoverState({ date, x: param.point.x, y: param.point.y });
      syncGroupRef.current.notifyCrosshair('drawdown', date);
    };

    const handleLogicalRange = (range: LogicalRange | null) => {
      syncGroupRef.current.notifyLogicalRange('drawdown', range);
    };

    chart.subscribeCrosshairMove(handleCrosshair);
    chart.timeScale().subscribeVisibleLogicalRangeChange(handleLogicalRange);

    const stopTheme = observeDocumentTheme((_nextDark, nextTheme) => {
      applyBaseChartTheme(chart, nextTheme);
      setThemeTick(tick => tick + 1);
    });

    return () => {
      stopTheme();
      chart.unsubscribeCrosshairMove(handleCrosshair);
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(handleLogicalRange);
      chart.remove();
      chartRef.current = null;
      areaSeriesRef.current = null;
      zeroLineRef.current = null;
      setHoverState(null);
    };
  }, []);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    return syncGroup.register('drawdown', {
      chart,
      getPrimarySeries: () => areaSeriesRef.current,
      resolveHoverPoint: (date: string) => {
        const row = rowByDateRef.current.get(date);
        return row && typeof row.drawdown === 'number' && Number.isFinite(row.drawdown)
          ? { time: date, price: row.drawdown }
          : null;
      },
      onSyncHover: (date: string | null) => {
        if (!date || !rowByDateRef.current.has(date)) {
          setHoverState(null);
          return;
        }
        const row = rowByDateRef.current.get(date)!;
        const x = chart.timeScale().timeToCoordinate(date as Time);
        const y = typeof row.drawdown === 'number' && Number.isFinite(row.drawdown)
          ? areaSeriesRef.current?.priceToCoordinate(row.drawdown) ?? 20
          : 20;
        setHoverState({
          date,
          x: typeof x === 'number' && Number.isFinite(x) ? x : 24,
          y: typeof y === 'number' && Number.isFinite(y) ? y : 24,
        });
      },
    });
  }, [syncGroup]);

  useEffect(() => {
    const chart = chartRef.current;
    const areaSeries = areaSeriesRef.current;
    if (!chart || !areaSeries) return;

    const dark = isDarkTheme();
    const theme = chartTheme(dark);
    areaSeries.applyOptions({
      lineColor: resolveCssTokenColor('negative', dark),
      topColor: resolveCssTokenColor('negative', dark, 0.2),
      bottomColor: resolveCssTokenColor('negative', dark, 0.02),
    });
    zeroLineRef.current?.applyOptions({ color: theme.grid });
    areaSeries.setData(toTimePoints(rows, row => row.drawdown));
  }, [rows, themeTick]);

  const drawdownFirstDate = rows[0]?.date ?? '';
  const drawdownLastDate = rows[rows.length - 1]?.date ?? '';
  useEffect(() => {
    if (rows.length < 2) return;
    try {
      chartRef.current?.timeScale().fitContent();
    } catch {
      // Ignore fitContent on degenerate data.
    }
  }, [rows.length, drawdownFirstDate, drawdownLastDate]);

  const hoverItem = useMemo<TooltipItem[]>(() => {
    if (!hoverState) return [];
    const row = rowByDate.get(hoverState.date);
    if (!row) return [];
    return [{
      key: 'drawdown',
      name: 'Drawdown',
      value: typeof row.drawdown === 'number' && Number.isFinite(row.drawdown) ? row.drawdown : null,
      color: 'hsl(var(--negative))',
    }];
  }, [hoverState, rowByDate]);

  const tooltipPos = useMemo(() => {
    if (!hoverState) return null;
    const width = containerRef.current?.clientWidth || 640;
    const height = containerRef.current?.clientHeight || 180;
    return clampTooltipPosition(hoverState.x, hoverState.y, width, height, 175, 72);
  }, [hoverState]);

  return (
    <div
      data-testid="drawdown-canvas"
      className="relative h-full w-full"
      onMouseLeave={() => {
        setHoverState(null);
        syncGroup.notifyCrosshair('drawdown', null);
      }}
    >
      <div ref={containerRef} className="h-full w-full" />
      {!canvasSupported && (
        <div className="absolute inset-0 flex items-center justify-center rounded-md border bg-card/90 p-4 text-center text-xs text-muted-foreground">
          Canvas 2D rendering is not available in this environment.
        </div>
      )}
      {hoverState && tooltipPos && hoverItem.length > 0 && (
        <div className="pointer-events-none absolute z-20" style={{ left: tooltipPos.left, top: tooltipPos.top }}>
          <PerformanceTooltipCard date={hoverState.date} items={hoverItem} />
        </div>
      )}
    </div>
  );
}

function CapitalUseLightweightPane({
  rows,
  excessBaseline,
  hasExposure,
  hasTurnover,
  hiddenSeries,
  syncGroup,
}: {
  rows: PerformanceChartRow[];
  excessBaseline: string | null;
  hasExposure: boolean;
  hasTurnover: boolean;
  hiddenSeries: Record<string, boolean>;
  syncGroup: ChartSyncGroup;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const excessSeriesRef = useRef<ISeriesApi<'Area'> | null>(null);
  const exposureSeriesRef = useRef<ISeriesApi<'Line'> | null>(null);
  const turnoverSeriesRef = useRef<ISeriesApi<'Histogram'> | null>(null);
  const zeroLineRef = useRef<IPriceLine | null>(null);
  const [canvasSupported, setCanvasSupported] = useState(true);
  const [themeTick, setThemeTick] = useState(0);
  const [hoverState, setHoverState] = useState<{ date: string; x: number; y: number } | null>(null);

  const rowByDate = useMemo(() => new Map(rows.filter(r => isPerformanceDate(r.date)).map(r => [r.date, r])), [rows]);
  const rowByDateRef = useRef(rowByDate);
  rowByDateRef.current = rowByDate;
  const syncGroupRef = useRef(syncGroup);
  syncGroupRef.current = syncGroup;

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const dark = isDarkTheme();
    const theme = chartTheme(dark);

    let chart: IChartApi;
    try {
      chart = createChart(container, createBaseChartOptions(theme, {
        leftPriceScale: { visible: false, borderVisible: false },
        rightPriceScale: { visible: false, borderVisible: false },
      }));
    } catch {
      setCanvasSupported(false);
      return;
    }
    setCanvasSupported(true);
    chartRef.current = chart;

    const excessSeries = chart.addSeries(AreaSeries, {
      priceScaleId: 'left',
      lineColor: resolveCssTokenColor('primary', dark),
      topColor: resolveCssTokenColor('primary', dark, 0.1),
      bottomColor: resolveCssTokenColor('primary', dark, 0),
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: false,
      visible: false,
      priceFormat: { type: 'custom', formatter: formatAxisPercent(1), minMove: 0.0001 },
    });
    const zeroLine = excessSeries.createPriceLine({
      price: 0,
      color: theme.grid,
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      axisLabelVisible: false,
      title: '',
    });
    const exposureSeries = chart.addSeries(LineSeries, {
      priceScaleId: 'right',
      color: resolveCssTokenColor('info', dark),
      lineWidth: 2,
      lineType: LineType.WithSteps,
      priceLineVisible: false,
      lastValueVisible: false,
      visible: false,
      priceFormat: { type: 'custom', formatter: formatAxisPercent(0), minMove: 0.0001 },
    });
    const turnoverSeries = chart.addSeries(HistogramSeries, {
      priceScaleId: 'right',
      color: resolveCssTokenColor('muted-foreground', dark, 0.3),
      priceLineVisible: false,
      lastValueVisible: false,
      visible: false,
      priceFormat: { type: 'custom', formatter: formatAxisPercent(0), minMove: 0.0001 },
    });

    excessSeriesRef.current = excessSeries;
    exposureSeriesRef.current = exposureSeries;
    turnoverSeriesRef.current = turnoverSeries;
    zeroLineRef.current = zeroLine;

    const handleCrosshair = (param: MouseEventParams) => {
      if (!param.point) {
        setHoverState(null);
        syncGroupRef.current.notifyCrosshair('capital', null);
        return;
      }
      const date = lightweightTimeToDate(param.time);
      if (!date || !rowByDateRef.current.has(date)) {
        setHoverState(null);
        syncGroupRef.current.notifyCrosshair('capital', null);
        return;
      }
      setHoverState({ date, x: param.point.x, y: param.point.y });
      syncGroupRef.current.notifyCrosshair('capital', date);
    };

    const handleLogicalRange = (range: LogicalRange | null) => {
      syncGroupRef.current.notifyLogicalRange('capital', range);
    };

    chart.subscribeCrosshairMove(handleCrosshair);
    chart.timeScale().subscribeVisibleLogicalRangeChange(handleLogicalRange);

    const stopTheme = observeDocumentTheme((_nextDark, nextTheme) => {
      applyBaseChartTheme(chart, nextTheme);
      setThemeTick(tick => tick + 1);
    });

    return () => {
      stopTheme();
      chart.unsubscribeCrosshairMove(handleCrosshair);
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(handleLogicalRange);
      chart.remove();
      chartRef.current = null;
      excessSeriesRef.current = null;
      exposureSeriesRef.current = null;
      turnoverSeriesRef.current = null;
      zeroLineRef.current = null;
      setHoverState(null);
    };
  }, []);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    return syncGroup.register('capital', {
      chart,
      getPrimarySeries: () => (excessBaseline ? excessSeriesRef.current : exposureSeriesRef.current ?? turnoverSeriesRef.current),
      resolveHoverPoint: (date: string) => {
        const row = rowByDateRef.current.get(date);
        if (!row) return null;
        if (excessBaseline && Number.isFinite(row.excess)) return { time: date, price: row.excess };
        if (hasExposure && Number.isFinite(row.pos_ratio)) return { time: date, price: row.pos_ratio };
        if (hasTurnover && Number.isFinite(row.turnover)) return { time: date, price: row.turnover };
        return null;
      },
      onSyncHover: (date: string | null) => {
        if (!date || !rowByDateRef.current.has(date)) {
          setHoverState(null);
          return;
        }
        const x = chart.timeScale().timeToCoordinate(date as Time);
        setHoverState({
          date,
          x: typeof x === 'number' && Number.isFinite(x) ? x : 24,
          y: 24,
        });
      },
    });
  }, [excessBaseline, hasExposure, hasTurnover, syncGroup]);

  useEffect(() => {
    const chart = chartRef.current;
    const excessSeries = excessSeriesRef.current;
    const exposureSeries = exposureSeriesRef.current;
    const turnoverSeries = turnoverSeriesRef.current;
    if (!chart || !excessSeries || !exposureSeries || !turnoverSeries) return;

    const dark = isDarkTheme();
    const theme = chartTheme(dark);

    chart.applyOptions({
      leftPriceScale: { visible: Boolean(excessBaseline) && !hiddenSeries.excess },
      rightPriceScale: { visible: (hasExposure && !hiddenSeries.pos_ratio) || (hasTurnover && !hiddenSeries.turnover) },
    });

    excessSeries.applyOptions({
      lineColor: resolveCssTokenColor('primary', dark),
      topColor: resolveCssTokenColor('primary', dark, 0.1),
      bottomColor: resolveCssTokenColor('primary', dark, 0),
      visible: Boolean(excessBaseline) && !hiddenSeries.excess,
    });
    zeroLineRef.current?.applyOptions({ color: theme.grid });
    excessSeries.setData(excessBaseline ? toTimePoints(rows, row => row.excess) : []);

    exposureSeries.applyOptions({
      color: resolveCssTokenColor('info', dark),
      visible: hasExposure && !hiddenSeries.pos_ratio,
    });
    exposureSeries.setData(hasExposure ? toTimePoints(rows, row => row.pos_ratio) : []);

    const barColor = resolveCssTokenColor('muted-foreground', dark, 0.3);
    turnoverSeries.applyOptions({
      color: barColor,
      visible: hasTurnover && !hiddenSeries.turnover,
    });
    turnoverSeries.setData(
      hasTurnover
        ? toTimePoints(rows, row => row.turnover).map(point => ({ ...point, color: barColor }))
        : [],
    );
  }, [excessBaseline, hasExposure, hasTurnover, hiddenSeries, rows, themeTick]);

  const capitalFirstDate = rows[0]?.date ?? '';
  const capitalLastDate = rows[rows.length - 1]?.date ?? '';
  useEffect(() => {
    if (rows.length < 2) return;
    try {
      chartRef.current?.timeScale().fitContent();
    } catch {
      // Ignore fitContent on degenerate data.
    }
  }, [rows.length, capitalFirstDate, capitalLastDate]);

  const hoverItems = useMemo<TooltipItem[]>(() => {
    if (!hoverState) return [];
    const row = rowByDate.get(hoverState.date);
    if (!row) return [];
    const items: TooltipItem[] = [];
    if (excessBaseline && !hiddenSeries.excess) {
      items.push({
        key: 'excess',
        name: `Relative excess vs ${excessBaseline}`,
        value: Number.isFinite(row.excess) ? row.excess : null,
        color: 'hsl(var(--primary))',
      });
    }
    if (hasExposure && !hiddenSeries.pos_ratio) {
      items.push({
        key: 'pos_ratio',
        name: 'Invested Ratio',
        value: Number.isFinite(row.pos_ratio) ? row.pos_ratio : null,
        color: 'hsl(var(--info))',
      });
    }
    if (hasTurnover && !hiddenSeries.turnover) {
      items.push({
        key: 'turnover',
        name: 'Turnover',
        value: Number.isFinite(row.turnover) ? row.turnover : null,
        color: 'hsl(var(--muted-foreground))',
      });
    }
    return items;
  }, [excessBaseline, hasExposure, hasTurnover, hiddenSeries, hoverState, rowByDate]);

  const tooltipPos = useMemo(() => {
    if (!hoverState) return null;
    const width = containerRef.current?.clientWidth || 640;
    const height = containerRef.current?.clientHeight || 200;
    return clampTooltipPosition(hoverState.x, hoverState.y, width, height, 210, 100);
  }, [hoverState]);

  return (
    <div
      data-testid="capital-use-canvas"
      className="relative h-full w-full"
      onMouseLeave={() => {
        setHoverState(null);
        syncGroup.notifyCrosshair('capital', null);
      }}
    >
      <div ref={containerRef} className="h-full w-full" />
      {!canvasSupported && (
        <div className="absolute inset-0 flex items-center justify-center rounded-md border bg-card/90 p-4 text-center text-xs text-muted-foreground">
          Canvas 2D rendering is not available in this environment.
        </div>
      )}
      {hoverState && tooltipPos && hoverItems.length > 0 && (
        <div className="pointer-events-none absolute z-20" style={{ left: tooltipPos.left, top: tooltipPos.top }}>
          <PerformanceTooltipCard date={hoverState.date} items={hoverItems} />
        </div>
      )}
    </div>
  );
}

export function PerformanceCharts({
  report,
  benchmarkId,
  selectedPeriod,
  onPeriodChange,
}: {
  report: ReportRow[];
  benchmarkId?: string;
  selectedPeriod?: RangeKey;
  onPeriodChange?: (period: RangeKey) => void;
}) {
  const [hiddenSeries, setHiddenSeries] = useState<Record<string, boolean>>({});
  const [selectedBenchmarkKey, setSelectedBenchmarkKey] = useState<BenchmarkKey | null>(null);
  const [selectedComparisonKeys, setSelectedComparisonKeys] = useState<string[] | null>(null);
  const [internalRangeKey, setInternalRangeKey] = useState<RangeKey>('all');
  const rangeKey = selectedPeriod ?? internalRangeKey;
  const setRangeKey = (key: RangeKey) => {
    setInternalRangeKey(key);
    onPeriodChange?.(key);
  };
  const [customRange, setCustomRange] = useState<{
    report: ReportRow[];
    period: RangeKey;
    start: number;
    end: number;
  } | null>(null);
  // A refreshed report or externally synced preset invalidates the custom date window.
  const selectedRange = customRange?.report === report && customRange.period === rangeKey ? customRange : null;

  const syncGroup = useMemo(() => createChartSyncGroup('logical'), []);

  const toggleSeriesKey = (key: string) => {
    setHiddenSeries(prev => ({ ...prev, [key]: !prev[key] }));
  };

  const declaredBenchmarkId = benchmarkId ?? String(report[0]?.benchmark_id ?? '');
  const declaredBenchmark = useMemo(
    () => declaredBenchmarkDescriptor(report, declaredBenchmarkId),
    [declaredBenchmarkId, report],
  );
  const benchmarkOptions = useMemo(
    () => discoverBenchmarkOptions(report, declaredBenchmarkId),
    [declaredBenchmarkId, report],
  );
  const comparisonOptions = useMemo(
    () => buildPerformanceComparisonOptions(benchmarkOptions),
    [benchmarkOptions],
  );

  const defaultBenchmarkKey = useMemo((): BenchmarkKey | null => {
    if (declaredBenchmark) {
      return benchmarkOptions.some(option => option.key === declaredBenchmark.key)
        ? declaredBenchmark.key
        : null;
    }
    return benchmarkOptions[0]?.key ?? null;
  }, [benchmarkOptions, declaredBenchmark]);

  const activeBenchmarkKey = selectedBenchmarkKey && comparisonOptions.some(option => option.key === selectedBenchmarkKey)
    ? selectedBenchmarkKey
    : defaultBenchmarkKey;
  const activeBenchmark = comparisonOptions.find(option => option.key === activeBenchmarkKey) ?? null;
  const activeComparisonKeys = selectedComparisonKeys ?? (activeBenchmarkKey ? [activeBenchmarkKey] : []);
  const seriesByKey = useMemo(() => Object.fromEntries(
    benchmarkOptions.map(option => [option.key, option.series]),
  ) as Record<string, NormalizedSeries>, [benchmarkOptions]);
  const excessBaseline = activeBenchmark?.label ?? null;

  const handlePrimaryBenchmarkChange = (key: string) => {
    setSelectedBenchmarkKey(key);
    setSelectedComparisonKeys(current => {
      const selected = current ?? (activeBenchmarkKey ? [activeBenchmarkKey] : []);
      return selected.includes(key) ? selected : [...selected, key];
    });
  };

  const handleComparisonToggle = (key: string) => {
    setSelectedComparisonKeys(current => {
      const selected = current ?? (activeBenchmarkKey ? [activeBenchmarkKey] : []);
      return selected.includes(key)
        ? selected.filter(candidate => candidate !== key)
        : [...selected, key];
    });
  };

  const chartData = useMemo(() => {
    if (!report.length) return [];
    const initial = initialAccount(report);
    if (initial === null) return [];

    return report.map((row, index): PerformanceChartRow => {
      const account = Number(row.account);
      const strategy = Number.isFinite(account)
        ? (account / initial) - 1
        : null as unknown as number;
      const value = Number(row.value);
      const posRatio = Number.isFinite(account) && account > 0 && Number.isFinite(value)
        ? value / account
        : null as unknown as number;
      const turnover = Number(row.turnover);
      const benchmarkValues: Record<string, number | null> = Object.fromEntries(
        Object.entries(seriesByKey).map(([key, series]) => [key, series[index] ?? null]),
      );
      if (declaredBenchmark && !(declaredBenchmark.key in benchmarkValues)) {
        benchmarkValues[declaredBenchmark.key] = null;
      }

      return {
        date: effectivePerformanceDate(row),
        strategy,
        ...benchmarkValues,
        primary_benchmark_key: activeBenchmarkKey,
        excess: NaN,
        pos_ratio: posRatio,
        turnover: Number.isFinite(turnover) ? turnover : null as unknown as number,
        provisional_mtm: row.provisional_mtm === true || row.settlement_status === 'provisional_mtm',
      };
    });
  }, [activeBenchmarkKey, declaredBenchmark, report, seriesByKey]);

  const presetStartIndex = useMemo(() => periodStartIndex(report, rangeKey), [report, rangeKey]);
  const startIndex = selectedRange?.start ?? presetStartIndex;
  const endIndex = selectedRange?.end ?? chartData.length - 1;
  const selectDate = (side: 'start' | 'end', date: string) => {
    if (!date) return;
    const afterEnd = chartData.findIndex(row => row.date > date);
    const index = side === 'start'
      ? chartData.findIndex(row => row.date >= date)
      : afterEnd < 0 ? chartData.length - 1 : afterEnd - 1;
    if (index < 0 || index >= chartData.length || side === 'start' && index > endIndex || side === 'end' && index < startIndex) return;
    setCustomRange({
      report,
      period: rangeKey,
      start: side === 'start' ? index : startIndex,
      end: side === 'end' ? index : endIndex,
    });
  };
  const visibleChartData = useMemo(() => {
    if (startIndex < 0) return [];
    const visible = chartData.slice(startIndex, endIndex + 1);
    const first = visible[0];
    if (!first) return [];
    const strategyBase = startIndex === 0 ? 0 : first.strategy;
    const benchmarkBases = Object.fromEntries(benchmarkOptions.map(option => [
      option.key,
      startIndex === 0 && report[0]?.[`${option.field}_before`] !== undefined
        ? 0 : first[option.key],
    ]));
    return visible.map((row): PerformanceChartRow => {
      const strategy = periodReturn(strategyBase, row.strategy);
      const values = row;
      const benchmarks = Object.fromEntries(Object.entries(benchmarkBases).map(([key, base]) => [
        key, periodReturn(base, values[key]),
      ]));
      const benchmark = activeBenchmarkKey ? benchmarks[activeBenchmarkKey] : null;
      return {
        ...row,
        ...benchmarks,
        strategy: strategy ?? NaN,
        excess: strategy !== null && benchmark !== null && benchmark !== undefined && benchmark > -1
          ? (1 + strategy) / (1 + benchmark) - 1 : NaN,
      };
    });
  }, [activeBenchmarkKey, benchmarkOptions, chartData, endIndex, report, startIndex]);

  const visibleDrawdownData = useMemo<DrawdownRow[]>(() => {
    let peak = startIndex === 0 ? 0 : Number(visibleChartData[0]?.strategy);
    return visibleChartData.map(row => {
      if (!Number.isFinite(row.strategy) || !Number.isFinite(peak)) return { date: row.date, drawdown: null };
      peak = Math.max(peak, row.strategy);
      return { date: row.date, drawdown: (row.strategy - peak) / (1 + peak) };
    });
  }, [startIndex, visibleChartData]);

  const visibleMaxDrawdown = useMemo(() => {
    if (!visibleDrawdownData.length) return null;
    let worst = 0;
    let worstIdx = 0;
    visibleDrawdownData.forEach((row, index) => {
      if (typeof row.drawdown === 'number' && Number.isFinite(row.drawdown) && row.drawdown < worst) {
        worst = row.drawdown;
        worstIdx = index;
      }
    });
    return worst < 0 ? { value: worst, date: visibleDrawdownData[worstIdx].date } : null;
  }, [visibleDrawdownData]);

  const currentDrawdown = useMemo(() => {
    for (let index = visibleDrawdownData.length - 1; index >= 0; index -= 1) {
      const value = visibleDrawdownData[index].drawdown;
      if (typeof value === 'number' && Number.isFinite(value)) return value;
    }
    return null;
  }, [visibleDrawdownData]);

  const visibleSummary = useMemo(() => {
    if (!visibleChartData.length) {
      return { strategy: null, benchmark: null, excess: null };
    }
    const last = visibleChartData[visibleChartData.length - 1];
    const strategy = Number.isFinite(last.strategy) ? last.strategy : null;
    const value = activeBenchmarkKey ? last[activeBenchmarkKey] : null;
    const benchmark = typeof value === 'number' && Number.isFinite(value) ? value : null;
    return {
      strategy,
      benchmark,
      excess: strategy !== null && benchmark !== null && benchmark > -1 ? (1 + strategy) / (1 + benchmark) - 1 : null,
    };
  }, [activeBenchmarkKey, visibleChartData]);

  const firstDate = visibleChartData[0]?.date ?? '';
  const lastDate = visibleChartData[visibleChartData.length - 1]?.date ?? '';
  const hasDrawdown = visibleDrawdownData.some(row => typeof row.drawdown === 'number' && Number.isFinite(row.drawdown));

  const monthlyReturns = useMemo(() => {
    if (!report.length) return [];
    const firstAccount = initialAccount(report);
    if (firstAccount === null) return [];
    const byMonth: Record<string, number[]> = {};
    let prevAccount = firstAccount;
    for (let index = report[0].account_before === undefined ? 1 : 0; index < report.length; index += 1) {
      const row = report[index];
      const account = Number(row.account);
      const date = effectivePerformanceDate(row);
      if (!date || !Number.isFinite(account)) continue;
      const yearMonth = date.slice(0, 7);
      if (!byMonth[yearMonth]) byMonth[yearMonth] = [];
      const dayReturn = (account - prevAccount) / prevAccount;
      byMonth[yearMonth].push(dayReturn);
      prevAccount = account;
    }
    return Object.entries(byMonth).map(([yearMonth, returns]) => {
      const cumulative = returns.reduce((accumulator, value) => accumulator * (1 + value), 1) - 1;
      return { ym: yearMonth, year: yearMonth.slice(0, 4), month: parseInt(yearMonth.slice(5, 7)), return: cumulative };
    });
  }, [report]);

  const monthlyByYear = useMemo(() => {
    const years: Record<string, (number | null)[]> = {};
    for (const month of monthlyReturns) {
      if (!years[month.year]) years[month.year] = Array(12).fill(null);
      years[month.year][month.month - 1] = month.return;
    }
    return years;
  }, [monthlyReturns]);

  const colorReturn = (value: number | null) => {
    if (value === null) return 'text-muted-foreground/40';
    return value >= 0 ? 'text-positive' : 'text-negative';
  };

  const bgReturn = (value: number | null) => {
    if (value === null) return '';
    const intensity = Math.min(Math.abs(value) * 5, 0.28);
    return value >= 0 ? `rgba(34,197,94,${intensity})` : `rgba(239,68,68,${intensity})`;
  };

  const formatPercent = (value: number | null, digits = 2) => value === null ? '—' : `${(value * 100).toFixed(digits)}%`;
  const strategyPointCount = chartData.filter(row => Number.isFinite(row.strategy)).length;
  const performanceThrough = chartData.length ? chartData[chartData.length - 1].date : null;
  const latestRow = report[report.length - 1];
  const isProvisionalMtm = latestRow?.provisional_mtm === true || latestRow?.settlement_status === 'provisional_mtm';
  const hasExposure = chartData.some(row => Number.isFinite(row.pos_ratio));
  const hasTurnover = chartData.some(row => Number.isFinite(row.turnover));
  const hasCapitalUseChart = Boolean(excessBaseline || hasExposure || hasTurnover);

  const comparisonDescriptors = useMemo<ComparisonDescriptor[]>(() => {
    return activeComparisonKeys
      .map(key => comparisonOptions.find(option => option.key === key) ?? null)
      .filter((option): option is NonNullable<typeof option> => Boolean(option && seriesByKey[option.key]))
      .map((option, index) => {
        const isPrimary = option.key === activeBenchmarkKey;
        return {
          key: option.key,
          label: option.label,
          isPrimary,
          tokenName: isPrimary ? 'chart-3' : COMPARISON_TOKENS[index % COMPARISON_TOKENS.length],
        };
      });
  }, [activeBenchmarkKey, activeComparisonKeys, comparisonOptions, seriesByKey]);

  return (
    <div className="space-y-5">
      <Card
        data-testid="equity-curve-container"
        data-strategy-point-count={String(strategyPointCount)}
        data-default-benchmark={excessBaseline ?? 'unavailable'}
        data-comparison-count={String(comparisonDescriptors.length)}
        data-realized-through={performanceThrough ?? 'unavailable'}
        data-equity-status={isProvisionalMtm ? 'provisional_mtm' : 'settled'}
        data-range={selectedRange ? 'custom' : rangeKey}
      >
        <CardHeader className="border-b pb-3">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <CardTitle className="text-sm font-semibold">Equity Curve</CardTitle>
              {performanceThrough && (
                <p className="mt-1 text-[10px] text-muted-foreground">
                  {isProvisionalMtm ? `Provisional MTM through ${performanceThrough}` : `Settled returns through ${performanceThrough}`}
                </p>
              )}
            </div>
            <div className="flex flex-wrap items-center justify-end gap-2">
              <ChartBenchmarkControl
                options={comparisonOptions}
                primaryKey={activeBenchmarkKey}
                selectedKeys={activeComparisonKeys}
                unavailableLabel={declaredBenchmark ? `${declaredBenchmark.label} unavailable` : undefined}
                onPrimaryChange={handlePrimaryBenchmarkChange}
                onToggle={handleComparisonToggle}
              />
              <div aria-label="Performance range" className="inline-flex max-w-full flex-wrap rounded-md border bg-muted/20 p-0.5">
                {RANGE_OPTIONS.map(option => (
                  <button
                    key={option.key}
                    type="button"
                    aria-pressed={!selectedRange && rangeKey === option.key}
                    onClick={() => { setRangeKey(option.key); setCustomRange(null); }}
                    className={cn(
                      'research-touch min-h-9 rounded px-2 py-1 text-xs font-medium transition-colors',
                      !selectedRange && rangeKey === option.key
                        ? 'bg-background text-foreground shadow-sm'
                        : 'text-muted-foreground hover:text-foreground',
                    )}
                  >
                    {option.label}
                  </button>
                ))}
              </div>
            </div>
          </div>
          <p data-testid="visible-period-dates" className="mt-2 text-[10px] text-muted-foreground">
            {visibleChartData.length ? `${visibleChartData[0].date} – ${visibleChartData[visibleChartData.length - 1].date}` : 'No observations in this range'}
            {` · ${visibleChartData.length} observations · Chart comparison`}
          </p>
          {visibleChartData.length > 0 && <div data-testid="chart-return-basis" className="mt-2 space-y-1 text-xs leading-relaxed text-muted-foreground">
            <p>Observed-range comparison, not the published source return. The selected dates and opening wealth can differ from the headline metrics.</p>
            <p>Strategy anchor: {startIndex === 0 && report[0]?.account_before !== undefined
              ? 'declared opening wealth before the first observation; includes the first interval.'
              : `wealth at the first selected observation (${firstDate}); excludes the interval ending at that observation.`}</p>
            <p>Benchmark anchor: {activeBenchmark && startIndex === 0 && report[0]?.[`${activeBenchmark.field}_before`] !== undefined
              ? 'declared opening wealth before the first observation.'
              : activeBenchmark ? `first selected observation (${firstDate}).` : 'unavailable for the declared benchmark.'}</p>
            {visibleChartData.some(row => row.provisional_mtm) && <p>The selected range includes {visibleChartData.filter(row => row.provisional_mtm).length} provisional observation(s): unsettled marks at the data cutoff, not completed holding intervals.</p>}
          </div>}
          {visibleChartData.length === 1 && startIndex > 0 && <p className="mt-1 text-xs text-muted-foreground">Only one observation in this interval.</p>}
          {chartData.length > 0 && <details className="mt-2 text-xs text-muted-foreground">
            <summary className="research-touch min-h-9 cursor-pointer py-2">Custom dates</summary>
            <div className="grid grid-cols-1 gap-3 py-2 sm:grid-cols-2">
              <label className="min-w-0">From
                <input type="date" aria-label="Performance start date" value={firstDate}
                  min={chartData[0].date} max={lastDate}
                  onChange={event => selectDate('start', event.target.value)}
                  className="mt-1 block min-h-10 w-full min-w-0 rounded-md border bg-background px-2 text-foreground" />
              </label>
              <label className="min-w-0">Through
                <input type="date" aria-label="Performance end date" value={lastDate}
                  min={firstDate} max={chartData[chartData.length - 1].date}
                  onChange={event => selectDate('end', event.target.value)}
                  className="mt-1 block min-h-10 w-full min-w-0 rounded-md border bg-background px-2 text-foreground" />
              </label>
            </div>
            <p className="pb-2">Dates snap to observed settlements. Choose a preset to reset the range.</p>
          </details>}
          <div className="mt-3 grid grid-cols-2 gap-x-6 gap-y-3 border-t pt-3 sm:grid-cols-4">
            <div>
              <p className="text-[10px] uppercase tracking-wide text-muted-foreground">Strategy · chart return</p>
              <p data-testid="visible-strategy-return" className={cn('mt-1 font-mono text-sm font-semibold tabular-nums', colorReturn(visibleSummary.strategy))}>{formatPercent(visibleSummary.strategy)}</p>
            </div>
            <div>
              <p className="text-[10px] uppercase tracking-wide text-muted-foreground">{excessBaseline ?? 'Benchmark'}</p>
              <p data-testid="visible-benchmark-return" className={cn('mt-1 font-mono text-sm font-semibold tabular-nums', colorReturn(visibleSummary.benchmark))}>{formatPercent(visibleSummary.benchmark)}</p>
            </div>
            <div>
              <p className="text-[10px] uppercase tracking-wide text-muted-foreground">Relative excess</p>
              <p data-testid="visible-excess-return" className={cn('mt-1 font-mono text-sm font-semibold tabular-nums', colorReturn(visibleSummary.excess))}>{formatPercent(visibleSummary.excess)}</p>
            </div>
            <div>
              <p className="text-[10px] uppercase tracking-wide text-muted-foreground">Max drawdown (chart)</p>
              <p
                data-testid="max-drawdown-stat"
                title="Computed from the displayed equity series over the selected range: equity/peak − 1. The sealed Bundle v2 max-drawdown metric may differ."
                className="mt-1 font-mono text-sm font-semibold tabular-nums text-negative"
              >{hasDrawdown ? formatPercent(visibleMaxDrawdown?.value ?? 0) : '—'}</p>
            </div>
          </div>
          {visibleChartData.length > 0 && visibleSummary.benchmark === null && <p role="note" className="mt-2 text-xs text-muted-foreground">
            Benchmark and relative excess unavailable: {activeBenchmark?.label ?? declaredBenchmark?.label ?? 'the declared benchmark'} has no valid wealth series at both selected boundaries. Published source metrics are retained separately; another comparison is not substituted automatically.
          </p>}
          <details className="mt-2 text-xs text-muted-foreground">
            <summary className="research-touch min-h-9 cursor-pointer py-2">How to read this chart</summary>
            <p className="mb-2 leading-relaxed">Curves are rebased to the selected observations. Initial gains or losses are included only where opening wealth is explicitly declared; otherwise the interval ending at the first observation is excluded. Missing data stays unavailable.</p>
            <p data-testid="drawdown-provenance" className="mb-2 leading-relaxed">
              Chart drawdown uses equity/peak − 1 within the selected range. The sealed Bundle v2 metric may differ. Sparse settlements do not imply daily coverage; provisional MTM is not settled performance.
            </p>
          </details>
        </CardHeader>
        <CardContent className="pt-3">
          <div role="group" aria-label="Equity curve series legend" className="mb-2 flex flex-wrap items-center justify-end gap-x-3 gap-y-1 text-[11px]">
            <button
              type="button"
              aria-pressed={!hiddenSeries.strategy}
              onClick={() => toggleSeriesKey('strategy')}
              className={cn(
                'inline-flex items-center gap-1.5 rounded px-1.5 py-0.5 transition-opacity hover:bg-muted/40',
                hiddenSeries.strategy ? 'opacity-40 line-through' : 'text-foreground',
              )}
            >
              <span aria-hidden="true" className="inline-block h-2 w-2 rounded-full" style={{ backgroundColor: 'hsl(var(--primary))' }} />
              Alpha Engine
            </button>
            {comparisonDescriptors.map(option => (
              <button
                key={option.key}
                type="button"
                data-testid="benchmark-line"
                data-key={option.key}
                aria-pressed={!hiddenSeries[option.key]}
                onClick={() => toggleSeriesKey(option.key)}
                className={cn(
                  'inline-flex items-center gap-1.5 rounded px-1.5 py-0.5 transition-opacity hover:bg-muted/40',
                  hiddenSeries[option.key] ? 'opacity-40 line-through' : 'text-foreground',
                )}
              >
                <span
                  aria-hidden="true"
                  className={cn('inline-block w-3 border-t-2', option.isPrimary && 'border-dashed')}
                  style={{ borderColor: `hsl(var(--${option.tokenName}))` }}
                />
                {option.label}
              </button>
            ))}
          </div>
          <div className="h-[300px] sm:h-[360px]">
            <EquityLightweightPane
              rows={visibleChartData}
              comparisons={comparisonDescriptors}
              hiddenSeries={hiddenSeries}
              syncGroup={syncGroup}
            />
          </div>
        </CardContent>
      </Card>

      {visibleDrawdownData.length > 0 && (
        <Card data-testid="drawdown-container">
          <CardHeader className="border-b pb-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <CardTitle className="text-sm font-semibold">Drawdown</CardTitle>
              <span className="text-xs text-muted-foreground">Selected period · {firstDate} – {lastDate}</span>
              <div className="flex items-center gap-3 font-mono text-[11px] tabular-nums">
                {currentDrawdown !== null && <span className="text-muted-foreground">Current {formatPercent(currentDrawdown)}</span>}
                {visibleMaxDrawdown && (
                  <span
                    data-testid="drawdown-card-max"
                    title="Chart-derived (equity/peak − 1) over the selected range; the sealed Bundle v2 metric may differ."
                    className="text-negative"
                  >Max {formatPercent(visibleMaxDrawdown.value)} · {visibleMaxDrawdown.date}</span>
                )}
              </div>
            </div>
          </CardHeader>
          <CardContent className="h-[180px] pt-4 sm:h-[210px]">
            <DrawdownLightweightPane rows={visibleDrawdownData} syncGroup={syncGroup} />
          </CardContent>
        </Card>
      )}

      {monthlyReturns.length > 0 && (
        <Card>
          <CardHeader className="border-b pb-3">
            <CardTitle className="text-sm font-semibold">Monthly Returns</CardTitle>
          </CardHeader>
          <CardContent className="overflow-x-auto pt-4">
            <table className="w-full min-w-[760px] text-xs">
              <thead>
                <tr>
                  <th className="py-1 pr-3 text-left font-medium text-muted-foreground">Year</th>
                  {['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'].map(month => (
                    <th key={month} className="px-1 py-1 text-center font-medium text-muted-foreground">{month}</th>
                  ))}
                  <th className="py-1 pl-3 text-center font-medium text-muted-foreground">Total</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(monthlyByYear).sort(([left], [right]) => left.localeCompare(right)).map(([year, months]) => {
                  const yearTotal = months.reduce((accumulator, value) => accumulator !== null && value !== null ? accumulator * (1 + value) : accumulator, 1 as number | null);
                  const yearReturn = yearTotal !== null ? yearTotal - 1 : null;
                  return (
                    <tr key={year}>
                      <td className="py-1 pr-3 font-mono font-medium tabular-nums">{year}</td>
                      {months.map((value, index) => (
                        <td key={index} className="px-1 py-1 text-center">
                          <span className={cn('block rounded px-1.5 py-1 font-mono tabular-nums', colorReturn(value))} style={{ backgroundColor: bgReturn(value) }}>
                            {value !== null ? `${(value * 100).toFixed(1)}%` : '—'}
                          </span>
                        </td>
                      ))}
                      <td className="py-1 pl-3 text-center">
                        <span className={cn('block rounded px-1.5 py-1 font-mono font-medium tabular-nums', colorReturn(yearReturn))} style={{ backgroundColor: bgReturn(yearReturn) }}>
                          {yearReturn !== null ? `${(yearReturn * 100).toFixed(1)}%` : '—'}
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </CardContent>
        </Card>
      )}

      {hasCapitalUseChart && (
        <Card>
          <CardHeader className="border-b pb-3">
            <CardTitle className="text-sm font-semibold">{excessBaseline ? 'Relative Performance & Capital Use' : 'Capital Use'}</CardTitle>
            <p className="mt-1 text-[10px] text-muted-foreground">
              {excessBaseline ? `Relative excess vs ${excessBaseline}` : 'Portfolio usage'}{hasExposure ? ' · invested ratio' : ''}{hasTurnover ? ' · turnover' : ''}
            </p>
          </CardHeader>
          <CardContent className="pt-3">
            <div role="group" aria-label="Capital use series legend" className="mb-2 flex flex-wrap items-center justify-end gap-x-3 gap-y-1 text-[11px]">
              {excessBaseline && (
                <button
                  type="button"
                  aria-pressed={!hiddenSeries.excess}
                  onClick={() => toggleSeriesKey('excess')}
                  className={cn(
                    'inline-flex items-center gap-1.5 rounded px-1.5 py-0.5 transition-opacity hover:bg-muted/40',
                    hiddenSeries.excess ? 'opacity-40 line-through' : 'text-foreground',
                  )}
                >
                  <span aria-hidden="true" className="inline-block h-2 w-2 rounded-full" style={{ backgroundColor: 'hsl(var(--primary))' }} />
                  Relative excess vs {excessBaseline}
                </button>
              )}
              {hasExposure && (
                <button
                  type="button"
                  aria-pressed={!hiddenSeries.pos_ratio}
                  onClick={() => toggleSeriesKey('pos_ratio')}
                  className={cn(
                    'inline-flex items-center gap-1.5 rounded px-1.5 py-0.5 transition-opacity hover:bg-muted/40',
                    hiddenSeries.pos_ratio ? 'opacity-40 line-through' : 'text-foreground',
                  )}
                >
                  <span aria-hidden="true" className="inline-block h-2 w-2 rounded-full" style={{ backgroundColor: 'hsl(var(--info))' }} />
                  Invested Ratio
                </button>
              )}
              {hasTurnover && (
                <button
                  type="button"
                  aria-pressed={!hiddenSeries.turnover}
                  onClick={() => toggleSeriesKey('turnover')}
                  className={cn(
                    'inline-flex items-center gap-1.5 rounded px-1.5 py-0.5 transition-opacity hover:bg-muted/40',
                    hiddenSeries.turnover ? 'opacity-40 line-through' : 'text-foreground',
                  )}
                >
                  <span aria-hidden="true" className="inline-block h-2 w-2 rounded-sm" style={{ backgroundColor: 'hsl(var(--muted-foreground))' }} />
                  Turnover
                </button>
              )}
            </div>
            <div className="h-[200px] sm:h-[230px]">
              <CapitalUseLightweightPane
                rows={visibleChartData}
                excessBaseline={excessBaseline}
                hasExposure={hasExposure}
                hasTurnover={hasTurnover}
                hiddenSeries={hiddenSeries}
                syncGroup={syncGroup}
              />
            </div>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
