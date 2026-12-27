import { useState } from 'react';
import { Link } from 'react-router-dom';
import type { ModelRankingRow } from '@/lib/model-ranking';
import { navSeriesForPeriod } from '@/lib/nav-returns';
import type { HorizonPeriod } from '@/lib/performancePeriods';
import { excessPath } from '@/lib/excess-path';

export function ExcessPanel({ rows, loading }: { rows: ModelRankingRow[]; loading: boolean }) {
  const [period, setPeriod] = useState<HorizonPeriod>('3m');
  const series = rows.filter(row => row.kind === 'strategy' && !row.contractFrozen)
    .map(row => {
      const window = navSeriesForPeriod(row.nav, period);
      const path = row.benchmarkField && row.cells[period].coverage.state === 'full'
        ? excessPath(window, row.benchmarkNav, window.length - 1) : null;
      return { row, path, window };
    });
  const limit = Math.max(1, ...series.flatMap(({ path }) => path?.map(Math.abs) ?? []));

  return <section aria-label="Performance vs benchmark" className="rounded-lg bg-[#09162c] p-4 text-slate-50 sm:p-6">
    <div className="flex flex-wrap items-center justify-between gap-3 pb-3">
      <div>
        <h2 className="font-serif text-2xl font-bold sm:text-3xl">Performance vs benchmark</h2>
        <p className="mt-1 text-sm text-slate-300">Cumulative return difference in percentage points · Shared scale</p>
      </div>
      <div className="flex flex-wrap gap-2">
        {(['1m', '3m', '1y'] as const).map(n => <button key={n} aria-pressed={n === period} onClick={() => setPeriod(n)}
          className="min-h-11 rounded border border-slate-400 px-2 text-xs font-medium aria-pressed:bg-teal-50 aria-pressed:text-slate-950 sm:px-3">
          {n === '1m' ? '1 month' : n === '3m' ? '3 months' : '1 year'}
        </button>)}
      </div>
    </div>
    {loading ? <p role="status">Reading historical evidence…</p> : !series.length ? <p>No active strategy histories available.</p> :
      series.map(({ row, path, window }) => {
        const end = Number((path?.[path.length - 1] ?? 0).toFixed(2));
        const start = Date.parse(window[0]?.date);
        const span = Date.parse(row.asOf) - start;
        const color = end < 0 ? '#ff998f' : '#87f4cb';
        return <Link key={row.id} to={row.href} className="grid grid-cols-[1fr_auto] items-center gap-2 border-t border-slate-600 py-4 hover:bg-white/5 md:grid-cols-[minmax(14rem,1fr)_2fr_9rem] md:gap-5">
          <div className="min-w-0">
            <h3 className="font-serif text-lg font-semibold leading-tight">{row.title}</h3>
            <p className="mt-1 text-xs text-slate-300">vs {row.benchmark.replace(/_/g, ' ').toUpperCase()} · {row.stale && <strong className="text-amber-300">Stale · </strong>}
              {path && window[0].date + ' — '}{row.asOf}</p>
          </div>
          {path ? <>
            <svg aria-hidden="true" className="col-span-2 row-start-2 h-14 w-full md:col-span-1 md:row-start-auto" viewBox="0 0 400 60" preserveAspectRatio="none">
              <path d="M0 30H400" stroke="#94a3b8" strokeDasharray="4 4" />
              <polyline fill="none" stroke={color} strokeWidth="2.5" strokeLinejoin="round" vectorEffect="non-scaling-stroke"
                points={path.map((v, i) => [400 * (Date.parse(window[i].date) - start) / span, 30 - 27 * v / limit].join(',')).join(' ')} />
            </svg>
            <strong className="text-right font-serif text-xl tabular-nums sm:text-2xl" style={{ color }}>{end > 0 ? '+' : ''}{end.toFixed(2)} pp</strong>
          </> : <span className="text-right text-xs text-slate-300 md:col-span-2">Incomplete paired history</span>}
        </Link>;
      })}
    <p className="border-t border-slate-600 pt-3 text-xs text-slate-300">Historical returns only · Each line uses the dates shown and a dashed zero line. Observation frequency varies by strategy. No forecast or trading signal.</p>
  </section>;
}
