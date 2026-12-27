import { isPerformanceDate } from './performancePeriods';
import { alignNavSeries, type NavPoint } from './nav-series';

export function excessPath(nav: NavPoint[], baseline: NavPoint[], periods: number): number[] | null {
  if (!Number.isInteger(periods) || periods < 1 || nav.length <= periods) return null;
  const window = nav.slice(-periods - 1);
  const pair = alignNavSeries(window, baseline);
  if (pair.length !== window.length || pair.some((p, i) => p.date !== window[i].date)) return null;
  const start = pair[0];
  return pair.map(p => 100 * (p.primary / start.primary - p.baseline / start.baseline));
}

export interface MonthComparison {
  month: string;
  start: string;
  end: string;
  strategy: number;
  benchmark: number;
  difference: number;
}

export function closedMonths(asOf: string): string[] {
  if (!isPerformanceDate(asOf)) return [];
  const d = new Date(asOf);
  return Array.from({ length: 12 }, (_, i) =>
    new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() - 12 + i, 1)).toISOString().slice(0, 7));
}

/** Compare two consecutive retained month ends. A later month must already be observed.
 * Never step back to an earlier mark to work around a missing benchmark or a provisional value.
 */
export function monthComparisons(
  months: string[], nav: NavPoint[], baseline: NavPoint[], provisional: string[] = [],
): (MonthComparison | null)[] {
  const close = new Map<string, number>();
  nav.forEach(({ date }, i) => close.set(date.slice(0, 7), i));
  const paired = new Map(alignNavSeries(nav, baseline).map(p => [p.date, p]));
  function nearEnd(date: string) {
    const day = new Date(date);
    const next = Date.UTC(day.getUTCFullYear(), day.getUTCMonth() + 1, 1);
    return (next - day.getTime()) <= 7 * 86400000;
  }
  return months.map(month => {
    const start = new Date(month + '-01');
    start.setUTCMonth(start.getUTCMonth() - 1);
    const i = close.get(start.toISOString().slice(0, 7));
    const j = close.get(month);
    if (i === undefined || j === undefined || i >= j || j >= nav.length - 1) return null;
    const a = paired.get(nav[i].date);
    const b = paired.get(nav[j].date);
    if (!a || !b || !nearEnd(a.date) || !nearEnd(b.date)) return null;
    if (nav.slice(i, j + 1).some(p => !paired.has(p.date) || provisional.includes(p.date))) return null;
    const strategy = 100 * (b.primary / a.primary - 1);
    const benchmark = 100 * (b.baseline / a.baseline - 1);
    const difference = strategy - benchmark;
    if (![strategy, benchmark, difference].every(Number.isFinite)) return null;
    return { month, start: a.date, end: b.date, strategy, benchmark, difference };
  });
}
