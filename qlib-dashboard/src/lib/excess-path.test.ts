import { describe, expect, it } from 'vitest';
import { closedMonths, excessPath, monthComparisons } from './excess-path';

describe('excessPath', () => {
  it('rebases last periods+1 points with different initial levels', () => {
    const nav = [
      { date: '2024-01-01', value: 100 },
      { date: '2024-01-02', value: 200 },
      { date: '2024-01-03', value: 100 },
      { date: '2024-01-04', value: 150 },
      { date: '2024-01-05', value: 200 },
    ];
    const baseline = [
      { date: '2024-01-01', value: 1000 },
      { date: '2024-01-02', value: 1200 },
      { date: '2024-01-03', value: 400 },
      { date: '2024-01-04', value: 500 },
      { date: '2024-01-05', value: 600 },
    ];

    expect(excessPath(nav, baseline, 2)).toEqual([0, 25, 50]);
  });

  it('returns null when nav has insufficient length', () => {
    const nav = [
      { date: '2024-01-01', value: 100 },
      { date: '2024-01-02', value: 110 },
      { date: '2024-01-03', value: 120 },
    ];
    const baseline = [
      { date: '2024-01-01', value: 200 },
      { date: '2024-01-02', value: 220 },
      { date: '2024-01-03', value: 240 },
    ];

    expect(excessPath(nav, baseline, 3)).toBeNull();
  });

  it('returns null when a middle date is missing', () => {
    const nav = [
      { date: '2024-01-01', value: 100 },
      { date: '2024-01-02', value: 110 },
      { date: '2024-01-03', value: 120 },
    ];
    const baseline = [
      { date: '2024-01-01', value: 200 },
      { date: '2024-01-03', value: 210 },
      { date: '2024-01-04', value: 220 },
    ];

    expect(excessPath(nav, baseline, 2)).toBeNull();
  });
});

describe('completed month comparisons', () => {
  const nav = [
    { date: '2025-12-31', value: 100 },
    { date: '2026-01-15', value: 107 },
    { date: '2026-01-30', value: 110 },
    { date: '2026-02-27', value: 99 },
    { date: '2026-03-13', value: 105 },
  ];
  const benchmark = [200, 205, 210, 210, 212].map((value, i) => ({ date: nav[i].date, value }));
  const months = ['2026-01', '2026-02', '2026-03'];

  it('omits the open month and keeps year boundaries in UTC', () => {
    expect(closedMonths('2026-01-03')).toEqual(Array.from({ length: 12 }, (_, i) =>
      '2025-' + String(i + 1).padStart(2, '0')));
    expect(closedMonths('2026-02-29')).toEqual([]);
    expect(closedMonths('')).toEqual([]);
    expect(monthComparisons(months, [], [])).toEqual([null, null, null]);
  });

  it('measures simple percentage point differences on the same endpoints', () => {
    const result = monthComparisons(months, nav, benchmark);
    expect(result[0]).toMatchObject({ start: '2025-12-31', end: '2026-01-30' });
    expect(result[0]?.strategy).toBeCloseTo(10);
    expect(result[0]?.benchmark).toBeCloseTo(5);
    expect(result[0]?.difference).toBeCloseTo(5);
    expect(result[1]?.difference).toBeCloseTo(-10);
    expect(result[2]).toBeNull();
  });

  it('never moves the endpoint back or substitutes a gap with zero', () => {
    const midGap = benchmark.filter((_, i) => i !== 1);
    const endGap = benchmark.filter((_, i) => i !== 2);
    expect(monthComparisons(months, nav, midGap)[0]).toBeNull();
    expect(monthComparisons(months, nav, endGap)).toEqual([null, null, null]);
    expect(monthComparisons(months, nav, benchmark, ['2026-01-30'])).toEqual([null, null, null]);
    const early = nav.filter((_, i) => i !== 2);
    expect(monthComparisons(months, early, benchmark)).toEqual([null, null, null]);
    expect(monthComparisons(months, nav.slice(1), benchmark)[0]).toBeNull();
    expect(monthComparisons(months, nav, nav)[0]?.difference).toBe(0);
  });
});
