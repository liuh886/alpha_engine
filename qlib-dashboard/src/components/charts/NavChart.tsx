import { useEffect, useMemo, useRef, useState } from 'react';
import {
  LineSeries,
  LineStyle,
  createChart,
  createSeriesMarkers,
  type AutoscaleInfo,
  type IChartApi,
  type IPriceLine,
  type IRange,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type MouseEventParams,
  type SeriesMarker,
  type Time,
} from 'lightweight-charts';
import { alignNavSeries, type NavMarker, type NavPoint } from '@/lib/nav-series';
import { markerSideLabel } from '@/lib/chart-markers';
import { chartTheme, isDarkTheme, resolveCssTokenColor } from '@/lib/chart-theme';
import {
  applyBaseChartTheme,
  clampTooltipPosition,
  createBaseChartOptions,
  findLatestDateAtOrBefore,
  lightweightTimeToDate,
  observeDocumentTheme,
  type ChartSyncGroup,
} from '@/lib/lightweight-chart-sync';
import { MarkerLegend } from '@/components/charts/MarkerLegend';
import {
  isPerformanceDate,
  type HorizonCoverage,
  type HorizonCoverageReason,
} from '@/lib/performancePeriods';
import { cn } from '@/lib/utils';

export interface NavChartSeries {
  key: string;
  label: string;
  nav: NavPoint[];
  emphasis?: 'primary' | 'baseline' | 'model';
  /**
   * Allows a non-primary series to stay solid. Model overlays use this so the
   * dashed style remains a baseline cue rather than a generic comparison cue.
   */
  dashed?: boolean;
  /**
   * Allowed foundation token, for example `chart-2`, `positive` or the
   * identity-overflow `muted-foreground`.
   */
  colorToken?: string;
}

export interface NavChartRow {
  date: string;
  [key: string]: string | number;
}

export interface NavChartModel {
  rows: NavChartRow[];
  startDate: string | null;
  endDate: string | null;
}

export interface NavChartProps {
  series: NavChartSeries[];
  markers?: NavMarker[];
  height?: number;
  periodLabel: string;
  coverage?: HorizonCoverage;
  emptyReason?: string;
  onMarkerSelect?: (marker: NavMarker) => void;
  /** Date of the marker currently announced by the surrounding panel. */
  selectedMarkerDate?: string | null;
  /** Optional spoken summary of window and headline returns for the figure. */
  summaryLabel?: string;
  /** Hide the built-in swatch legend when a richer legend is rendered above. */
  seriesLegend?: boolean;
  /** When set, discloses which entity the activity markers describe. */
  markerScope?: string;
  /** Optional multi-pane sync group (e.g. synced with VIX context pane). */
  syncGroup?: ChartSyncGroup | null;
}

const INDEX_FORMAT = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const AXIS_INDEX_FORMAT = new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 });
const PERCENT_FORMAT = new Intl.NumberFormat('en-US', {
  style: 'percent',
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
  signDisplay: 'exceptZero',
});
const DATE_FORMAT = new Intl.DateTimeFormat('en-US', {
  year: 'numeric',
  month: 'short',
  day: 'numeric',
  timeZone: 'UTC',
});

const BASELINE_TOKENS = ['chart-2', 'chart-3', 'chart-4', 'chart-5', 'chart-6'] as const;
const ALLOWED_TOKENS: ReadonlySet<string> = new Set<string>([
  'chart-1', 'chart-2', 'chart-3', 'chart-4', 'chart-5', 'chart-6',
  'primary', 'positive', 'negative', 'warning', 'muted-foreground',
]);

const COVERAGE_REASON_TEXT: Record<HorizonCoverageReason, string> = {
  covered: 'The requested window is fully covered.',
  short_history: 'History starts after the requested window.',
  truncated_window: 'Retained history does not reach the requested start.',
  coarse_cadence: 'Observations are less frequent than the weekly horizon requires.',
  insufficient_observations: 'Too few observations fall inside this window.',
  invalid_dates: 'No valid observation dates are retained.',
};

function valuesByDate(nav: NavPoint[]): Map<string, number> {
  const values = new Map<string, number>();
  if (!Array.isArray(nav)) return values;
  for (const point of nav) {
    if (!point || !isPerformanceDate(point.date) || !Number.isFinite(point.value) || point.value <= 0) continue;
    values.set(point.date, point.value);
  }
  return values;
}

/**
 * Exact-date aligned chart rows, rebased to 100 at the first common
 * observation. No interpolation, snapping or synthetic dates are introduced.
 */
export function buildNavChartModel(series: NavChartSeries[]): NavChartModel {
  const active = Array.isArray(series)
    ? series.filter(candidate => candidate && typeof candidate.key === 'string' && candidate.key !== '')
    : [];
  if (active.length === 0) return { rows: [], startDate: null, endDate: null };

  const maps = active.map(candidate => valuesByDate(candidate.nav));
  let dates: string[];
  if (maps.length === 1) {
    dates = [...maps[0].keys()].sort();
  } else if (maps.length === 2) {
    dates = alignNavSeries(active[0].nav, active[1].nav).map(point => point.date);
  } else {
    dates = [...maps[0].keys()]
      .filter(date => maps.every(map => map.has(date)))
      .sort();
  }
  if (dates.length === 0) return { rows: [], startDate: null, endDate: null };

  const bases = maps.map(map => map.get(dates[0]) as number);
  const rows = dates.map(date => {
    const row: NavChartRow = { date };
    active.forEach((candidate, index) => {
      row[candidate.key] = ((maps[index].get(date) as number) / bases[index]) * 100;
    });
    return row;
  });

  return { rows, startDate: dates[0], endDate: dates[dates.length - 1] };
}

function tokenNameFor(series: NavChartSeries, index: number, primaryIndex: number): string {
  if (series.colorToken && ALLOWED_TOKENS.has(series.colorToken)) return series.colorToken;
  if (index === primaryIndex) return 'chart-1';
  let rank = 0;
  for (let candidate = 0; candidate < index; candidate += 1) {
    if (candidate !== primaryIndex) rank += 1;
  }
  return BASELINE_TOKENS[rank % BASELINE_TOKENS.length];
}

function seriesRoleLabel(series: NavChartSeries, index: number, primaryIndex: number): string {
  if (index === primaryIndex) return 'Primary';
  if (series.emphasis === 'baseline') return 'Baseline';
  if (series.emphasis === 'model') return 'Model';
  return 'Comparison';
}

function formatChartDate(date: string): string {
  if (!isPerformanceDate(date)) return date;
  return DATE_FORMAT.format(new Date(`${date}T00:00:00Z`));
}

function markerSummary(marker: NavMarker): string {
  const tradeLabel = marker.count === 1 ? 'trade' : 'trades';
  const parts = [`${markerSideLabel(marker.side)}, ${marker.count} ${tradeLabel}`, `date ${marker.date}`];
  if (marker.instruments.length > 0) parts.push(`instruments ${marker.instruments.join(', ')}`);
  if (marker.reasons.length > 0) parts.push(`reasons ${marker.reasons.join('; ')}`);
  if (marker.netWeightDelta !== null) parts.push(`net weight change ${PERCENT_FORMAT.format(marker.netWeightDelta)}`);
  return parts.join('; ');
}

function coverageDisclosure(coverage: HorizonCoverage): string {
  const first = coverage.firstObservation ?? 'unavailable';
  const prefix = coverage.state === 'partial' ? 'Partial coverage' : 'Coverage unavailable';
  return `${prefix}: first observation ${first}. ${COVERAGE_REASON_TEXT[coverage.reason]}`;
}

function navAutoscale(original: () => AutoscaleInfo | null): AutoscaleInfo | null {
  const info = original();
  if (!info?.priceRange) return info;
  const { minValue, maxValue } = info.priceRange;
  if (!Number.isFinite(minValue) || !Number.isFinite(maxValue)) return info;
  const low = Math.min(minValue, 100);
  const high = Math.max(maxValue, 100);
  const pad = Math.max((high - low) * 0.08, 1.5);
  return { ...info, priceRange: { minValue: low - pad, maxValue: high + pad } };
}

function toNavSeriesMarkers(markers: readonly NavMarker[], isDark: boolean): SeriesMarker<Time>[] {
  const positive = resolveCssTokenColor('positive', isDark);
  const negative = resolveCssTokenColor('negative', isDark);
  const warning = resolveCssTokenColor('warning', isDark);
  return [...markers]
    .sort((left, right) => left.date.localeCompare(right.date))
    .map(marker => ({
      time: marker.date as Time,
      id: marker.date,
      size: 1,
      position: marker.side === 'buy' ? ('belowBar' as const) : ('aboveBar' as const),
      shape: marker.side === 'buy'
        ? ('arrowUp' as const)
        : marker.side === 'sell'
          ? ('arrowDown' as const)
          : ('circle' as const),
      color: marker.side === 'buy' ? positive : marker.side === 'sell' ? negative : warning,
    }));
}

export interface NavChartTooltipValue {
  dataKey?: string | number;
  name?: string | number;
  value?: number | string | null;
}

export interface NavChartTooltipProps {
  active?: boolean;
  payload?: NavChartTooltipValue[];
  label?: string | number;
  labels?: Record<string, string>;
  markers?: NavMarker[];
}

/** Chart tooltip with fixed en-US formatting and no rounding of retained data. */
export function NavChartTooltip({ active, payload, label, labels, markers }: NavChartTooltipProps) {
  if (!active || !payload || payload.length === 0 || label === undefined || label === null) return null;
  const date = String(label);
  const marker = markers?.find(candidate => candidate.date === date) ?? null;

  return (
    <div
      data-testid="nav-chart-tooltip"
      className="min-w-[190px] rounded-md border bg-popover p-2.5 text-[11px] text-popover-foreground shadow-card"
    >
      <p className="mb-1.5 flex flex-wrap items-center gap-1.5 border-b pb-1.5">
        <span data-testid="nav-chart-tooltip-date" className="rounded bg-primary/10 px-1.5 py-0.5 font-semibold tabular-nums text-primary">
          {formatChartDate(date)}
        </span>
        <span className="text-[9px] font-medium uppercase tracking-[0.08em] text-muted-foreground">Observation date</span>
      </p>
      <ul className="space-y-0.5">
        {payload.map(item => {
          const key = String(item.dataKey ?? item.name ?? '');
          const numeric = typeof item.value === 'number'
            ? item.value
            : item.value === null || item.value === undefined
              ? Number.NaN
              : Number(item.value);
          const value = Number.isFinite(numeric) ? numeric : null;
          return (
            <li key={key} className="flex items-baseline justify-between gap-3">
              <span className="min-w-0 truncate text-muted-foreground">{labels?.[key] ?? String(item.name ?? key)}</span>
              <span className="shrink-0 font-mono tabular-nums">
                {value === null ? '—' : `${INDEX_FORMAT.format(value)} · ${PERCENT_FORMAT.format(value / 100 - 1)}`}
              </span>
            </li>
          );
        })}
      </ul>
      {marker && (
        <div data-testid="nav-chart-tooltip-marker" className="mt-1.5 border-t pt-1.5">
          <p className="font-semibold">
            {markerSideLabel(marker.side)} · {marker.count} {marker.count === 1 ? 'trade' : 'trades'}
          </p>
          {marker.instruments.length > 0 && (
            <p className="text-muted-foreground">Instruments: {marker.instruments.join(', ')}</p>
          )}
          {marker.reasons.length > 0 && (
            <p className="text-muted-foreground">Reasons: {marker.reasons.join('; ')}</p>
          )}
          {marker.netWeightDelta !== null && (
            <p className="text-muted-foreground">Net weight change: {PERCENT_FORMAT.format(marker.netWeightDelta)}</p>
          )}
        </div>
      )}
    </div>
  );
}

interface HoverState {
  date: string;
  x: number;
  y: number;
  primaryY: number | null;
}

/**
 * Same-market NAV comparison indexed to 100 at the first exact-date common
 * observation, powered by TradingView Lightweight Charts v5 with smooth
 * pan/zoom, synchronized crosshair/time-scale, and side-coded activity markers.
 */
export function NavChart({
  series,
  markers = [],
  height = 320,
  periodLabel,
  coverage,
  emptyReason,
  onMarkerSelect,
  selectedMarkerDate = null,
  summaryLabel,
  seriesLegend = true,
  markerScope,
  syncGroup = null,
}: NavChartProps) {
  const model = useMemo(() => buildNavChartModel(series), [series]);
  const activeSeries = useMemo(() => (Array.isArray(series) ? series : []), [series]);
  const explicitPrimary = activeSeries.findIndex(candidate => candidate.emphasis === 'primary');
  const primaryIndex = explicitPrimary >= 0 ? explicitPrimary : 0;
  const primarySeries = activeSeries[primaryIndex] ?? null;
  const primaryKey = primarySeries?.key ?? null;
  const tokenNames = useMemo(
    () => activeSeries.map((candidate, index) => tokenNameFor(candidate, index, primaryIndex)),
    [activeSeries, primaryIndex],
  );
  const domColors = useMemo(
    () => tokenNames.map(name => `hsl(var(--${name}))`),
    [tokenNames],
  );
  const labels = useMemo(
    () => Object.fromEntries(activeSeries.map(candidate => [candidate.key, candidate.label])) as Record<string, string>,
    [activeSeries],
  );
  const rowByDate = useMemo(() => new Map(model.rows.map(row => [row.date, row])), [model.rows]);
  const sortedDates = useMemo(() => model.rows.map(row => row.date), [model.rows]);
  const chartDates = useMemo(() => new Set(sortedDates), [sortedDates]);
  const visibleMarkers = useMemo(
    () => (Array.isArray(markers) ? markers : []).filter(marker => chartDates.has(marker.date)),
    [chartDates, markers],
  );
  const hiddenMarkerCount = Math.max(0, (Array.isArray(markers) ? markers : []).length - visibleMarkers.length);
  const markerByDate = useMemo(
    () => new Map(visibleMarkers.map(marker => [marker.date, marker])),
    [visibleMarkers],
  );

  const hasData = model.rows.length >= 2 && primarySeries !== null;
  const resolvedHeight = Number.isFinite(height) && height > 0 ? height : 320;
  const hiddenMarkerText = hiddenMarkerCount === 1
    ? '1 activity marker falls outside the aligned window or does not match a retained observation date and is not drawn.'
    : `${hiddenMarkerCount} activity markers fall outside the aligned window or do not match retained observation dates and are not drawn.`;

  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesMapRef = useRef<Map<string, ISeriesApi<'Line'>>>(new Map());
  const markersPluginRef = useRef<{ key: string; plugin: ISeriesMarkersPluginApi<Time> } | null>(null);
  const baseline100Ref = useRef<{ key: string; line: IPriceLine } | null>(null);
  const [canvasSupported, setCanvasSupported] = useState(true);
  const [themeTick, setThemeTick] = useState(0);
  const [hoverState, setHoverState] = useState<HoverState | null>(null);

  // Refs kept fresh so chart callbacks never capture stale closures.
  const rowByDateRef = useRef(rowByDate);
  rowByDateRef.current = rowByDate;
  const sortedDatesRef = useRef(sortedDates);
  sortedDatesRef.current = sortedDates;
  const primaryKeyRef = useRef(primaryKey);
  primaryKeyRef.current = primaryKey;
  const markerByDateRef = useRef(markerByDate);
  markerByDateRef.current = markerByDate;
  const onMarkerSelectRef = useRef(onMarkerSelect);
  onMarkerSelectRef.current = onMarkerSelect;
  const syncGroupRef = useRef(syncGroup);
  syncGroupRef.current = syncGroup;

  // Mount one Lightweight Charts instance while `hasData` is true.
  useEffect(() => {
    if (!hasData) return;
    const container = containerRef.current;
    if (!container) return;

    const dark = isDarkTheme();
    const theme = chartTheme(dark);
    let chart: IChartApi;
    try {
      chart = createChart(container, createBaseChartOptions(theme, {
        rightPriceScale: {
          borderVisible: false,
          scaleMargins: { top: 0.1, bottom: 0.1 },
        },
        localization: {
          priceFormatter: (value: number) => AXIS_INDEX_FORMAT.format(value),
        },
      }));
    } catch {
      setCanvasSupported(false);
      return;
    }

    setCanvasSupported(true);
    chartRef.current = chart;

    const handleCrosshair = (param: MouseEventParams) => {
      if (!param.point) {
        setHoverState(null);
        syncGroupRef.current?.notifyCrosshair('nav', null);
        return;
      }
      const date = lightweightTimeToDate(param.time);
      const row = date ? rowByDateRef.current.get(date) : undefined;
      if (!date || !row) {
        setHoverState(null);
        syncGroupRef.current?.notifyCrosshair('nav', null);
        return;
      }
      const key = primaryKeyRef.current;
      const primaryHandle = key ? seriesMapRef.current.get(key) : null;
      const rawValue = key ? row[key] : undefined;
      const coord = primaryHandle && typeof rawValue === 'number' && Number.isFinite(rawValue)
        ? primaryHandle.priceToCoordinate(rawValue)
        : null;
      const primaryY = typeof coord === 'number' && Number.isFinite(coord) ? coord : param.point.y;
      setHoverState({ date, x: param.point.x, y: param.point.y, primaryY });
      syncGroupRef.current?.notifyCrosshair('nav', date);
    };

    const handleClick = (param: MouseEventParams) => {
      const date = lightweightTimeToDate(param.time);
      if (!date) return;
      const hit = markerByDateRef.current.get(date);
      if (hit) onMarkerSelectRef.current?.(hit);
    };

    const handleVisibleRange = (range: IRange<Time> | null) => {
      syncGroupRef.current?.notifyTimeRange('nav', range);
    };

    chart.subscribeCrosshairMove(handleCrosshair);
    chart.subscribeClick(handleClick);
    chart.timeScale().subscribeVisibleTimeRangeChange(handleVisibleRange);

    const stopThemeObserver = observeDocumentTheme((_isDark, nextTheme) => {
      applyBaseChartTheme(chart, nextTheme);
      setThemeTick(tick => tick + 1);
    });

    const liveSeriesMap = seriesMapRef.current;
    return () => {
      stopThemeObserver();
      chart.unsubscribeCrosshairMove(handleCrosshair);
      chart.unsubscribeClick(handleClick);
      chart.timeScale().unsubscribeVisibleTimeRangeChange(handleVisibleRange);
      chart.remove();
      chartRef.current = null;
      liveSeriesMap.clear();
      markersPluginRef.current = null;
      baseline100Ref.current = null;
      setHoverState(null);
    };
  }, [hasData]);

  // Register with optional sync group (e.g. synced with VIX context pane).
  useEffect(() => {
    const chart = chartRef.current;
    if (!hasData || !chart || !syncGroup) return;
    return syncGroup.register('nav', {
      chart,
      getPrimarySeries: () => (primaryKeyRef.current ? seriesMapRef.current.get(primaryKeyRef.current) ?? null : null),
      resolveHoverPoint: (date: string) => {
        const matched = rowByDateRef.current.has(date)
          ? date
          : findLatestDateAtOrBefore(sortedDatesRef.current, date);
        if (!matched) return null;
        const row = rowByDateRef.current.get(matched);
        const key = primaryKeyRef.current;
        const value = row && key ? Number(row[key]) : Number.NaN;
        return Number.isFinite(value) ? { time: matched, price: value } : null;
      },
      onSyncHover: (date: string | null) => {
        if (!date) {
          setHoverState(null);
          return;
        }
        const row = rowByDateRef.current.get(date);
        const key = primaryKeyRef.current;
        if (!row || !key) {
          setHoverState(null);
          return;
        }
        const primaryHandle = seriesMapRef.current.get(key);
        const value = Number(row[key]);
        const coordY = primaryHandle && Number.isFinite(value) ? primaryHandle.priceToCoordinate(value) : null;
        const coordX = chart.timeScale().timeToCoordinate(date as Time);
        setHoverState({
          date,
          x: typeof coordX === 'number' && Number.isFinite(coordX) ? coordX : 24,
          y: typeof coordY === 'number' && Number.isFinite(coordY) ? coordY : 24,
          primaryY: typeof coordY === 'number' && Number.isFinite(coordY) ? coordY : null,
        });
      },
    });
  }, [hasData, syncGroup]);

  // Update series data, styles, 100 reference line, and activity markers in place.
  useEffect(() => {
    const chart = chartRef.current;
    if (!hasData || !chart) return;

    const dark = isDarkTheme();
    const theme = chartTheme(dark);
    const live = seriesMapRef.current;
    const wantedKeys = new Set(activeSeries.map(candidate => candidate.key));

    for (const [key, handle] of [...live.entries()]) {
      if (!wantedKeys.has(key)) {
        if (markersPluginRef.current?.key === key) markersPluginRef.current = null;
        if (baseline100Ref.current?.key === key) baseline100Ref.current = null;
        chart.removeSeries(handle);
        live.delete(key);
      }
    }

    activeSeries.forEach((candidate, index) => {
      const isPrimary = index === primaryIndex;
      const isDashed = !isPrimary && candidate.dashed !== false;
      const color = resolveCssTokenColor(tokenNames[index], dark);
      const options = {
        color,
        lineWidth: (isPrimary ? 2 : candidate.emphasis === 'baseline' ? 1 : 2) as 1 | 2 | 3 | 4,
        lineStyle: isDashed ? LineStyle.Dashed : LineStyle.Solid,
        priceLineVisible: false,
        lastValueVisible: false,
        crosshairMarkerVisible: true,
        priceFormat: {
          type: 'custom' as const,
          formatter: (value: number) => AXIS_INDEX_FORMAT.format(value),
          minMove: 0.01,
        },
        ...(isPrimary ? { autoscaleInfoProvider: navAutoscale } : {}),
      };

      let handle = live.get(candidate.key);
      if (!handle) {
        handle = chart.addSeries(LineSeries, options);
        live.set(candidate.key, handle);
      } else {
        handle.applyOptions(options);
      }

      const data = model.rows
        .map(row => ({ time: row.date as Time, value: Number(row[candidate.key]) }))
        .filter(point => Number.isFinite(point.value));
      handle.setData(data);
    });

    if (primaryKey) {
      const primaryHandle = live.get(primaryKey);
      if (primaryHandle) {
        if (baseline100Ref.current && baseline100Ref.current.key !== primaryKey) {
          const previousSeries = live.get(baseline100Ref.current.key);
          previousSeries?.removePriceLine(baseline100Ref.current.line);
          baseline100Ref.current = null;
        }
        if (!baseline100Ref.current) {
          const line = primaryHandle.createPriceLine({
            price: 100,
            color: theme.grid,
            lineWidth: 1,
            lineStyle: LineStyle.Dashed,
            axisLabelVisible: false,
            title: '',
          });
          baseline100Ref.current = { key: primaryKey, line };
        } else {
          baseline100Ref.current.line.applyOptions({ color: theme.grid });
        }

        if (markersPluginRef.current && markersPluginRef.current.key !== primaryKey) {
          markersPluginRef.current.plugin.setMarkers([]);
          markersPluginRef.current = null;
        }
        if (!markersPluginRef.current) {
          markersPluginRef.current = {
            key: primaryKey,
            plugin: createSeriesMarkers(primaryHandle, toNavSeriesMarkers(visibleMarkers, dark)),
          };
        } else {
          markersPluginRef.current.plugin.setMarkers(toNavSeriesMarkers(visibleMarkers, dark));
        }
      }
    }
  }, [activeSeries, hasData, model.rows, primaryIndex, primaryKey, themeTick, tokenNames, visibleMarkers]);

  // Fit content when the aligned observation window changes.
  useEffect(() => {
    if (!hasData) return;
    chartRef.current?.timeScale().fitContent();
  }, [hasData, model.startDate, model.endDate, model.rows.length]);

  const hoverPayload = useMemo<NavChartTooltipValue[]>(() => {
    if (!hoverState) return [];
    const row = rowByDate.get(hoverState.date);
    if (!row) return [];
    return activeSeries.map(candidate => ({
      dataKey: candidate.key,
      name: candidate.label,
      value: typeof row[candidate.key] === 'number' ? (row[candidate.key] as number) : null,
    }));
  }, [activeSeries, hoverState, rowByDate]);

  const tooltipPosition = useMemo(() => {
    if (!hoverState) return null;
    const width = containerRef.current?.clientWidth || 640;
    const boxHeight = containerRef.current?.clientHeight || resolvedHeight;
    return clampTooltipPosition(hoverState.x, hoverState.y, width, boxHeight, 220, 140);
  }, [hoverState, resolvedHeight]);

  return (
    <figure
      className="min-w-0"
      aria-label={`${periodLabel} NAV chart indexed to 100${summaryLabel ? ` · ${summaryLabel}` : ''}`}
    >
      {hasData ? (
        <div
          data-testid="nav-chart"
          className="relative w-full"
          style={{ height: resolvedHeight }}
          onMouseLeave={() => {
            setHoverState(null);
            syncGroup?.notifyCrosshair('nav', null);
          }}
        >
          <div ref={containerRef} data-testid="nav-chart-canvas" className="h-full w-full" />
          <span
            aria-hidden="true"
            className="pointer-events-none absolute left-1.5 top-1 text-[10px] font-medium text-[hsl(var(--chart-axis))]"
          >
            Indexed to 100
          </span>
          {!canvasSupported && (
            <div className="absolute inset-0 flex items-center justify-center rounded-md border bg-card/90 p-4 text-center text-xs text-muted-foreground">
              Canvas 2D rendering is not available in this environment. Indexed observations remain available in the chart data table below.
            </div>
          )}
          {hoverState && hoverState.primaryY !== null && (
            <div
              aria-hidden="true"
              className="nav-chart-hover-line pointer-events-none absolute inset-x-0 z-10 border-t border-dashed"
              style={{
                top: `${Math.max(0, Math.min(resolvedHeight - 1, hoverState.primaryY))}px`,
                borderColor: 'hsl(var(--chart-axis) / 0.75)',
              }}
            />
          )}
          {hoverState && tooltipPosition && hoverPayload.length > 0 && (
            <div
              className="pointer-events-none absolute z-20"
              style={{ left: tooltipPosition.left, top: tooltipPosition.top }}
            >
              <NavChartTooltip
                active
                payload={hoverPayload}
                label={hoverState.date}
                labels={labels}
                markers={markers}
              />
            </div>
          )}
        </div>
      ) : (
        <div
          data-testid="nav-chart-empty"
          role="status"
          className={cn('ae-empty')}
          style={{ minHeight: resolvedHeight }}
        >
          {emptyReason ?? 'Not enough exact-date observations to plot this comparison.'}
        </div>
      )}

      {seriesLegend && activeSeries.length > 0 && (
        <ul aria-label="Chart series" className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted-foreground">
          {activeSeries.map((candidate, index) => (
            <li key={candidate.key} className="inline-flex items-center gap-1.5">
              <span aria-hidden="true" className="inline-block h-2 w-2 rounded-sm" style={{ backgroundColor: domColors[index] }} />
              <span>{candidate.label}</span>
              <span className="text-[10px] uppercase tracking-[0.08em]">
                {seriesRoleLabel(candidate, index, primaryIndex)}
              </span>
            </li>
          ))}
        </ul>
      )}

      <figcaption className="mt-2 space-y-1 text-[11px] leading-4 text-muted-foreground">
        <p data-testid="nav-chart-window">
          {periodLabel}
          {hasData
            ? ` · ${model.startDate} – ${model.endDate} · Indexed to 100 at ${model.startDate}`
            : ' · No aligned observations'}
        </p>
        {hasData && (
          <p>
            Exact-date observations only, rebased to the first common date. Compare within one market;
            baselines are not cross-market substitutes.
          </p>
        )}
        {hasData && markerScope && (
          <p data-testid="nav-chart-marker-scope">
            Activity markers show the {markerScope} only.
          </p>
        )}
        {coverage && coverage.state !== 'full' && (
          <p
            role="note"
            data-testid="nav-chart-coverage"
            data-coverage-state={coverage.state}
            className="font-medium text-warning"
          >
            {coverageDisclosure(coverage)}
          </p>
        )}
        {hiddenMarkerCount > 0 && (
          <p role="note" data-testid="nav-chart-hidden-markers">{hiddenMarkerText}</p>
        )}
      </figcaption>

      {visibleMarkers.length > 0 && (
        <MarkerLegend showSides sideAriaLabel="Activity marker key" className="mt-1" />
      )}

      {visibleMarkers.length > 0 && (
        <div className="mt-2 rounded-lg border bg-card/60">
          <p className="border-b px-3 py-1.5 text-[10px] font-semibold uppercase tracking-[0.12em] text-muted-foreground">
            Activity markers in this window
          </p>
          <ul aria-label="Activity marker details" className="flex max-h-48 flex-wrap gap-1.5 overflow-y-auto p-2">
            {visibleMarkers.map(marker => {
              const selected = selectedMarkerDate === marker.date;
              return (
                <li key={`marker-detail-${marker.date}`}>
                  {onMarkerSelect ? (
                    <button
                      type="button"
                      data-testid="nav-marker-button"
                      aria-pressed={selected}
                      onClick={() => onMarkerSelect(marker)}
                      className={cn(
                        'research-touch min-h-8 rounded border px-2 py-1 text-left text-[11px] tabular-nums transition-colors',
                        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1',
                        selected
                          ? 'border-primary bg-primary/10 text-foreground'
                          : 'bg-card text-muted-foreground hover:text-foreground',
                      )}
                    >{markerSummary(marker)}</button>
                  ) : (
                    <span className="text-[11px] text-muted-foreground">{markerSummary(marker)}</span>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {hasData && (
        <details data-testid="nav-chart-data" className="mt-2 rounded-lg border bg-card/60">
          <summary className="research-touch min-h-8 cursor-pointer px-3 py-2 text-[11px] font-medium text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1">
            View chart data table
          </summary>
          <div className="max-h-72 overflow-auto border-t">
            <table className="w-full border-collapse text-[11px]">
              <caption className="sr-only">
                {periodLabel} plot data indexed to 100 at {model.startDate}; exact observed dates only.
              </caption>
              <thead className="sticky top-0 bg-card">
                <tr className="border-b">
                  <th scope="col" className="px-2 py-1 text-left font-semibold text-muted-foreground">Date</th>
                  {activeSeries.map(candidate => (
                    <th key={candidate.key} scope="col" className="px-2 py-1 text-right font-semibold text-muted-foreground">
                      {candidate.label}
                    </th>
                  ))}
                  <th scope="col" className="px-2 py-1 text-left font-semibold text-muted-foreground">Marker</th>
                </tr>
              </thead>
              <tbody>
                {model.rows.map(row => {
                  const marker = markerByDate.get(row.date);
                  return (
                    <tr key={`chart-row-${row.date}`} className="border-b last:border-b-0">
                      <th scope="row" className="px-2 py-1 text-left font-normal tabular-nums">{row.date}</th>
                      {activeSeries.map(candidate => (
                        <td key={candidate.key} className="px-2 py-1 text-right font-mono tabular-nums">
                          {INDEX_FORMAT.format(Number(row[candidate.key]))}
                        </td>
                      ))}
                      <td className="px-2 py-1 text-left">
                        {marker ? `${markerSideLabel(marker.side)} · ${marker.count}` : '—'}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </details>
      )}
    </figure>
  );
}
