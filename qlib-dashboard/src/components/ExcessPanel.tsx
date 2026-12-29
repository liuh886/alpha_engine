import { ReplayCaveat } from './ReplayCaveat';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { closedMonths, excessPath, monthComparisons } from '@/lib/excess-path';
import type { ModelRankingRow, StrategyRankingRow } from '@/lib/model-ranking';
import { navSeriesForPeriod } from '@/lib/nav-returns';
import { windowReturns } from '@/lib/strategy-chart';

const periods = { '1m': '1 month', '3m': '3 months', '1y': '1 year', monthly: 'Monthly' };
type View = keyof typeof periods;
const monthLabel = new Intl.DateTimeFormat('en-US', { month: 'short', year: 'numeric', timeZone: 'UTC' });
const monthName = (month: string) => monthLabel.format(new Date(month + '-01'));
const benchmark = (row: StrategyRankingRow) => row.benchmark.replace(/_/g, ' ').toUpperCase();

function signed(value: number, digits = 2) {
  const rounded = Number(value.toFixed(digits));
  return (rounded > 0 ? '+' : '') + rounded.toFixed(digits);
}

function ink(value: number) {
  return Math.abs(value) < 0.005 ? '#e2e8f0' : value < 0 ? '#ffab9d' : '#87f4cb';
}

function Identity({ row }: { row: StrategyRankingRow }) {
  return <div>
    <h3 className="font-serif text-lg font-semibold leading-tight">{row.title}</h3>
    <p className="mt-1 text-xs text-slate-300">
      {row.stale && <strong className="text-amber-300">Stale · </strong>}vs {benchmark(row)}
    </p>
  </div>;
}

function MonthGrid({ rows }: { rows: StrategyRankingRow[] }) {
  const [index, setIndex] = useState(11);
  const months = closedMonths(rows.reduce((latest, r) => r.asOf > latest ? r.asOf : latest, ''));
  if (!months.length) return <p>Monthly history unavailable.</p>;
  const data = rows.map(row => ({
    row, values: monthComparisons(months, row.nav, row.benchmarkField ? row.benchmarkNav : [], row.provisionalDates),
  }));
  const scale = Math.max(1, ...data.flatMap(r => r.values.map(v => Math.abs(v?.difference ?? 0))));
  const step = 'grid h-11 w-11 place-items-center rounded border border-slate-500 hover:bg-white/10 disabled:opacity-30';
  return <>
    <div className="flex flex-wrap items-center justify-between gap-3 pb-3">
      <p className="text-sm text-slate-300">Select a month to compare all strategies.</p>
      <div className="flex items-center gap-3">
        <button className={step} aria-label="Previous month" disabled={!index} onClick={() => setIndex(index - 1)}>
          <ChevronLeft aria-hidden="true" size={16} />
        </button>
        <strong className="w-24 text-center" aria-live="polite">{monthName(months[index])}</strong>
        <button className={step} aria-label="Next month" disabled={index === 11} onClick={() => setIndex(index + 1)}>
          <ChevronRight aria-hidden="true" size={16} />
        </button>
      </div>
    </div>
    {data.map(({ row, values }) => {
      const valid = values.filter(v => v !== null);
      const ahead = valid.filter(v => v.difference >= .005).length;
      const selected = values[index];
      return <div key={row.id} className="grid gap-3 border-t border-slate-600 py-4 xl:grid-cols-[11rem_1fr]">
        <div className="flex flex-wrap items-center justify-between gap-2 xl:block">
          <Link to={row.href} className="hover:underline"><Identity row={row} /></Link>
          <div className="text-xs text-slate-300 xl:mt-2">
            {valid.length ? `Ahead in ${ahead} of ${valid.length} measured months` : 'No comparable months'}
          </div>
        </div>
        <div>
          <div className="grid grid-cols-6 gap-1 sm:grid-cols-12">
            {values.map((v, i) => {
              const date = monthName(months[i]);
              const gap = v?.difference ?? 0;
              const tone = gap < 0 ? '220,76,54' : '33,161,127';
              const fill = !v || Math.abs(gap) < .005 ? '#223047' : `rgba(${tone},${.19 + .49 * Math.abs(gap) / scale})`;
              return <button key={months[i]} aria-pressed={index === i}
                className="flex min-h-12 min-w-0 flex-col items-center justify-center rounded text-[11px] tabular-nums hover:ring-1 aria-pressed:ring-2 aria-pressed:ring-inset aria-pressed:ring-white"
                style={{ backgroundColor: fill }} onClick={() => setIndex(i)}
                aria-label={`${row.title}, ${date}, ${v ? signed(gap) + ' pp' : 'unavailable'}`}>
                <span className="text-slate-200">{date.slice(0, 3)}</span>
                <strong>{v ? signed(gap, 1) : '—'}</strong>
              </button>;
            })}
          </div>
          <p className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs tabular-nums text-slate-300">
            {selected ? <>
              <span>{selected.start} — {selected.end}</span>
              <span>{row.title} {signed(selected.strategy)}%</span>
              <span>{benchmark(row)} {signed(selected.benchmark)}%</span>
              <strong style={{ color: ink(selected.difference) }}>{signed(selected.difference)} pp</strong>
            </> : `No comparable month-end pair for ${monthName(months[index])}.`}
          </p>
        </div>
      </div>;
    })}
    <p className="border-t border-slate-600 pt-3 text-xs leading-5 text-slate-300">
      Historical gaps in percentage points · Last observed dates in consecutive months, each in its final seven calendar days.
      Dashes exclude provisional, incomplete or unpaired histories. Ahead counts use gaps rounded to two decimals.
    </p>
  </>;
}

function Paths({ rows, period }: { rows: StrategyRankingRow[]; period: Exclude<View, 'monthly'> }) {
  const series = rows.map(row => {
    const window = navSeriesForPeriod(row.nav, period);
    const path = row.benchmarkField && row.cells[period].coverage.state === 'full'
      ? excessPath(window, row.benchmarkNav, window.length - 1) : null;
    const returns = path && windowReturns(window, row.benchmarkNav);
    return { row, path, window, returns };
  });
  const limit = Math.max(1, ...series.flatMap(({ path }) => path?.map(Math.abs) ?? []));
  return <>
    <div className="flex flex-wrap justify-between gap-x-2 pb-3 text-xs text-slate-300">
      <p>Cumulative return difference in percentage points</p>
      <p>Shared scale ±{limit.toFixed(2)} pp</p>
    </div>
    {series.map(({ row, path, window, returns }) => {
      const end = path ? path[path.length - 1] : 0;
      const start = Date.parse(window[0]?.date);
      const span = Date.parse(row.asOf) - start;
      const provisional = window.some(p => row.provisionalDates?.includes(p.date));
      return <Link key={row.id} to={row.href} className="grid grid-cols-[1fr_auto] items-center gap-2 border-t border-slate-600 py-4 hover:bg-white/5 md:grid-cols-[minmax(11rem,1fr)_2fr_10rem] md:gap-5">
        <div className="min-w-0">
          <Identity row={row} />
          <p className="mt-1 text-xs text-slate-300">{path && window[0].date + ' — '}{row.asOf}</p>
          {provisional && <p className="mt-1 text-xs text-amber-300">Includes provisional mark</p>}
        </div>
        {path && returns && returns.strategy !== null && returns.baseline !== null ? <>
          <svg aria-hidden="true" className="col-span-2 row-start-2 h-14 w-full md:col-span-1 md:row-start-auto" viewBox="0 0 400 60" preserveAspectRatio="none">
            <path d="M0 30H400" stroke="#94a3b8" strokeDasharray="4 4" />
            <polyline fill="none" stroke={ink(end)} strokeWidth="2.5" strokeLinejoin="round" vectorEffect="non-scaling-stroke"
              points={path.map((v, i) => [400 * (Date.parse(window[i].date) - start) / span, 30 - 27 * v / limit].join(',')).join(' ')} />
          </svg>
          <div className="text-right tabular-nums">
            <strong className="font-serif text-xl sm:text-2xl" style={{ color: ink(end) }}>{signed(end)} pp</strong>
            <p className="text-xs text-slate-300"><span className="sr-only">Strategy </span>{signed(returns.strategy * 100)}% vs <span className="sr-only">{benchmark(row)} </span>{signed(returns.baseline * 100)}%</p>
          </div>
        </> : <span className="max-w-32 text-right text-xs text-slate-300 md:col-span-2 md:max-w-none">Incomplete paired history</span>}
      </Link>;
    })}
    <p className="border-t border-slate-600 pt-3 text-xs leading-5 text-slate-300">Historical returns only · The dashed line marks zero. Dates and observation frequency vary by strategy. No forecast or trading signal.</p>
  </>;
}

export function ExcessPanel({ rows, loading, missing = [] }: { rows: ModelRankingRow[]; loading: boolean; missing?: string[] }) {
  const [period, setPeriod] = useState<View>('3m');
  const active = rows.filter((r): r is StrategyRankingRow => r.kind === 'strategy' && !r.contractFrozen);
  return <section aria-label="Performance vs benchmark" className="rounded-lg bg-[#09162c] p-4 text-slate-50 sm:p-6">
    <div className="flex flex-wrap items-center justify-between gap-3 pb-4">
      <h2 className="font-serif text-2xl font-bold sm:text-3xl">Performance vs benchmark</h2>
      <div className="flex flex-wrap gap-1 sm:gap-2">
        {(Object.keys(periods) as View[]).map(n => <button key={n} aria-pressed={n === period} onClick={() => setPeriod(n)}
          className="min-h-11 rounded border border-slate-400 px-1.5 text-xs font-medium aria-pressed:bg-teal-50 aria-pressed:text-slate-950 sm:px-3">
          {periods[n]}
        </button>)}
      </div>
    </div>
    {!loading && active.some(row => row.modelVersionId === 'us_x1_3') && <ReplayCaveat />}
    {!loading && missing.length > 0 && <p role="status" className="mb-3 text-sm text-amber-300">History unavailable for {missing.join(', ')}.</p>}
    {loading ? <p role="status">Reading historical evidence…</p> : !active.length ? <p>No active strategy histories available.</p>
      : period === 'monthly' ? <MonthGrid rows={active} /> : <Paths rows={active} period={period} />}
  </section>;
}
