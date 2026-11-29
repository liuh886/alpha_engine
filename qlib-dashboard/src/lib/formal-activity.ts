import type { GovernedRunSummary } from './governed-run';
import { formatEventAction } from './security-format';
import { parseNavTrades } from './strategy-chart';

/** Deltas smaller than this are float noise, not a retained rebalance change. */
const WEIGHT_DELTA_EPSILON = 1e-9;

export const MAX_FORMAL_REBALANCE_CHANGES = 5;

export type FormalRebalanceStatus = 'ready' | 'empty' | 'unavailable';

/** One changed instrument on the latest retained rebalance date. */
export interface FormalRebalanceChange {
  instrument: string;
  /** Raw ledger action, kept traceable (`buy` and `BUY` both occur). */
  action: string;
  /** Readable action via the shared ledger formatter. */
  actionLabel: string;
  previousWeight: number | null;
  targetWeight: number | null;
  /** `target_weight - previous_weight` when both are retained numbers. */
  delta: number | null;
  reason: string | null;
}

export interface FormalRebalanceEntry {
  run: GovernedRunSummary;
  status: FormalRebalanceStatus;
  /** Latest date retained in the trades section, null when unavailable/empty. */
  latestDate: string | null;
  /** Every retained trade row on `latestDate`, including HOLD/zero-weight rows. */
  rowsOnDate: number;
  /** Non-zero changes on `latestDate`, largest absolute delta first. Capped. */
  changes: FormalRebalanceChange[];
  /** Total non-zero changes before the display cap. */
  changeCount: number;
  /** Read failure, stated rather than replaced by an empty list. */
  reason: string | null;
}

/** One run's verified trades section, or the error that prevented the read. */
export interface FormalTradesRead {
  run: GovernedRunSummary;
  /** Payload from `loadRunSection(run, 'trades')`, when the read succeeded. */
  payload?: unknown;
  error?: string | null;
}

function numeric(value: number | null | undefined): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function weightDelta(previous: number | null, target: number | null): number | null {
  if (previous === null || target === null) return null;
  const delta = target - previous;
  return Object.is(delta, -0) ? 0 : delta;
}

function unavailable(run: GovernedRunSummary, reason: string): FormalRebalanceEntry {
  return {
    run,
    status: 'unavailable',
    latestDate: null,
    rowsOnDate: 0,
    changes: [],
    changeCount: 0,
    reason,
  };
}

/** Aggregate exactly one verified trades read into the rebalance log shape. */
function aggregateRead(read: FormalTradesRead, limit: number): FormalRebalanceEntry {
  if (read.error) return unavailable(read.run, read.error);
  if (read.payload === undefined) {
    return unavailable(read.run, 'The trades section was not read.');
  }

  const trades = parseNavTrades(read.payload);
  if (trades.length === 0) {
    return {
      run: read.run,
      status: 'empty',
      latestDate: null,
      rowsOnDate: 0,
      changes: [],
      changeCount: 0,
      reason: null,
    };
  }

  const latestDate = trades.reduce((latest, trade) => (trade.date > latest ? trade.date : latest), '');
  const rows = trades.filter(trade => trade.date === latestDate);

  const changed = rows.reduce<FormalRebalanceChange[]>((result, trade) => {
    const instrument = trade.instrument?.trim();
    if (!instrument) return result;
    const previous = numeric(trade.previous_weight);
    const target = numeric(trade.target_weight);
    const delta = weightDelta(previous, target);
    if (delta === null || Math.abs(delta) < WEIGHT_DELTA_EPSILON) return result;
    result.push({
      instrument,
      action: trade.action,
      actionLabel: formatEventAction(trade.action),
      previousWeight: previous,
      targetWeight: target,
      delta,
      reason: trade.reason ?? null,
    });
    return result;
  }, []);

  changed.sort((left, right) => (
    Math.abs(right.delta ?? 0) - Math.abs(left.delta ?? 0)
    || left.instrument.localeCompare(right.instrument)
  ));

  return {
    run: read.run,
    status: 'ready',
    latestDate,
    rowsOnDate: rows.length,
    changes: changed.slice(0, limit),
    changeCount: changed.length,
    reason: null,
  };
}

/**
 * Pure cross-strategy aggregation of the latest retained formal rebalance.
 * Reads nothing: callers pass the already verified `trades` payloads (or their
 * errors). Each market stays on its own run; nothing is merged across markets.
 */
export function buildFormalRebalanceLog(
  reads: readonly FormalTradesRead[],
  limit: number = MAX_FORMAL_REBALANCE_CHANGES,
): FormalRebalanceEntry[] {
  return reads.map(read => aggregateRead(read, limit));
}
