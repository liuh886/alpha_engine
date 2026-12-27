import { alignNavSeries, type NavPoint } from './nav-series';

export function excessPath(nav: NavPoint[], baseline: NavPoint[], periods: number): number[] | null {
  if (!Number.isInteger(periods) || periods < 1 || nav.length <= periods) return null;
  const window = nav.slice(-periods - 1);
  const pair = alignNavSeries(window, baseline);
  if (pair.length !== window.length || pair.some((p, i) => p.date !== window[i].date)) return null;
  const start = pair[0];
  return pair.map(p => 100 * (p.primary / start.primary - p.baseline / start.baseline));
}
