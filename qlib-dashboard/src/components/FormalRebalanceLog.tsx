import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowRight, History } from 'lucide-react';
import { SecurityLink } from '@/components/SecurityLink';
import {
  buildFormalRebalanceLog,
  MAX_FORMAL_REBALANCE_CHANGES,
  type FormalRebalanceEntry,
} from '@/lib/formal-activity';
import { loadRunSection, type GovernedRunSummary } from '@/lib/governed-run';
import { formatSecurityPercent, humanizeEventReason } from '@/lib/security-format';

interface SectionRead {
  payload?: unknown;
  error?: string | null;
  loading: boolean;
}

const READ_ERROR = 'Trades section unavailable';

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function ChangeRow({ entry }: { entry: FormalRebalanceEntry }) {
  const { run } = entry;
  if (entry.changes.length === 0) {
    return (
      <p data-testid={`formal-rebalance-empty-${run.modelVersionId}`} className="mt-1.5 text-xs text-muted-foreground">
        No non-zero weight change was retained on this date ({entry.rowsOnDate} trade row
        {entry.rowsOnDate === 1 ? '' : 's'}).
      </p>
    );
  }
  return (
    <>
      <ul className="mt-1.5 space-y-1">
        {entry.changes.map(change => (
          <li
            key={`${change.instrument}:${change.action}`}
            data-testid={`formal-rebalance-change-${run.modelVersionId}-${change.instrument}`}
            className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-xs"
          >
            <span className="font-medium">{change.actionLabel}</span>
            <SecurityLink market={run.market} instrument={change.instrument} model={run.modelVersionId} />
            <span className="tabular-nums">{formatSecurityPercent(change.delta)}</span>
            <span className="text-muted-foreground">
              {formatSecurityPercent(change.previousWeight)} → {formatSecurityPercent(change.targetWeight)}
            </span>
            {change.reason ? (
              <span className="text-[11px] text-muted-foreground" title={change.reason}>
                {humanizeEventReason(change.reason)}
              </span>
            ) : null}
          </li>
        ))}
      </ul>
      {entry.changeCount > entry.changes.length ? (
        <p className="mt-1 text-[11px] text-muted-foreground">
          Showing the {MAX_FORMAL_REBALANCE_CHANGES} largest of {entry.changeCount} changed names on this date.
        </p>
      ) : null}
    </>
  );
}

function Entry({ entry }: { entry: FormalRebalanceEntry }) {
  const { run } = entry;
  return (
    <article
      data-testid={`formal-rebalance-entry-${run.modelVersionId}`}
      aria-label={`${run.title} formal rebalance log`}
      className="px-5 py-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Link to={`/strategies/${encodeURIComponent(run.modelVersionId)}`} className="text-sm font-semibold hover:text-primary">
            {run.title}
          </Link>
          <span className="rounded border bg-muted/40 px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground">
            {run.market.toUpperCase()}
          </span>
        </div>
        {entry.latestDate ? (
          <span data-testid={`formal-rebalance-date-${run.modelVersionId}`} className="text-xs text-muted-foreground">
            Latest retained rebalance · <span className="font-medium text-foreground">{entry.latestDate}</span>
          </span>
        ) : null}
      </div>

      {entry.status === 'unavailable' ? (
        <p data-testid={`formal-rebalance-unavailable-${run.modelVersionId}`} className="mt-1.5 text-xs text-warning">
          {READ_ERROR}: {entry.reason}
        </p>
      ) : entry.status === 'empty' ? (
        <p data-testid={`formal-rebalance-empty-${run.modelVersionId}`} className="mt-1.5 text-xs text-muted-foreground">
          No retained trade rows in this run's trades section.
        </p>
      ) : (
        <ChangeRow entry={entry} />
      )}
    </article>
  );
}

/**
 * Cross-strategy view of the latest retained formal rebalance per run. It reads
 * each run's own verified `trades` section through the shared per-run cache and
 * states a per-run failure rather than substituting an empty history. A slow
 * cadence legitimately keeps an older retained date; the date is shown as-is and
 * never described as current holdings.
 */
export function FormalRebalanceLog({ runs, loading = false }: {
  runs: GovernedRunSummary[];
  loading?: boolean;
}) {
  const [reads, setReads] = useState<Record<string, SectionRead>>({});
  const requested = useRef(new Map<string, string>());
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => {
    for (const run of runs) {
      const identity = `${run.manifestSha256 ?? ''}:${run.bundleId ?? ''}:${run.evidenceCutoff}`;
      if (requested.current.get(run.key) === identity) continue;
      requested.current.set(run.key, identity);
      setReads(previous => ({ ...previous, [run.key]: { loading: true } }));
      void loadRunSection(run, 'trades')
        .then(payload => {
          if (!mounted.current) return;
          setReads(previous => ({ ...previous, [run.key]: { payload, error: null, loading: false } }));
        })
        .catch(error => {
          if (!mounted.current) return;
          setReads(previous => ({ ...previous, [run.key]: { error: errorMessage(error), loading: false } }));
        });
    }
  }, [runs]);

  const readyReads = runs
    .filter(run => reads[run.key] && !reads[run.key].loading)
    .map(run => ({ run, payload: reads[run.key].payload, error: reads[run.key].error }));
  const entriesByKey = new Map(
    buildFormalRebalanceLog(readyReads).map(entry => [entry.run.key, entry]),
  );

  const reading = loading || runs.some(run => !reads[run.key] || reads[run.key].loading);

  return (
    <section className="overflow-hidden rounded-2xl border bg-card shadow-sm" aria-label="Formal rebalance change log" aria-busy={reading}>
      <header className="border-b bg-muted/15 px-5 py-3.5">
        <h2 className="flex items-center gap-2 text-sm font-semibold">
          <History className="h-4 w-4 text-primary" aria-hidden="true" />
          Formal rebalance change log
        </h2>
        <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
          Latest retained formal rebalance per strategy — formal history, not current operations. Slow-cadence
          strategies keep their older dates, and each market stays separate.
        </p>
      </header>

      {!runs.length ? (
        <p className="p-5 text-sm text-muted-foreground">
          {loading ? 'Reading formal strategies…' : 'No formal strategies are available for this change log.'}
        </p>
      ) : (
        <div className="divide-y">
          {runs.map(run => {
            const entry = entriesByKey.get(run.key);
            if (!entry) {
              return (
                <article key={run.key} className="px-5 py-3" aria-label={`${run.title} formal rebalance log`}>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-sm font-semibold">{run.title}</span>
                    <span className="rounded border bg-muted/40 px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground">
                      {run.market.toUpperCase()}
                    </span>
                  </div>
                  <p role="status" className="mt-1.5 text-xs text-muted-foreground">Reading retained formal trades…</p>
                </article>
              );
            }
            return <Entry key={run.key} entry={entry} />;
          })}
        </div>
      )}

      <footer className="border-t px-5 py-2.5">
        <Link to="/strategies" className="inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline">
          Open each strategy's Trades tab for the full ledger <ArrowRight className="h-3 w-3" aria-hidden="true" />
        </Link>
      </footer>
    </section>
  );
}
