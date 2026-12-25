/**
 * Request-time freshness evaluator backed by the static official-exchange
 * market schedule and per-factor deadline configuration.
 *
 * Parity target: src/factor_api/freshness.py.
 */

import {
  DATE_PATTERN,
  SCHEDULE_SCHEMA,
  isPlainObject,
  type AllowlistEntry,
} from "./contracts.ts";

export interface ScheduleSession {
  session: string;
  closeUtcMs: number;
}

export interface MarketSchedule {
  markets: Map<string, ScheduleSession[]>;
}

export interface ExpectedSessionState {
  expected_session: string | null;
  deadline_utc: string | null;
  close_utc: string | null;
  available_at: string | null;
}

export interface FreshnessResult extends ExpectedSessionState {
  freshness: "fresh" | "stale";
}

export class FactorScheduleError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "FactorScheduleError";
  }
}

export function parseUtcMs(value: string): number {
  const text = value.trim();
  if (!text) {
    throw new FactorScheduleError("UTC timestamp is empty");
  }
  if (!text.includes("T") || !(text.endsWith("Z") || /[+-]\d{2}:\d{2}$/.test(text))) {
    throw new FactorScheduleError(`timestamp must be timezone-qualified: ${value}`);
  }
  // Reject impossible calendar dates (e.g., 2026-02-30) that Date.parse might roll over.
  const datePart = text.slice(0, 10);
  if (!isValidIsoDate(datePart)) {
    throw new FactorScheduleError(`invalid calendar date in timestamp: ${value}`);
  }
  const ms = Date.parse(text);
  if (!Number.isFinite(ms)) {
    throw new FactorScheduleError(`invalid ISO timestamp: ${value}`);
  }
  return ms;
}

export function isValidIsoDate(value: string): boolean {
  if (!DATE_PATTERN.test(value)) {
    return false;
  }
  const [y, m, d] = value.split("-").map((part) => Number(part));
  const check = new Date(Date.UTC(y, m - 1, d));
  return (
    check.getUTCFullYear() === y &&
    check.getUTCMonth() === m - 1 &&
    check.getUTCDate() === d
  );
}

export function isoZ(ms: number): string {
  return new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z");
}

export function loadMarketSchedule(input: unknown): MarketSchedule {
  if (!isPlainObject(input) || input.schema_version !== SCHEDULE_SCHEMA) {
    throw new FactorScheduleError(`schedule requires schema_version=${SCHEDULE_SCHEMA}`);
  }
  const rawMarkets = input.markets;
  if (!isPlainObject(rawMarkets) || Object.keys(rawMarkets).length === 0) {
    throw new FactorScheduleError("schedule markets are required");
  }
  const markets = new Map<string, ScheduleSession[]>();
  for (const [market, raw] of Object.entries(rawMarkets)) {
    if (!isPlainObject(raw) || !Array.isArray(raw.sessions) || raw.sessions.length === 0) {
      throw new FactorScheduleError(`schedule sessions missing for ${market}`);
    }
    const sessions: ScheduleSession[] = [];
    let previous = "";
    for (const row of raw.sessions) {
      if (!isPlainObject(row)) {
        throw new FactorScheduleError(`invalid schedule row for ${market}`);
      }
      const session = typeof row.session === "string" ? row.session : "";
      if (!isValidIsoDate(session)) {
        throw new FactorScheduleError(`invalid session date: ${session}`);
      }
      if (previous && session <= previous) {
        throw new FactorScheduleError(`schedule sessions not ordered for ${market}`);
      }
      const closeRaw = typeof row.close_utc === "string" ? row.close_utc : "";
      const closeUtcMs = parseUtcMs(closeRaw);
      previous = session;
      sessions.push({ session, closeUtcMs });
    }
    markets.set(market, sessions);
  }
  return { markets };
}

function getSessions(schedule: MarketSchedule, market: string): ScheduleSession[] {
  const sessions = schedule.markets.get(market);
  if (!sessions || sessions.length === 0) {
    throw new FactorScheduleError(`market not in schedule: ${market}`);
  }
  return sessions;
}

export function sessionCloseMs(schedule: MarketSchedule, market: string, session: string): number {
  const sessions = getSessions(schedule, market);
  for (const row of sessions) {
    if (row.session === session) {
      return row.closeUtcMs;
    }
  }
  throw new FactorScheduleError(`session not in schedule: ${market}/${session}`);
}

export function availableAtIso(schedule: MarketSchedule, entry: AllowlistEntry, session: string): string {
  return isoZ(sessionCloseMs(schedule, entry.market, session) + entry.data_available_delay_minutes * 60_000);
}

export function deadlineUtcIso(schedule: MarketSchedule, entry: AllowlistEntry, session: string): string {
  return isoZ(sessionCloseMs(schedule, entry.market, session) + entry.update_deadline_minutes * 60_000);
}

export function historicalDeadlineIso(
  schedule: MarketSchedule,
  entry: AllowlistEntry,
  asOf: string,
): string {
  try {
    return deadlineUtcIso(schedule, entry, asOf);
  } catch {
    try {
      return availableAtIso(schedule, entry, asOf);
    } catch {
      return `${asOf}T23:59:59Z`;
    }
  }
}

export function expectedSession(
  schedule: MarketSchedule,
  entry: AllowlistEntry,
  nowMs: number,
): ExpectedSessionState {
  const sessions = getSessions(schedule, entry.market);
  const deadlineOffsetMs = entry.update_deadline_minutes * 60_000;
  let expected: ScheduleSession | null = null;
  for (const row of sessions) {
    if (row.closeUtcMs + deadlineOffsetMs <= nowMs) {
      expected = row;
    } else {
      break;
    }
  }
  if (expected === null) {
    return {
      expected_session: null,
      deadline_utc: null,
      close_utc: null,
      available_at: null,
    };
  }
  return {
    expected_session: expected.session,
    deadline_utc: isoZ(expected.closeUtcMs + deadlineOffsetMs),
    close_utc: isoZ(expected.closeUtcMs),
    available_at: isoZ(expected.closeUtcMs + entry.data_available_delay_minutes * 60_000),
  };
}

export function evaluateFreshness(
  asOf: string,
  entry: AllowlistEntry,
  schedule: MarketSchedule,
  nowMs: number,
): FreshnessResult {
  const state = expectedSession(schedule, entry, nowMs);
  const freshness =
    state.expected_session === null || asOf >= state.expected_session ? "fresh" : "stale";
  return { ...state, freshness };
}
