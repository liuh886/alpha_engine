import { useEffect, useMemo, useRef, useState } from 'react';
import {
  HistogramSeries,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type MouseEventParams,
  type Time,
} from 'lightweight-charts';
import { useVirtualizer } from '@tanstack/react-virtual';
import { Badge } from '@/components/ui/badge';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { chartTheme, isDarkTheme, resolveCssTokenColor } from '@/lib/chart-theme';
import {
  applyBaseChartTheme,
  clampTooltipPosition,
  createBaseChartOptions,
  lightweightTimeToDate,
  observeDocumentTheme,
} from '@/lib/lightweight-chart-sync';
import { isPerformanceDate } from '@/lib/performancePeriods';
import { cn } from '@/lib/utils';
import type { Position, ReportRow } from '@/lib/types';
import { SecurityLink } from '@/components/SecurityLink';

const EPSILON = 0.0005;

type PositionWithChange = Position & {
  previousWeight: number | null;
  deltaWeight: number | null;
  changeKind: 'new' | 'increased' | 'reduced' | 'unchanged';
  transactionCost: number | null;
  tradeStatus: 'trade' | 'no_trade' | 'unavailable';
  tradeAction: string;
};

export type TurnoverEvent = {
  date: string;
  turnover: number;
  holding_end_date?: string;
};

function formatPercent(value: number | null, digits = 1) {
  return value === null ? '—' : `${(value * 100).toFixed(digits)}%`;
}

function isProvisionalMtm(row: ReportRow) {
  return row.provisional_mtm === true || row.settlement_status === 'provisional_mtm';
}

function deriveTurnover(previous: Position[], current: Position[]) {
  const previousByInstrument = new Map(previous.map((position) => [position.instrument, Number(position.weight) || 0]));
  const currentByInstrument = new Map(current.map((position) => [position.instrument, Number(position.weight) || 0]));
  const instruments = new Set([...previousByInstrument.keys(), ...currentByInstrument.keys()]);
  return 0.5 * Array.from(instruments).reduce(
    (sum, instrument) => sum + Math.abs((currentByInstrument.get(instrument) ?? 0) - (previousByInstrument.get(instrument) ?? 0)),
    0,
  );
}

function finiteNumber(value: unknown): number | null {
  if (value === null || value === undefined || value === '') return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function TurnoverTimelineChart({
  events,
  currentDate,
  onSelectDate,
}: {
  events: TurnoverEvent[];
  currentDate: string | undefined;
  onSelectDate: (event: TurnoverEvent) => void;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<'Histogram'> | null>(null);
  const [canvasSupported, setCanvasSupported] = useState(true);
  const [themeTick, setThemeTick] = useState(0);
  const [hoverState, setHoverState] = useState<{ event: TurnoverEvent; x: number; y: number } | null>(null);

  const validEvents = useMemo(
    () => events.filter(entry => isPerformanceDate(entry.date) && Number.isFinite(entry.turnover)),
    [events],
  );
  const eventByDate = useMemo(() => new Map(validEvents.map(entry => [entry.date, entry])), [validEvents]);
  const eventByDateRef = useRef(eventByDate);
  eventByDateRef.current = eventByDate;
  const onSelectDateRef = useRef(onSelectDate);
  onSelectDateRef.current = onSelectDate;

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const dark = isDarkTheme();
    const theme = chartTheme(dark);

    let chart: IChartApi;
    try {
      chart = createChart(container, createBaseChartOptions(theme, {
        rightPriceScale: {
          borderVisible: false,
          scaleMargins: { top: 0.12, bottom: 0 },
        },
        localization: {
          priceFormatter: (value: number) => `${(value * 100).toFixed(0)}%`,
        },
      }));
    } catch {
      setCanvasSupported(false);
      return;
    }

    setCanvasSupported(true);
    chartRef.current = chart;

    const histogram = chart.addSeries(HistogramSeries, {
      color: resolveCssTokenColor('primary', dark, 0.35),
      priceLineVisible: false,
      lastValueVisible: false,
      priceFormat: {
        type: 'custom',
        formatter: (value: number) => `${(value * 100).toFixed(0)}%`,
        minMove: 0.001,
      },
    });
    seriesRef.current = histogram;

    const handleCrosshair = (param: MouseEventParams) => {
      if (!param.point) {
        setHoverState(null);
        return;
      }
      const date = lightweightTimeToDate(param.time);
      const entry = date ? eventByDateRef.current.get(date) : undefined;
      if (!entry) {
        setHoverState(null);
        return;
      }
      setHoverState({ event: entry, x: param.point.x, y: param.point.y });
    };

    const handleClick = (param: MouseEventParams) => {
      const date = lightweightTimeToDate(param.time);
      const entry = date ? eventByDateRef.current.get(date) : undefined;
      if (entry) onSelectDateRef.current(entry);
    };

    chart.subscribeCrosshairMove(handleCrosshair);
    chart.subscribeClick(handleClick);

    const stopTheme = observeDocumentTheme((_nextDark, nextTheme) => {
      applyBaseChartTheme(chart, nextTheme);
      setThemeTick(tick => tick + 1);
    });

    return () => {
      stopTheme();
      chart.unsubscribeCrosshairMove(handleCrosshair);
      chart.unsubscribeClick(handleClick);
      chart.remove();
      chartRef.current = null;
      seriesRef.current = null;
      setHoverState(null);
    };
  }, []);

  useEffect(() => {
    const histogram = seriesRef.current;
    const chart = chartRef.current;
    if (!histogram || !chart) return;

    const dark = isDarkTheme();
    const activeColor = resolveCssTokenColor('primary', dark, 0.9);
    const mutedColor = resolveCssTokenColor('primary', dark, 0.3);

    histogram.setData(validEvents.map(entry => ({
      time: entry.date as Time,
      value: entry.turnover,
      color: entry.date === currentDate || entry.holding_end_date === currentDate ? activeColor : mutedColor,
    })));
  }, [currentDate, themeTick, validEvents]);

  useEffect(() => {
    if (validEvents.length < 2) return;
    try {
      chartRef.current?.timeScale().fitContent();
    } catch {
      // Ignore fitContent on degenerate ranges.
    }
  }, [validEvents.length, validEvents[0]?.date, validEvents[validEvents.length - 1]?.date]);

  const tooltipPos = useMemo(() => {
    if (!hoverState) return null;
    const width = containerRef.current?.clientWidth || 640;
    const height = containerRef.current?.clientHeight || 200;
    return clampTooltipPosition(hoverState.x, hoverState.y, width, height, 170, 68);
  }, [hoverState]);

  return (
    <div
      data-testid="turnover-chart"
      data-event-count={String(validEvents.length)}
      data-selected-date={currentDate ?? ''}
      className="relative h-[190px] w-full sm:h-[220px]"
      onMouseLeave={() => setHoverState(null)}
    >
      <div ref={containerRef} className="h-full w-full cursor-pointer" />
      {!canvasSupported && (
        <div className="absolute inset-0 flex items-center justify-center rounded-md border bg-card/90 p-4 text-center text-xs text-muted-foreground">
          Canvas 2D rendering is not available. Use the snapshot date slider below to inspect every rebalance date.
        </div>
      )}
      {hoverState && tooltipPos && (
        <div
          className="pointer-events-none absolute z-20 min-w-[140px] rounded-md border bg-popover/95 p-2 text-[10px] text-popover-foreground shadow-card"
          style={{ left: tooltipPos.left, top: tooltipPos.top }}
        >
          <p className="mb-1 border-b pb-0.5 font-semibold tabular-nums">{hoverState.event.date}</p>
          <div className="flex items-center justify-between gap-3">
            <span className="text-muted-foreground">Turnover</span>
            <span className="font-mono tabular-nums">{`${(hoverState.event.turnover * 100).toFixed(2)}%`}</span>
          </div>
          {(hoverState.event.date === currentDate || hoverState.event.holding_end_date === currentDate) && (
            <p className="mt-1 text-[9px] font-medium text-primary">Active holdings snapshot</p>
          )}
        </div>
      )}
    </div>
  );
}

export function PositionsTable({ positions, report, market, model }: { positions: Position[]; report?: ReportRow[]; market?: string; model?: string }) {
  const dates = useMemo(() => Array.from(new Set(positions.map((position) => position.date))).sort(), [positions]);
  const [selectedDateIdx, setSelectedDateIdx] = useState(dates.length - 1);

  useEffect(() => {
    if (!dates.length) return;
    const nextIdx = Math.max(0, dates.length - 1);
    if (selectedDateIdx < 0 || selectedDateIdx >= dates.length) setSelectedDateIdx(nextIdx);
  }, [dates, selectedDateIdx]);

  const currentDate = dates[selectedDateIdx];
  const previousDate = selectedDateIdx > 0 ? dates[selectedDateIdx - 1] : null;

  const previousPositions = useMemo(
    () => previousDate ? positions.filter((position) => position.date === previousDate) : [],
    [positions, previousDate],
  );

  const currentPositions = useMemo<PositionWithChange[]>(() => {
    if (!currentDate) return [];
    const previousByInstrument = new Map(previousPositions.map((position) => [position.instrument, position]));
    return positions
      .filter((position) => position.date === currentDate)
      .map((position) => {
        const previous = previousByInstrument.get(position.instrument);
        const previousWeight = previous ? Number(previous.weight) : null;
        const deltaWeight = previousWeight === null ? Number(position.weight) : Number(position.weight) - previousWeight;
        let changeKind: PositionWithChange['changeKind'] = 'unchanged';
        if (!previous) changeKind = 'new';
        else if (deltaWeight > EPSILON) changeKind = 'increased';
        else if (deltaWeight < -EPSILON) changeKind = 'reduced';
        const tradeStatus: PositionWithChange['tradeStatus'] = position.trade_status === 'trade'
          ? 'trade'
          : position.trade_status === 'no_trade' ? 'no_trade' : 'unavailable';
        return {
          ...position,
          previousWeight,
          deltaWeight,
          changeKind,
          transactionCost: finiteNumber(position.transaction_cost),
          tradeStatus,
          tradeAction: typeof position.trade_action === 'string' ? position.trade_action : '',
        };
      })
      .sort((left, right) => Math.abs(Number(right.weight) || 0) - Math.abs(Number(left.weight) || 0));
  }, [currentDate, positions, previousPositions]);

  const turnoverEvents = useMemo<TurnoverEvent[]>(() => {
    const events = new Map<string, TurnoverEvent>();
    for (const row of report || []) {
      if (isProvisionalMtm(row) || !Number.isFinite(Number(row.turnover))) continue;
      events.set(row.date, {
        date: row.date,
        turnover: Number(row.turnover),
        holding_end_date: row.holding_end_date,
      });
    }
    dates.forEach((date, index) => {
      if (events.has(date) || index === 0) return;
      const previous = positions.filter((position) => position.date === dates[index - 1]);
      const current = positions.filter((position) => position.date === date);
      events.set(date, { date, turnover: deriveTurnover(previous, current) });
    });
    return Array.from(events.values()).sort((left, right) => left.date.localeCompare(right.date));
  }, [dates, positions, report]);

  const latestMtmObservation = useMemo(() => {
    const rows = (report || []).filter(isProvisionalMtm);
    rows.sort((left, right) => left.date.localeCompare(right.date));
    return rows.length ? rows[rows.length - 1] : undefined;
  }, [report]);

  const snapshotStats = useMemo(() => {
    const grossExposure = currentPositions.reduce((sum, position) => sum + Math.abs(Number(position.weight) || 0), 0);
    const netExposure = currentPositions.reduce((sum, position) => sum + (Number(position.weight) || 0), 0);
    const topFiveExposure = currentPositions.slice(0, 5).reduce((sum, position) => sum + Math.abs(Number(position.weight) || 0), 0);
    const topFiveConcentration = grossExposure > 0 ? topFiveExposure / grossExposure : null;
    const currentInstruments = new Set(currentPositions.map((position) => position.instrument));
    const exited = previousPositions.filter((position) => !currentInstruments.has(position.instrument)).length;
    const added = currentPositions.filter((position) => position.changeKind === 'new').length;
    const adjusted = currentPositions.filter((position) => position.changeKind === 'increased' || position.changeKind === 'reduced').length;
    const turnoverRow = turnoverEvents.find((row) => row.date === currentDate);
    const derivedTurnover = previousDate ? deriveTurnover(previousPositions, currentPositions) : null;
    const turnover = turnoverRow ? turnoverRow.turnover : derivedTurnover;
    const reportRow = report?.find((row) => row.date === currentDate && !isProvisionalMtm(row));
    const transactionCost = finiteNumber(reportRow?.transaction_cost);
    return { grossExposure, netExposure, topFiveConcentration, exited, added, adjusted, turnover, transactionCost };
  }, [currentDate, currentPositions, previousDate, previousPositions, report, turnoverEvents]);

  const parentRef = useRef<HTMLDivElement>(null);
  const rowVirtualizer = useVirtualizer({
    count: currentPositions.length,
    getScrollElement: () => parentRef.current,
    estimateSize: () => 52,
    overscan: 5,
  });

  const handleBarSelect = (event: TurnoverEvent) => {
    const directIdx = dates.indexOf(event.date);
    if (directIdx !== -1) {
      setSelectedDateIdx(directIdx);
      return;
    }
    if (event.holding_end_date) {
      const endIdx = dates.indexOf(event.holding_end_date);
      if (endIdx !== -1) setSelectedDateIdx(endIdx);
    }
  };

  if (!positions.length) return <div className="p-4 text-center text-sm text-muted-foreground">No position data available.</div>;

  const mtmAsOf = latestMtmObservation
    ? typeof latestMtmObservation.mtm_as_of === 'string' ? latestMtmObservation.mtm_as_of : latestMtmObservation.date
    : null;
  const mtmSignalDate = latestMtmObservation && typeof latestMtmObservation.signal_date === 'string'
    ? latestMtmObservation.signal_date
    : null;
  const mtmRebalanceTurnover = latestMtmObservation && Number.isFinite(Number(latestMtmObservation.rebalance_turnover))
    ? Number(latestMtmObservation.rebalance_turnover)
    : null;

  return (
    <div className="space-y-5">
      <Card>
        <CardHeader className="border-b pb-3">
          <CardTitle className="text-sm font-semibold">Rebalance turnover & holdings timeline</CardTitle>
          <CardDescription className="text-xs">Bars are rebalance events only. MTM valuation updates are shown separately and never create a holdings snapshot.</CardDescription>
        </CardHeader>
        <CardContent className="pt-4">
          <TurnoverTimelineChart
            events={turnoverEvents}
            currentDate={currentDate}
            onSelectDate={handleBarSelect}
          />
          {latestMtmObservation && mtmAsOf && (
            <div data-testid="mtm-observation" className="mt-3 flex flex-wrap items-center gap-2 border-t pt-3 text-[10px] text-muted-foreground">
              <Badge variant="outline" className="font-mono text-[9px]">MTM {mtmAsOf}</Badge>
              <span>No rebalance.</span>
              {mtmSignalDate && <span>Source signal: <span className="font-mono">{mtmSignalDate}</span>.</span>}
              {mtmRebalanceTurnover !== null && <span>Source rebalance turnover: <span className="font-mono">{formatPercent(mtmRebalanceTurnover)}</span>.</span>}
            </div>
          )}
        </CardContent>
      </Card>

      <Card data-testid="holdings-snapshot">
        <CardHeader className="border-b pb-3">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <CardTitle className="text-sm font-semibold">Holdings snapshot</CardTitle>
              <p className="mt-1 font-mono text-[11px] text-muted-foreground">{currentDate}{previousDate ? ` · vs ${previousDate}` : ' · first retained snapshot'}</p>
            </div>
            <Badge variant="secondary" className="font-mono text-[10px]">{currentPositions.length} assets</Badge>
          </div>
          <div className="mt-3 grid grid-cols-2 gap-x-6 gap-y-3 border-t pt-3 sm:grid-cols-3 lg:grid-cols-5">
            <div>
              <p className="text-[10px] uppercase tracking-wide text-muted-foreground">Net exposure</p>
              <p className="mt-1 font-mono text-sm font-semibold tabular-nums">{formatPercent(snapshotStats.netExposure)}</p>
            </div>
            <div>
              <p className="text-[10px] uppercase tracking-wide text-muted-foreground">Gross exposure</p>
              <p className="mt-1 font-mono text-sm font-semibold tabular-nums">{formatPercent(snapshotStats.grossExposure)}</p>
            </div>
            <div>
              <p className="text-[10px] uppercase tracking-wide text-muted-foreground">Top 5 concentration</p>
              <p className="mt-1 font-mono text-sm font-semibold tabular-nums">{formatPercent(snapshotStats.topFiveConcentration)}</p>
            </div>
            <div>
              <p className="text-[10px] uppercase tracking-wide text-muted-foreground">Turnover</p>
              <p className="mt-1 font-mono text-sm font-semibold tabular-nums">{formatPercent(snapshotStats.turnover)}</p>
            </div>
            <div>
              <p className="text-[10px] uppercase tracking-wide text-muted-foreground">Transaction cost</p>
              <p className="mt-1 font-mono text-sm font-semibold tabular-nums">{formatPercent(snapshotStats.transactionCost, 3)}</p>
            </div>
          </div>
          {previousDate && (
            <p className="mt-3 text-[10px] text-muted-foreground">
              Since previous snapshot: {snapshotStats.added} added · {snapshotStats.adjusted} resized · {snapshotStats.exited} exited. Transaction costs are retained source values; the browser does not reconstruct them.
            </p>
          )}
        </CardHeader>
        <CardContent className="pt-4">
          <div className="mb-5 space-y-2">
            <div className="flex justify-between text-[10px] text-muted-foreground">
              <span>{dates[0]}</span>
              <span>{dates[dates.length - 1]}</span>
            </div>
            <input
              aria-label="Holdings snapshot date"
              type="range"
              min="0"
              max={Math.max(0, dates.length - 1)}
              value={selectedDateIdx}
              onChange={(event) => setSelectedDateIdx(Number(event.target.value))}
              className="h-1.5 w-full cursor-pointer appearance-none rounded-full bg-muted accent-primary"
            />
          </div>

          <div ref={parentRef} className="h-[410px] overflow-auto rounded-lg border">
            <table className="relative min-w-[780px] w-full text-left text-sm">
              <thead className="sticky top-0 z-10 block border-b bg-background/95 text-[10px] text-muted-foreground backdrop-blur">
                <tr className="flex w-full">
                  <th className="flex-[1.5] px-4 py-2.5 font-medium">Instrument</th>
                  <th className="flex-1 px-4 py-2.5 text-right font-medium">Weight</th>
                  <th className="flex-1 px-4 py-2.5 text-right font-medium">Δ weight</th>
                  <th className="flex-1 px-4 py-2.5 text-right font-medium">Price</th>
                  <th className="flex-1 px-4 py-2.5 text-right font-medium">Trade cost</th>
                </tr>
              </thead>
              <tbody className="relative block" style={{ height: `${rowVirtualizer.getTotalSize()}px` }}>
                {rowVirtualizer.getVirtualItems().map((virtualRow) => {
                  const position = currentPositions[virtualRow.index];
                  const delta = position.deltaWeight;
                  return (
                    <tr
                      key={position.instrument}
                      data-testid="positions-table-row"
                      className="absolute left-0 top-0 flex w-full border-b transition-colors hover:bg-muted/20"
                      style={{ height: `${virtualRow.size}px`, transform: `translateY(${virtualRow.start}px)` }}
                    >
                      <td className="flex flex-[1.5] items-center px-4 py-2">
                        <div className="min-w-0">
                          <div className="flex items-center gap-2">
                            <SecurityLink market={market} model={model} instrument={position.instrument}>{position.instrument_label || position.name || position.instrument}</SecurityLink>
                            {position.changeKind === 'new' && <Badge variant="outline" className="h-4 px-1 text-[8px] text-info">New</Badge>}
                          </div>
                          <span className="block truncate font-mono text-[9px] text-muted-foreground">{position.instrument}</span>
                        </div>
                      </td>
                      <td className="flex flex-1 items-center justify-end gap-2 px-4 py-2 text-right">
                        <div className="h-1 w-14 overflow-hidden rounded-full bg-muted">
                          <div className="h-full bg-primary" style={{ width: `${Math.min(Math.abs(position.weight) * 100, 100)}%` }} />
                        </div>
                        <span className="min-w-14 font-mono text-xs font-semibold tabular-nums">{formatPercent(position.weight, 2)}</span>
                      </td>
                      <td className={cn(
                        'flex flex-1 items-center justify-end px-4 py-2 font-mono text-xs tabular-nums',
                        delta !== null && delta > EPSILON && 'text-positive',
                        delta !== null && delta < -EPSILON && 'text-negative',
                        (delta === null || Math.abs(delta) <= EPSILON) && 'text-muted-foreground',
                      )}>
                        {delta === null ? '—' : `${delta > 0 ? '+' : ''}${(delta * 100).toFixed(2)}%`}
                      </td>
                      <td className="flex flex-1 items-center justify-end px-4 py-2 font-mono text-xs tabular-nums text-muted-foreground">{position.price?.toFixed(2) || '—'}</td>
                      <td className="flex flex-1 items-center justify-end px-4 py-2 text-right">
                        {position.tradeStatus === 'trade' ? (
                          <div>
                            <div className="font-mono text-xs font-semibold tabular-nums">{formatPercent(position.transactionCost, 3)}</div>
                            <div className="mt-0.5 text-[9px] uppercase tracking-wide text-muted-foreground">{position.tradeAction || 'Rebalance'}</div>
                          </div>
                        ) : position.tradeStatus === 'no_trade' ? (
                          <span className="text-[10px] text-muted-foreground">No trade</span>
                        ) : (
                          <span className="text-[10px] text-muted-foreground">—</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
