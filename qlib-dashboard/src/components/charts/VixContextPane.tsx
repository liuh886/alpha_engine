import { useEffect, useMemo, useRef, useState } from 'react';
import {
  LineSeries,
  LineStyle,
  createChart,
  type IChartApi,
  type IRange,
  type ISeriesApi,
  type MouseEventParams,
  type Time,
} from 'lightweight-charts';
import type { SecurityBar } from '@/lib/security-evidence';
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
import {
  VIX_DISCLOSURE,
  VIX_PANE_LABEL,
  VIX_SMA_LABEL,
  vixPoints,
  vixSmaPoints,
} from '@/lib/vix-context';
import { cn } from '@/lib/utils';

export type VixPaneState =
  | { status: 'loading' }
  | { status: 'unavailable'; reason: string }
  | { status: 'ready'; bars: readonly SecurityBar[] };

const RAW_COLOR = 'hsl(var(--indicator-3))';
const SMA_COLOR = 'hsl(var(--indicator-2))';
const TABLE_ROWS = 120;
const VIX_FORMAT = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const READABLE_DATE_FORMAT = new Intl.DateTimeFormat('en-US', {
  year: 'numeric',
  month: 'short',
  day: 'numeric',
  timeZone: 'UTC',
});

interface VixRow {
  date: string;
  vix: number;
  sma?: number;
}

interface VixTooltipPayload {
  dataKey?: string | number;
  value?: number | string | null;
}

function formatReadableDate(date: string): string {
  const parsed = new Date(`${date}T00:00:00Z`);
  return Number.isFinite(parsed.getTime()) ? READABLE_DATE_FORMAT.format(parsed) : date;
}

/** Compact tooltip for the separate VIX pane; text stays in ink tokens. */
export function VixContextTooltip({
  active,
  payload,
  label,
}: {
  active?: boolean;
  payload?: VixTooltipPayload[];
  label?: string | number;
}) {
  if (!active || !payload || payload.length === 0 || label === undefined || label === null) return null;
  return (
    <div
      data-testid="vix-context-tooltip"
      className="min-w-[150px] rounded-md border bg-popover p-2 text-[11px] text-popover-foreground shadow-card"
    >
      <p className="mb-1 border-b pb-1 font-semibold tabular-nums text-foreground">
        {formatReadableDate(String(label))}
      </p>
      <ul className="space-y-0.5">
        {payload.map(item => {
          const key = String(item.dataKey ?? '');
          const value = typeof item.value === 'number' ? item.value : Number(item.value);
          const name = key === 'sma' ? VIX_SMA_LABEL : 'VIX';
          return (
            <li key={key} className="flex items-baseline justify-between gap-3">
              <span className="text-muted-foreground">{name}</span>
              <span className="font-mono tabular-nums">
                {Number.isFinite(value) ? VIX_FORMAT.format(value) : '—'}
              </span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function VixLegend({ smaVisible }: { smaVisible: boolean }) {
  return (
    <ul aria-label="VIX series" className="mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-muted-foreground">
      <li className="inline-flex items-center gap-1.5">
        <span aria-hidden="true" className="inline-block w-4 border-t-2" style={{ borderColor: RAW_COLOR }} />
        <span>VIX</span>
      </li>
      {smaVisible && (
        <li className="inline-flex items-center gap-1.5">
          <span
            aria-hidden="true"
            className="inline-block w-4 border-t-2 border-dashed"
            style={{ borderColor: SMA_COLOR }}
          />
          <span>{VIX_SMA_LABEL}</span>
        </li>
      )}
    </ul>
  );
}

/**
 * A separate US-only VIX context pane below the NAV chart, powered by
 * TradingView Lightweight Charts v5 with synchronized time-scale and crosshair.
 * It never shares the NAV price axis: this figure owns one VIX axis.
 */
export function VixContextPane({
  state,
  start,
  end,
  syncGroup = null,
}: {
  state: VixPaneState;
  start: string | null;
  end: string | null;
  syncGroup?: ChartSyncGroup | null;
}) {
  const [smaEnabled, setSmaEnabled] = useState(false);

  const raw = useMemo(
    () => (state.status === 'ready' ? vixPoints(state.bars, start, end) : []),
    [end, start, state],
  );
  const sma = useMemo(
    () => (state.status === 'ready' ? vixSmaPoints(state.bars, start, end) : { points: [], available: false }),
    [end, start, state],
  );

  const rows = useMemo<VixRow[]>(() => {
    if (!smaEnabled || !sma.available) return raw.map(point => ({ date: point.time, vix: point.value }));
    const smaByDate = new Map(sma.points.map(point => [point.time, point.value]));
    return raw.map(point => ({
      date: point.time,
      vix: point.value,
      ...(smaByDate.has(point.time) ? { sma: smaByDate.get(point.time) } : {}),
    }));
  }, [raw, sma.available, sma.points, smaEnabled]);

  const rowByDate = useMemo(() => new Map(rows.map(row => [row.date, row])), [rows]);
  const sortedDates = useMemo(() => rows.map(row => row.date), [rows]);

  const smaVisible = smaEnabled && sma.available;
  const hasChart = state.status === 'ready' && raw.length >= 2;
  const first = raw[0]?.time ?? null;
  const last = raw[raw.length - 1]?.time ?? null;
  const shownRows = rows.slice(-TABLE_ROWS);
  const bounded = shownRows.length < rows.length;

  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const vixSeriesRef = useRef<ISeriesApi<'Line'> | null>(null);
  const smaSeriesRef = useRef<ISeriesApi<'Line'> | null>(null);
  const [canvasSupported, setCanvasSupported] = useState(true);
  const [themeTick, setThemeTick] = useState(0);
  const [hoverState, setHoverState] = useState<{ date: string; x: number; y: number } | null>(null);

  const rowByDateRef = useRef(rowByDate);
  rowByDateRef.current = rowByDate;
  const sortedDatesRef = useRef(sortedDates);
  sortedDatesRef.current = sortedDates;
  const syncGroupRef = useRef(syncGroup);
  syncGroupRef.current = syncGroup;

  useEffect(() => {
    if (!hasChart) return;
    const container = containerRef.current;
    if (!container) return;

    const dark = isDarkTheme();
    const theme = chartTheme(dark);
    let chart: IChartApi;
    try {
      chart = createChart(container, createBaseChartOptions(theme, {
        rightPriceScale: {
          borderVisible: false,
          scaleMargins: { top: 0.14, bottom: 0.14 },
        },
        localization: {
          priceFormatter: (value: number) => VIX_FORMAT.format(value),
        },
      }));
    } catch {
      setCanvasSupported(false);
      return;
    }

    setCanvasSupported(true);
    chartRef.current = chart;

    const vixSeries = chart.addSeries(LineSeries, {
      color: resolveCssTokenColor('indicator-3', dark),
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: true,
      priceFormat: { type: 'price', precision: 2, minMove: 0.01 },
    });
    const smaSeries = chart.addSeries(LineSeries, {
      color: resolveCssTokenColor('indicator-2', dark),
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
      visible: false,
      priceFormat: { type: 'price', precision: 2, minMove: 0.01 },
    });
    vixSeriesRef.current = vixSeries;
    smaSeriesRef.current = smaSeries;

    const handleCrosshair = (param: MouseEventParams) => {
      if (!param.point) {
        setHoverState(null);
        syncGroupRef.current?.notifyCrosshair('vix', null);
        return;
      }
      const date = lightweightTimeToDate(param.time);
      if (!date || !rowByDateRef.current.has(date)) {
        setHoverState(null);
        syncGroupRef.current?.notifyCrosshair('vix', null);
        return;
      }
      setHoverState({ date, x: param.point.x, y: param.point.y });
      syncGroupRef.current?.notifyCrosshair('vix', date);
    };

    const handleVisibleRange = (range: IRange<Time> | null) => {
      syncGroupRef.current?.notifyTimeRange('vix', range);
    };

    chart.subscribeCrosshairMove(handleCrosshair);
    chart.timeScale().subscribeVisibleTimeRangeChange(handleVisibleRange);

    const stopThemeObserver = observeDocumentTheme((nextDark, nextTheme) => {
      applyBaseChartTheme(chart, nextTheme);
      vixSeries.applyOptions({ color: resolveCssTokenColor('indicator-3', nextDark) });
      smaSeries.applyOptions({ color: resolveCssTokenColor('indicator-2', nextDark) });
      setThemeTick(tick => tick + 1);
    });

    return () => {
      stopThemeObserver();
      chart.unsubscribeCrosshairMove(handleCrosshair);
      chart.timeScale().unsubscribeVisibleTimeRangeChange(handleVisibleRange);
      chart.remove();
      chartRef.current = null;
      vixSeriesRef.current = null;
      smaSeriesRef.current = null;
      setHoverState(null);
    };
  }, [hasChart]);

  useEffect(() => {
    const chart = chartRef.current;
    if (!hasChart || !chart || !syncGroup) return;
    return syncGroup.register('vix', {
      chart,
      getPrimarySeries: () => vixSeriesRef.current,
      resolveHoverPoint: (date: string) => {
        const matched = rowByDateRef.current.has(date)
          ? date
          : findLatestDateAtOrBefore(sortedDatesRef.current, date);
        if (!matched) return null;
        const row = rowByDateRef.current.get(matched);
        return row && Number.isFinite(row.vix) ? { time: matched, price: row.vix } : null;
      },
      onSyncHover: (date: string | null) => {
        if (!date) {
          setHoverState(null);
          return;
        }
        const row = rowByDateRef.current.get(date);
        if (!row) {
          setHoverState(null);
          return;
        }
        const coordX = chart.timeScale().timeToCoordinate(date as Time);
        const coordY = vixSeriesRef.current?.priceToCoordinate(row.vix) ?? null;
        setHoverState({
          date,
          x: typeof coordX === 'number' && Number.isFinite(coordX) ? coordX : 24,
          y: typeof coordY === 'number' && Number.isFinite(coordY) ? coordY : 24,
        });
      },
    });
  }, [hasChart, syncGroup]);

  useEffect(() => {
    const vixSeries = vixSeriesRef.current;
    const smaSeries = smaSeriesRef.current;
    if (!hasChart || !vixSeries || !smaSeries) return;

    const dark = isDarkTheme();
    vixSeries.applyOptions({ color: resolveCssTokenColor('indicator-3', dark) });
    vixSeries.setData(raw.map(point => ({ time: point.time as Time, value: point.value })));

    smaSeries.applyOptions({
      color: resolveCssTokenColor('indicator-2', dark),
      visible: smaVisible,
    });
    smaSeries.setData(
      smaVisible ? sma.points.map(point => ({ time: point.time as Time, value: point.value })) : [],
    );
  }, [hasChart, raw, sma.points, smaVisible, themeTick]);

  useEffect(() => {
    if (!hasChart) return;
    chartRef.current?.timeScale().fitContent();
  }, [hasChart, first, last, raw.length]);

  const hoverPayload = useMemo<VixTooltipPayload[]>(() => {
    if (!hoverState) return [];
    const row = rowByDate.get(hoverState.date);
    if (!row) return [];
    const items: VixTooltipPayload[] = [{ dataKey: 'vix', value: row.vix }];
    if (smaVisible && row.sma !== undefined) {
      items.push({ dataKey: 'sma', value: row.sma });
    }
    return items;
  }, [hoverState, rowByDate, smaVisible]);

  const tooltipPosition = useMemo(() => {
    if (!hoverState) return null;
    const width = containerRef.current?.clientWidth || 640;
    const height = containerRef.current?.clientHeight || 140;
    return clampTooltipPosition(hoverState.x, hoverState.y, width, height, 175, 84);
  }, [hoverState]);

  return (
    <figure
      data-testid="strategy-vix-pane"
      aria-label={`${VIX_PANE_LABEL} · separate pane, exact observed VIX dates`}
      className="mt-5 min-w-0 border-t pt-3"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="text-xs font-semibold text-foreground">{VIX_PANE_LABEL}</h3>
          <p className="mt-0.5 text-[10px] leading-4 text-muted-foreground">
            Separate pane · one VIX axis · never a dual axis with NAV
          </p>
        </div>
        <button
          type="button"
          data-testid="strategy-vix-sma-toggle"
          aria-pressed={smaVisible}
          disabled={state.status !== 'ready' || !sma.available}
          onClick={() => setSmaEnabled(value => !value)}
          className={cn(
            'research-touch inline-flex min-h-8 items-center rounded border px-2.5 text-[11px] font-medium transition-colors',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1',
            smaVisible
              ? 'border-primary bg-primary/10 text-foreground'
              : 'bg-background text-muted-foreground hover:bg-muted hover:text-foreground',
            (state.status !== 'ready' || !sma.available) && 'cursor-not-allowed opacity-70',
          )}
        >
          {VIX_SMA_LABEL}
        </button>
      </div>

      {state.status === 'loading' && (
        <p role="status" data-testid="strategy-vix-loading" className="mt-2 text-[11px] text-muted-foreground">
          Loading governed US VIX context…
        </p>
      )}

      {state.status === 'unavailable' && (
        <p role="note" data-testid="strategy-vix-unavailable" className="mt-2 text-[11px] leading-4 text-warning">
          {state.reason}
        </p>
      )}

      {state.status === 'ready' && raw.length < 2 && (
        <p role="note" data-testid="strategy-vix-empty" className="mt-2 text-[11px] leading-4 text-muted-foreground">
          No governed VIX observations fall inside this chart window, so no context pane is drawn.
        </p>
      )}

      {state.status === 'ready' && !sma.available && sma.reason && (
        <p data-testid="strategy-vix-sma-unavailable" className="mt-1 text-[10px] leading-4 text-muted-foreground">
          {VIX_SMA_LABEL} unavailable: {sma.reason}
        </p>
      )}

      {hasChart && (
        <>
          <div
            data-testid="strategy-vix-chart"
            className="relative mt-2 h-[132px] w-full sm:h-[148px]"
            onMouseLeave={() => {
              setHoverState(null);
              syncGroup?.notifyCrosshair('vix', null);
            }}
          >
            <div ref={containerRef} className="h-full w-full" />
            <span
              aria-hidden="true"
              className="pointer-events-none absolute left-1.5 top-1 text-[10px] font-medium text-[hsl(var(--chart-axis))]"
            >
              VIX
            </span>
            {!canvasSupported && (
              <div className="absolute inset-0 flex items-center justify-center rounded-md border bg-card/90 p-3 text-center text-[11px] text-muted-foreground">
                Canvas 2D rendering is not available. Exact VIX observations remain readable in the data table below.
              </div>
            )}
            {hoverState && tooltipPosition && hoverPayload.length > 0 && (
              <div
                className="pointer-events-none absolute z-20"
                style={{ left: tooltipPosition.left, top: tooltipPosition.top }}
              >
                <VixContextTooltip active payload={hoverPayload} label={hoverState.date} />
              </div>
            )}
          </div>

          <VixLegend smaVisible={smaVisible} />

          <figcaption className="mt-1 space-y-0.5 text-[10px] leading-4 text-muted-foreground">
            <p data-testid="strategy-vix-window">
              {first} – {last} · {raw.length} exact VIX observation{raw.length === 1 ? '' : 's'} · window{' '}
              {start ?? '—'} – {end ?? '—'}
            </p>
            <p>{VIX_DISCLOSURE}</p>
          </figcaption>

          <details data-testid="strategy-vix-data" className="mt-2 rounded-lg border bg-card/60">
            <summary className="research-touch min-h-8 cursor-pointer px-3 py-2 text-[11px] font-medium text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1">
              View VIX data table
            </summary>
            <div className="max-h-56 overflow-auto border-t">
              <table className="w-full border-collapse text-[11px]">
                <caption className="sr-only">
                  Exact observed VIX closes; {bounded
                    ? `the most recent ${shownRows.length} of ${rows.length} observations are shown.`
                    : `${shownRows.length} observation${shownRows.length === 1 ? '' : 's'} are shown.`}
                </caption>
                <thead className="sticky top-0 bg-card">
                  <tr className="border-b">
                    <th scope="col" className="px-2 py-1 text-left font-semibold text-muted-foreground">Date</th>
                    <th scope="col" className="px-2 py-1 text-right font-semibold text-muted-foreground">VIX</th>
                    {smaVisible && (
                      <th scope="col" className="px-2 py-1 text-right font-semibold text-muted-foreground">
                        {VIX_SMA_LABEL}
                      </th>
                    )}
                  </tr>
                </thead>
                <tbody>
                  {shownRows.map(row => (
                    <tr key={row.date} className="border-b last:border-b-0">
                      <th scope="row" className="px-2 py-1 text-left font-normal tabular-nums">{row.date}</th>
                      <td className="px-2 py-1 text-right font-mono tabular-nums">{VIX_FORMAT.format(row.vix)}</td>
                      {smaVisible && (
                        <td className="px-2 py-1 text-right font-mono tabular-nums">
                          {row.sma === undefined ? '—' : VIX_FORMAT.format(row.sma)}
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="border-t px-3 py-2 text-[10px] leading-4 text-muted-foreground">
              {bounded
                ? `Showing the most recent ${shownRows.length} of ${rows.length} exact observations; older observations remain in the published series.`
                : `Showing all ${shownRows.length} exact observation${shownRows.length === 1 ? '' : 's'}.`}{' '}
              Not a signal or forecast.
            </p>
          </details>
        </>
      )}
    </figure>
  );
}
