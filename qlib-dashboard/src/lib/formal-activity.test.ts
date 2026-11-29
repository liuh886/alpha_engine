import { describe, expect, it } from 'vitest';
import type { GovernedRunSummary } from './governed-run';
import { buildFormalRebalanceLog, MAX_FORMAL_REBALANCE_CHANGES } from './formal-activity';

function run(modelVersionId: string, market = 'us'): GovernedRunSummary {
  return {
    key: `formal:${modelVersionId}`,
    modelFamilyId: modelVersionId,
    modelVersionId,
    runId: `${modelVersionId}-run`,
    bundleId: null,
    title: `${modelVersionId} title`,
    modelKind: 'rules_based_allocation',
    channel: 'formal',
    publicationStatus: 'accepted_formal_baseline',
    market,
    benchmark: 'qqq',
    generatedAt: '2026-11-20T00:00:00Z',
    evidenceCutoff: '2026-11-19',
    evidenceStatus: 'complete',
    decisionStatus: 'supported',
    manifestPath: null,
    manifestSha256: null,
    summary: {},
    manifest: null,
    loadWarnings: [],
  };
}

describe('buildFormalRebalanceLog', () => {
  it('keeps only the latest retained date and sorts signed weight deltas by size', () => {
    const entries = buildFormalRebalanceLog([{
      run: run('us_x1_3'),
      payload: [
        { date: '2026-10-01', action: 'BUY', instrument: 'OLD', previous_weight: 0, target_weight: 1 },
        { date: '2026-11-06', action: 'SELL', instrument: 'SMALL', previous_weight: 0.1, target_weight: 0 },
        { date: '2026-11-06', action: 'BUY', instrument: 'BIG', previous_weight: 0, target_weight: 0.25 },
        { date: '2026-11-06', action: 'DECREASE', instrument: 'MID', previous_weight: 0.5, target_weight: 0.45 },
      ],
    }]);

    expect(entries).toHaveLength(1);
    expect(entries[0].status).toBe('ready');
    expect(entries[0].latestDate).toBe('2026-11-06');
    expect(entries[0].rowsOnDate).toBe(3);
    expect(entries[0].changes.map(change => change.instrument)).toEqual(['BIG', 'SMALL', 'MID']);
    expect(entries[0].changes[0]).toMatchObject({
      instrument: 'BIG',
      previousWeight: 0,
      targetWeight: 0.25,
      delta: 0.25,
      action: 'BUY',
      actionLabel: 'Buy',
    });
    expect(entries[0].changes[2].delta).toBeCloseTo(-0.05);
    expect(entries[0].changeCount).toBe(3);
  });

  it('handles lower- and upper-case ledger actions through the shared formatter', () => {
    const entries = buildFormalRebalanceLog([{
      run: run('byd_v1_3', 'cn'),
      payload: [
        { date: '2026-08-04', action: 'sell', instrument: 'BYD', previous_weight: 1, target_weight: 0.75 },
        { date: '2026-08-04', action: 'BUY', instrument: '515180.SH', previous_weight: 0, target_weight: 0.25 },
      ],
    }]);

    expect(entries[0].changes.map(change => [change.action, change.actionLabel])).toEqual([
      ['BUY', 'Buy'],
      ['sell', 'Sell'],
    ]);
    // Same absolute delta: stable instrument ordering (515180.SH before BYD) keeps output deterministic.
    expect(entries[0].changes.map(change => change.instrument)).toEqual(['515180.SH', 'BYD']);
  });

  it('accepts the retained records envelope and reports an empty section honestly', () => {
    const [empty] = buildFormalRebalanceLog([{ run: run('empty'), payload: { records: [] } }]);
    expect(empty.status).toBe('empty');
    expect(empty.latestDate).toBeNull();
    expect(empty.changes).toEqual([]);
    expect(empty.reason).toBeNull();
  });

  it('states a read failure instead of substituting an empty list', () => {
    const [failed] = buildFormalRebalanceLog([{
      run: run('broken'),
      error: 'trades is not_retained',
    }]);
    expect(failed.status).toBe('unavailable');
    expect(failed.reason).toBe('trades is not_retained');
    expect(failed.changes).toEqual([]);
    expect(failed.latestDate).toBeNull();
  });

  it('treats HOLD rows and rows without both weights as unchanged, while still counting them', () => {
    const [entry] = buildFormalRebalanceLog([{
      run: run('holds'),
      payload: [
        { date: '2026-11-06', action: 'HOLD', instrument: 'AAA', previous_weight: 0.2, target_weight: 0.2 },
        { date: '2026-11-06', action: 'BUY', instrument: 'BBB', previous_weight: null, target_weight: 0.1 },
        { date: '2026-11-06', action: 'BUY', instrument: 'CCC', previous_weight: 0, target_weight: 0.1 },
      ],
    }]);
    expect(entry.status).toBe('ready');
    expect(entry.rowsOnDate).toBe(3);
    expect(entry.changes.map(change => change.instrument)).toEqual(['CCC']);
    expect(entry.changes[0].delta).toBeCloseTo(0.1);
  });

  it('caps the displayed changes but retains the full changed-name count', () => {
    const payload = Array.from({ length: MAX_FORMAL_REBALANCE_CHANGES + 2 }, (_, index) => ({
      date: '2026-11-06',
      action: 'BUY',
      instrument: `S${index}`,
      previous_weight: 0,
      target_weight: (index + 1) / 100,
    }));
    const [entry] = buildFormalRebalanceLog([{ run: run('many'), payload }]);
    expect(entry.changes).toHaveLength(MAX_FORMAL_REBALANCE_CHANGES);
    expect(entry.changeCount).toBe(MAX_FORMAL_REBALANCE_CHANGES + 2);
    expect(entry.changes[0].instrument).toBe(`S${MAX_FORMAL_REBALANCE_CHANGES + 1}`);
  });

  it('keeps one entry per run in input order', () => {
    const entries = buildFormalRebalanceLog([
      { run: run('first'), payload: [] },
      { run: run('second'), error: 'missing' },
    ]);
    expect(entries.map(entry => entry.run.modelVersionId)).toEqual(['first', 'second']);
  });
});
