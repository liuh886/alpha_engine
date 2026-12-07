import {
  ColorType,
  CrosshairMode,
  LineStyle,
  type ChartOptions,
  type DeepPartial,
  type IChartApi,
  type IRange,
  type ISeriesApi,
  type LogicalRange,
  type SeriesType,
  type Time,
} from 'lightweight-charts';
import { chartTheme, isDarkTheme, type ChartTheme } from './chart-theme';

/**
 * Convert a TradingView Lightweight Charts `Time` value into a `YYYY-MM-DD`
 * date key, or `null` when unavailable.
 */
export function lightweightTimeToDate(time: Time | undefined): string | null {
  if (typeof time === 'string') return time;
  if (typeof time === 'number' && Number.isFinite(time)) {
    return new Date(time * 1000).toISOString().slice(0, 10);
  }
  if (time && typeof time === 'object' && 'year' in time) {
    const day = time as { year: number; month: number; day: number };
    return `${day.year}-${String(day.month).padStart(2, '0')}-${String(day.day).padStart(2, '0')}`;
  }
  return null;
}

/**
 * Shared base Lightweight Charts v5 options: transparent canvas, themed text,
 * grid, border and crosshair, smooth pan/zoom, and ResizeObserver `autoSize`.
 */
export function createBaseChartOptions(
  theme: ChartTheme,
  overrides?: DeepPartial<ChartOptions>,
): DeepPartial<ChartOptions> {
  return {
    autoSize: true,
    layout: {
      background: { type: ColorType.Solid, color: 'transparent' },
      textColor: theme.text,
      fontSize: 10,
      attributionLogo: false,
      ...overrides?.layout,
    },
    grid: {
      vertLines: { visible: false, color: theme.grid },
      horzLines: { visible: true, color: theme.grid, style: LineStyle.Dashed },
      ...overrides?.grid,
    },
    crosshair: {
      mode: CrosshairMode.Normal,
      vertLine: { color: theme.crosshair, style: LineStyle.Dashed, width: 1, labelBackgroundColor: theme.crosshair },
      horzLine: { color: theme.crosshair, style: LineStyle.Dashed, width: 1, labelBackgroundColor: theme.crosshair },
      ...overrides?.crosshair,
    },
    rightPriceScale: {
      borderVisible: false,
      borderColor: theme.border,
      scaleMargins: { top: 0.1, bottom: 0.1 },
      ...overrides?.rightPriceScale,
    },
    leftPriceScale: {
      visible: false,
      borderVisible: false,
      borderColor: theme.border,
      ...overrides?.leftPriceScale,
    },
    timeScale: {
      borderVisible: false,
      borderColor: theme.border,
      timeVisible: false,
      secondsVisible: false,
      rightOffset: 2,
      fixLeftEdge: true,
      fixRightEdge: true,
      ...overrides?.timeScale,
    },
    handleScroll: {
      mouseWheel: true,
      pressedMouseMove: true,
      horzTouchDrag: true,
      vertTouchDrag: false,
    },
    handleScale: {
      axisPressedMouseMove: true,
      mouseWheel: true,
      pinch: true,
    },
    ...(overrides?.localization ? { localization: overrides.localization } : {}),
  };
}

/**
 * Apply dark/light theme colors to an existing Lightweight Charts instance.
 */
export function applyBaseChartTheme(chart: IChartApi, theme: ChartTheme): void {
  chart.applyOptions({
    layout: { textColor: theme.text },
    grid: { vertLines: { color: theme.grid }, horzLines: { color: theme.grid } },
    crosshair: {
      vertLine: { color: theme.crosshair, labelBackgroundColor: theme.crosshair },
      horzLine: { color: theme.crosshair, labelBackgroundColor: theme.crosshair },
    },
    rightPriceScale: { borderColor: theme.border },
    leftPriceScale: { borderColor: theme.border },
    timeScale: { borderColor: theme.border },
  });
}

/**
 * Watch `document.documentElement.classList` for light/dark theme switches.
 */
export function observeDocumentTheme(callback: (isDark: boolean, theme: ChartTheme) => void): () => void {
  if (typeof MutationObserver === 'undefined' || typeof document === 'undefined') {
    return () => {};
  }
  const observer = new MutationObserver(() => {
    const dark = isDarkTheme();
    callback(dark, chartTheme(dark));
  });
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
  return () => observer.disconnect();
}

export interface SyncChartMember {
  chart: IChartApi;
  getPrimarySeries: () => ISeriesApi<SeriesType> | null;
  resolveHoverPoint: (date: string) => { time: string; price: number } | null;
  onSyncHover?: (date: string | null) => void;
}

export interface ChartSyncGroup {
  readonly mode: 'time' | 'logical';
  register: (id: string, member: SyncChartMember) => () => void;
  notifyCrosshair: (sourceId: string, date: string | null) => void;
  notifyTimeRange: (sourceId: string, range: IRange<Time> | null) => void;
  notifyLogicalRange: (sourceId: string, range: LogicalRange | null) => void;
}

/**
 * Re-entrancy-safe multi-chart coordinator for crosshair and visible time/logical
 * range synchronization across companion Lightweight Charts panes.
 */
export function createChartSyncGroup(mode: 'time' | 'logical' = 'time'): ChartSyncGroup {
  const members = new Map<string, SyncChartMember>();
  let syncingRange = false;
  let syncingCrosshair = false;

  return {
    mode,
    register(id: string, member: SyncChartMember) {
      members.set(id, member);
      return () => {
        if (members.get(id) === member) members.delete(id);
      };
    },
    notifyCrosshair(sourceId: string, date: string | null) {
      if (syncingCrosshair) return;
      syncingCrosshair = true;
      try {
        for (const [id, member] of members.entries()) {
          if (id === sourceId) continue;
          if (!date) {
            try {
              member.chart.clearCrosshairPosition();
            } catch {
              // Ignore teardown/empty-series errors.
            }
            member.onSyncHover?.(null);
            continue;
          }
          const series = member.getPrimarySeries();
          const point = series ? member.resolveHoverPoint(date) : null;
          if (series && point && Number.isFinite(point.price)) {
            try {
              member.chart.setCrosshairPosition(point.price, point.time as Time, series);
            } catch {
              // Target chart may not include this date in its current series.
            }
            member.onSyncHover?.(point.time);
          } else {
            try {
              member.chart.clearCrosshairPosition();
            } catch {
              // Ignore teardown/empty-series errors.
            }
            member.onSyncHover?.(null);
          }
        }
      } finally {
        syncingCrosshair = false;
      }
    },
    notifyTimeRange(sourceId: string, range: IRange<Time> | null) {
      if (mode !== 'time' || syncingRange || !range) return;
      syncingRange = true;
      try {
        for (const [id, member] of members.entries()) {
          if (id === sourceId) continue;
          try {
            member.chart.timeScale().setVisibleRange(range);
          } catch {
            // Target chart may have fewer than 2 points or non-overlapping bounds.
          }
        }
      } finally {
        syncingRange = false;
      }
    },
    notifyLogicalRange(sourceId: string, range: LogicalRange | null) {
      if (mode !== 'logical' || syncingRange || !range) return;
      syncingRange = true;
      try {
        for (const [id, member] of members.entries()) {
          if (id === sourceId) continue;
          try {
            member.chart.timeScale().setVisibleLogicalRange(range);
          } catch {
            // Target chart may not be ready yet.
          }
        }
      } finally {
        syncingRange = false;
      }
    },
  };
}

/**
 * Find the exact date in sorted `dates` or the closest preceding date (`<= target`),
 * useful when syncing crosshairs across charts with different observation cadences
 * (e.g. 10-session strategy NAV vs daily/weekly VIX).
 */
export function findLatestDateAtOrBefore(sortedDates: readonly string[], targetDate: string): string | null {
  if (sortedDates.length === 0) return null;
  let low = 0;
  let high = sortedDates.length - 1;
  let match: string | null = null;
  while (low <= high) {
    const mid = (low + high) >> 1;
    const candidate = sortedDates[mid];
    if (candidate === targetDate) return candidate;
    if (candidate < targetDate) {
      match = candidate;
      low = mid + 1;
    } else {
      high = mid - 1;
    }
  }
  return match;
}

/**
 * Clamp floating tooltip coordinates inside a chart host box so the tooltip
 * never clips off the right or bottom edge.
 */
export function clampTooltipPosition(
  x: number,
  y: number,
  containerWidth: number,
  containerHeight: number,
  tooltipWidth = 210,
  tooltipHeight = 130,
): { left: number; top: number } {
  const offset = 12;
  const maxLeft = Math.max(8, containerWidth - tooltipWidth - 8);
  const preferRight = x + offset + tooltipWidth <= containerWidth - 8;
  const rawLeft = preferRight ? x + offset : x - tooltipWidth - offset;
  const left = Math.max(8, Math.min(maxLeft, rawLeft));
  const maxTop = Math.max(8, containerHeight - tooltipHeight - 8);
  const top = Math.max(8, Math.min(maxTop, y - 16));
  return { left, top };
}
