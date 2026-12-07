import { describe, expect, it, vi } from 'vitest';
import {
  isLocalResearchHost,
  loadLocalDataReadiness,
  loadLocalRacetrackRebalanceHistory,
  loadLocalStudiesIndex,
  loadLocalStudyReceipt,
  parseLocalDataReadiness,
  parseLocalRacetrackRebalanceHistory,
  parseLocalStudiesIndex,
  parseLocalStudyReceipt,
} from './local-research-bridge';

const SHA64 = 'a'.repeat(64);
const RECEIPT_HASH = 'f42a2963571e977ff734a75a8bf83db4e43fbf8702df380ec1aeeafd50aaa69d';

function jsonResponse(payload: unknown, status = 200, headers: Record<string, string> = {}): Response {
  const body = JSON.stringify(payload);
  return new Response(body, {
    status,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      'Cache-Control': 'no-store',
      ...headers,
    },
  });
}

function validStudiesIndex() {
  return {
    schema_version: '1.0',
    research_only: true,
    trade_ready: false,
    available: true,
    studies: [
      {
        study_id: 'cross_sectional_xgb_v1',
        receipt_hash: RECEIPT_HASH,
        template_id: 'cross_sectional_xgb_v1',
        hypothesis_name: 'US Tech XGBoost',
        created_at: '2026-10-27T11:05:44Z',
        market: 'us',
        cutoff: '2025-06-30',
        verdict: 'ready',
        blocked_reasons: [],
        summary_metrics: { overall_oos_net_return: 0.0059, rank_ic: 0.0213 },
        relative_path: `artifacts/research_studies/cross_sectional_xgb_v1/${RECEIPT_HASH}.json`,
      },
    ],
  };
}

function validStudyReceipt() {
  return {
    schema_version: '1.0',
    study_id: 'cross_sectional_xgb_v1',
    study_hash: RECEIPT_HASH,
    status: 'ready',
    market: 'us',
    research_only: true,
    trade_ready: false,
  };
}

function validDataReadiness() {
  return {
    schema_version: '1.0',
    research_only: true,
    trade_ready: false,
    bundle_id: SHA64,
    built_at: '2026-11-27T18:37:35+00:00',
    evidence_cutoff: '2026-11-27',
    readiness: {
      built_at: '2026-11-27T18:37:35+00:00',
      bundle_id: SHA64,
      evidence_cutoff: '2026-11-27',
      schema_version: '1.1',
      research_only: true,
      trade_ready: false,
      source_receipts: [
        {
          path: 'sources/governed-source-receipt.json',
          sha256: 'b'.repeat(64),
          source_ids: ['us_events'],
        },
      ],
      summary: {
        component_count: 1,
        ready_component_count: 0,
        partial_component_count: 1,
        blocked_component_count: 0,
        ready_training_profiles: ['us_selected_price_only_v1'],
        blocked_training_profiles: ['us_selected_alpha158_v1'],
      },
    },
    components: [
      {
        component_id: 'fundamentals.us_selected_equities_v2',
        component_kind: 'fundamental_coverage',
        market: 'us',
        pool_id: 'us_selected_equities_v2',
        status: 'partial',
        evidence_cutoff: '2026-11-10',
        first_date: '2009-06-04',
        last_date: '2026-11-10',
        expected_symbol_count: 87,
        ready_symbol_count: 86,
        coverage_ratio: 86 / 87,
        missing_symbols: ['SBGSY'],
        invalid_symbols: [],
        quarantined_symbols: [],
        not_yet_applicable_symbols: [],
        providers: ['SEC_COMPANYFACTS'],
        details: {},
        research_only: true,
        trade_ready: false,
      },
    ],
    training_profiles: [
      {
        profile_id: 'us_selected_alpha158_v1',
        market: 'us',
        candidate_pool_id: 'us_selected_equities_v2',
        candidate_count: 87,
        references: ['QQQ'],
        status: 'blocked',
        failed_gates: ['factors.qlib_alpha158.panel.us.v1'],
        required_components: [
          {
            component_id: 'factors.qlib_alpha158.panel.us.v1',
            accepted_statuses: ['ready'],
            allow_not_yet_applicable: false,
            applicable_coverage_ratio: null,
            coverage_basis: 'all_symbols',
            minimum_coverage_ratio: 1.0,
            gate_status: 'blocked',
            gate_reasons: ['component_missing'],
            observed: null,
          },
        ],
        research_only: true,
        trade_ready: false,
      },
    ],
    governed_source_receipt: {
      schema_version: '1.0',
      repository: 'liuh886/alpha_engine',
      research_only: true,
      trade_ready: false,
      sources: [
        {
          source_id: 'us_events',
          source_kind: 'selected_pool_events',
          market: 'us',
          pool_id: 'us_selected_equities_v2',
          evidence_cutoff: '2026-11-10',
          retrieval_method: 'durable_release',
          research_only: true,
          trade_ready: false,
        },
      ],
    },
  };
}

function validRebalanceHistory() {
  return {
    schema_version: '1.0',
    market: 'us' as const,
    version_sha: SHA64,
    runner_id: 'us87_ew_pool_runner_v1',
    rebalance_count: 2,
    snapshots: [
      { date: '2026-09-01', weights: { AAPL: 0.5, MSFT: 0.5 }, turnover: 1.0, cash_weight: 0.0 },
      { date: '2026-10-01', weights: { AAPL: 0.5, MSFT: 0.5 }, turnover: 0.0, cash_weight: 0.0 },
    ],
    research_only: true,
    trade_ready: false,
  };
}

describe('isLocalResearchHost', () => {
  it('accepts strictly loopback hosts and rejects hosted domains', () => {
    expect(isLocalResearchHost('localhost')).toBe(true);
    expect(isLocalResearchHost('LOCALHOST')).toBe(true);
    expect(isLocalResearchHost('127.0.0.1')).toBe(true);
    expect(isLocalResearchHost('[::1]')).toBe(true);
    expect(isLocalResearchHost('::1')).toBe(true);

    expect(isLocalResearchHost('liuh886.github.io')).toBe(false);
    expect(isLocalResearchHost('localhost.evil.example')).toBe(false);
    expect(isLocalResearchHost('127.0.0.1.evil.example')).toBe(false);
    expect(isLocalResearchHost('192.168.1.20')).toBe(false);
    expect(isLocalResearchHost('')).toBe(false);
  });
});

describe('hosted mode zero-fetch guarantee', () => {
  it('issues 0 fetch calls across all four loaders on hosted domains', async () => {
    const fetchMock = vi.fn<typeof fetch>();
    const opts = { hostname: 'liuh886.github.io', fetchImpl: fetchMock };

    expect(await loadLocalStudiesIndex(opts)).toEqual({ mode: 'hosted', available: false });
    expect(await loadLocalStudyReceipt('cross_sectional_xgb_v1', RECEIPT_HASH, opts)).toEqual({
      mode: 'hosted',
      available: false,
    });
    expect(await loadLocalDataReadiness(opts)).toEqual({ mode: 'hosted', available: false });
    expect(await loadLocalRacetrackRebalanceHistory('us', SHA64, 'us87_ew_pool_runner_v1', opts)).toEqual({
      mode: 'hosted',
      available: false,
    });

    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe('localhost mode loaders and fail-closed parsers', () => {
  it('loads and validates all four endpoints on localhost', async () => {
    const fetchMock = vi.fn<typeof fetch>(async input => {
      const url = String(input);
      if (url === '/__local_research/studies/index.json') return jsonResponse(validStudiesIndex());
      if (url === `/__local_research/studies/cross_sectional_xgb_v1/${RECEIPT_HASH}.json`) {
        return jsonResponse(validStudyReceipt());
      }
      if (url === '/__local_research/data-readiness/summary.json') return jsonResponse(validDataReadiness());
      if (url === `/__local_research/racetrack/us/versions/${SHA64}/rebalance-history/us87_ew_pool_runner_v1.json`) {
        return jsonResponse(validRebalanceHistory());
      }
      return jsonResponse({ error: 'Not found' }, 404);
    });
    const opts = { hostname: '127.0.0.1', fetchImpl: fetchMock };

    const studies = await loadLocalStudiesIndex(opts);
    expect(studies.mode).toBe('local');
    expect(studies.available).toBe(true);
    if (studies.available) expect(studies.data.studies).toHaveLength(1);

    const receipt = await loadLocalStudyReceipt('cross_sectional_xgb_v1', RECEIPT_HASH, opts);
    expect(receipt.mode).toBe('local');
    expect(receipt.available).toBe(true);
    if (receipt.available) expect(receipt.data.study_id).toBe('cross_sectional_xgb_v1');

    const readiness = await loadLocalDataReadiness(opts);
    expect(readiness.mode).toBe('local');
    expect(readiness.available).toBe(true);
    if (readiness.available) expect(readiness.data.components[0].missing_symbols).toEqual(['SBGSY']);

    const history = await loadLocalRacetrackRebalanceHistory('us', SHA64, 'us87_ew_pool_runner_v1', opts);
    expect(history.mode).toBe('local');
    expect(history.available).toBe(true);
    if (history.available) expect(history.data.rebalance_count).toBe(2);

    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it('fails closed on invalid identifiers without calling fetch', async () => {
    const fetchMock = vi.fn<typeof fetch>();
    const opts = { hostname: 'localhost', fetchImpl: fetchMock };

    const badStudy = await loadLocalStudyReceipt('../escape', RECEIPT_HASH, opts);
    expect(badStudy).toMatchObject({ mode: 'local', available: false });

    const badHash = await loadLocalStudyReceipt('valid_study', 'not-hex', opts);
    expect(badHash).toMatchObject({ mode: 'local', available: false });

    const badRunner = await loadLocalRacetrackRebalanceHistory('us', SHA64, '../evil', opts);
    expect(badRunner).toMatchObject({ mode: 'local', available: false });

    const badSha = await loadLocalRacetrackRebalanceHistory('us', 'short', 'us87_ew_pool_runner_v1', opts);
    expect(badSha).toMatchObject({ mode: 'local', available: false });

    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('rejects non-research-only, trade-ready, or account-field payloads fail-closed', async () => {
    expect(() => parseLocalStudiesIndex({ ...validStudiesIndex(), research_only: false })).toThrow(/research-only/);
    expect(() => parseLocalStudiesIndex({ ...validStudiesIndex(), trade_ready: true })).toThrow(/research-only/);

    expect(() => parseLocalStudyReceipt({ ...validStudyReceipt(), trade_ready: true })).toThrow(/research-only/);
    expect(() => parseLocalStudyReceipt({ ...validStudyReceipt(), broker: 'leak' })).toThrow(/Personal account/);

    const badReadiness = validDataReadiness();
    badReadiness.components[0] = { ...badReadiness.components[0], trade_ready: true as unknown as false };
    expect(() => parseLocalDataReadiness(badReadiness)).toThrow(/research-only/);

    const missingReceiptSha = validDataReadiness();
    missingReceiptSha.readiness.source_receipts = [];
    expect(() => parseLocalDataReadiness(missingReceiptSha)).toThrow(/source_receipts/);

    expect(() =>
      parseLocalRacetrackRebalanceHistory({ ...validRebalanceHistory(), research_only: false }),
    ).toThrow(/research-only/);
    expect(() =>
      parseLocalRacetrackRebalanceHistory({ ...validRebalanceHistory(), rebalance_count: 99 }),
    ).toThrow(/rebalance_count/);

    const fetchMock = vi.fn<typeof fetch>(async () =>
      jsonResponse({ ...validStudyReceipt(), trade_ready: true }),
    );
    const result = await loadLocalStudyReceipt('cross_sectional_xgb_v1', RECEIPT_HASH, {
      hostname: 'localhost',
      fetchImpl: fetchMock,
    });
    expect(result).toMatchObject({ mode: 'local', available: false });
  });

  it('returns structured error on HTTP errors and oversized payloads', async () => {
    const notFoundFetch = vi.fn<typeof fetch>(async () => jsonResponse({ error: 'Not found' }, 404));
    const missing = await loadLocalDataReadiness({ hostname: 'localhost', fetchImpl: notFoundFetch });
    expect(missing).toEqual({ mode: 'local', available: false, error: 'Not found', status: 404 });

    const oversizedFetch = vi.fn<typeof fetch>(async () =>
      new Response('{}', { status: 200, headers: { 'Content-Length': String(9 * 1024 * 1024) } }),
    );
    const oversized = await loadLocalStudiesIndex({ hostname: 'localhost', fetchImpl: oversizedFetch });
    expect(oversized).toMatchObject({ mode: 'local', available: false });
    if (!oversized.available && oversized.mode === 'local') {
      expect(oversized.error).toContain('8 MB');
    }
  });
});
