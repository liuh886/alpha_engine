import { describe, expect, it } from 'vitest';
import { excessPath } from './excess-path';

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
