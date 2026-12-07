// @vitest-environment node
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import { createServer } from 'node:http';
import { mkdir, mkdtemp, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { createLocalResearchBridgeHandler } from './local-research-bridge.mjs';
import { racetrackFirstSeasonFixture, racetrackFixture } from '../e2e/fixtures/racetrack.ts';

const REPO_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '../..');

function sha256(text) {
  return createHash('sha256').update(text).digest('hex');
}

async function createTempRepo() {
  const root = await mkdtemp(join(tmpdir(), 'alpha-local-bridge-'));
  return {
    root,
    async writeJson(relPath, value) {
      const fullPath = join(root, relPath);
      await mkdir(dirname(fullPath), { recursive: true });
      const raw = JSON.stringify(value, null, 2);
      await writeFile(fullPath, raw, 'utf8');
      return raw;
    },
    async writeRaw(relPath, raw) {
      const fullPath = join(root, relPath);
      await mkdir(dirname(fullPath), { recursive: true });
      await writeFile(fullPath, raw, 'utf8');
    },
    async cleanup() {
      expect(relative(resolve(tmpdir()), resolve(root))).toMatch(/^alpha-local-bridge-[^/\\]+$/);
      await rm(root, { recursive: true, force: true });
    },
  };
}

async function withBridgeServer(repoRoot, run) {
  const handler = createLocalResearchBridgeHandler(repoRoot);
  const server = createServer((req, res) => {
    handler(req, res, () => {
      res.writeHead(404, { 'Content-Type': 'text/plain' });
      res.end('fallthrough');
    });
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const address = server.address();
  const base = `http://127.0.0.1:${address.port}`;
  try {
    await run({ base, port: address.port, handler });
  } finally {
    server.closeAllConnections();
    server.close();
    await once(server, 'close');
  }
}

function invokeHandlerMock(handler, options) {
  const { url, method = 'GET', headers = {} } = options;
  const remoteAddress = 'remoteAddress' in options ? options.remoteAddress : '127.0.0.1';
  return new Promise((resolvePromise, rejectPromise) => {
    let status = null;
    let resHeaders = {};
    let body = '';
    let fellThrough = false;
    const response = {
      removeHeader() {},
      writeHead(code, hdrs = {}) {
        status = code;
        resHeaders = Object.fromEntries(
          Object.entries(hdrs).map(([k, v]) => [k.toLowerCase(), v]),
        );
      },
      end(chunk) {
        if (chunk !== undefined && chunk !== null) {
          body = Buffer.isBuffer(chunk) ? chunk.toString('utf8') : String(chunk);
        }
        resolvePromise({ status, headers: resHeaders, body, fellThrough });
      },
    };
    const request = {
      url,
      method,
      headers,
      socket: { remoteAddress },
    };
    Promise.resolve(
      handler(request, response, () => {
        fellThrough = true;
        resolvePromise({ status, headers: resHeaders, body, fellThrough });
      }),
    ).catch(rejectPromise);
  });
}

async function seedDataReadiness(repo, overrides = {}) {
  const sourceReceipt = overrides.sourceReceipt ?? {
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
  };
  const sourceRaw = await repo.writeJson('data/research/model_data_bundle_v1/sources/governed-source-receipt.json', sourceReceipt);
  const sourceSha = overrides.sourceSha ?? sha256(sourceRaw);

  const readiness = overrides.readiness ?? {
    schema_version: '1.1',
    bundle_id: 'a'.repeat(64),
    built_at: '2026-11-27T18:37:35+00:00',
    evidence_cutoff: '2026-11-27',
    research_only: true,
    trade_ready: false,
    source_receipts: [
      {
        path: 'sources/governed-source-receipt.json',
        sha256: sourceSha,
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
  };
  await repo.writeJson('data/research/model_data_bundle_v1/model-data-readiness.json', readiness);

  const components = overrides.components ?? [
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
      details: { explicit_status_count: 87 },
      research_only: true,
      trade_ready: false,
    },
  ];
  await repo.writeJson('data/research/model_data_bundle_v1/data-components.json', components);

  const profiles = overrides.profiles ?? [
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
  ];
  await repo.writeJson('data/research/model_data_bundle_v1/training-profiles.json', profiles);
}

async function seedRacetrack(repo, fixture) {
  const market = fixture.manifest.market;
  const marketDir = `data/racetrack/projections/${market}`;
  for (const [relPath, raw] of Object.entries(fixture.files)) {
    await repo.writeRaw(`${marketDir}/${relPath}`, raw);
  }
  const manifestRaw = JSON.stringify(fixture.manifest);
  await repo.writeRaw(`${marketDir}/manifest.json`, manifestRaw);
  await repo.writeRaw(`${marketDir}/versions/${fixture.manifest.release_id}/manifest.json`, manifestRaw);
}

function expectSecurityHeaders(headers) {
  expect(headers.get('cache-control')).toBe('no-store');
  expect(headers.get('x-content-type-options')).toBe('nosniff');
  expect(headers.get('access-control-allow-origin')).toBeNull();
  expect(headers.get('access-control-allow-credentials')).toBeNull();
}

describe('local-research-bridge security and endpoint contracts', () => {
  it('refuses non-loopback IPs before filesystem access', async () => {
    const handler = createLocalResearchBridgeHandler('/nonexistent-root');
    for (const remoteAddress of ['10.0.0.5', '192.168.1.20', '203.0.113.1', undefined]) {
      const res = await invokeHandlerMock(handler, {
        url: '/__local_research/studies/index.json',
        headers: { host: 'localhost:5173' },
        remoteAddress,
      });
      expect(res.fellThrough).toBe(false);
      expect(res.status).toBe(403);
      expect(res.headers['cache-control']).toBe('no-store');
      expect(res.headers['x-content-type-options']).toBe('nosniff');
      expect(res.headers['access-control-allow-origin']).toBeUndefined();
    }
  });

  it('refuses cross-origin Origin, Referer, Host, and Sec-Fetch-Site headers', async () => {
    const repo = await createTempRepo();
    try {
      await withBridgeServer(repo.root, async ({ base, handler }) => {
        const evilOrigin = await fetch(`${base}/__local_research/studies/index.json`, {
          headers: { Origin: 'https://evil.example' },
        });
        expect(evilOrigin.status).toBe(403);
        expectSecurityHeaders(evilOrigin.headers);

        const evilReferer = await fetch(`${base}/__local_research/studies/index.json`, {
          headers: { Referer: 'https://evil.example/attack' },
        });
        expect(evilReferer.status).toBe(403);
        expectSecurityHeaders(evilReferer.headers);

        const crossSite = await fetch(`${base}/__local_research/studies/index.json`, {
          headers: { 'Sec-Fetch-Site': 'cross-site' },
        });
        expect(crossSite.status).toBe(403);

        // Cross-port localhost same-site requests must also be refused with 403.
        const sameSite = await fetch(`${base}/__local_research/studies/index.json`, {
          headers: { 'Sec-Fetch-Site': 'same-site' },
        });
        expect(sameSite.status).toBe(403);

        const sameOrigin = await fetch(`${base}/__local_research/studies/index.json`, {
          headers: { 'Sec-Fetch-Site': 'same-origin' },
        });
        expect(sameOrigin.status).toBe(200);

        const directNone = await fetch(`${base}/__local_research/studies/index.json`, {
          headers: { 'Sec-Fetch-Site': 'none' },
        });
        expect(directNone.status).toBe(200);

        const badHost = await invokeHandlerMock(handler, {
          url: '/__local_research/studies/index.json',
          headers: { host: 'evil.example:5173' },
          remoteAddress: '127.0.0.1',
        });
        expect(badHost.status).toBe(403);

        const validReferer = await fetch(`${base}/__local_research/studies/index.json`, {
          headers: { Referer: `${base}/#/research`, Origin: base },
        });
        expect(validReferer.status).toBe(200);
        expectSecurityHeaders(validReferer.headers);
      });
    } finally {
      await repo.cleanup();
    }
  });

  it('allows GET and HEAD only and returns 405 for POST/PUT/DELETE/PATCH', async () => {
    const repo = await createTempRepo();
    try {
      await withBridgeServer(repo.root, async ({ base }) => {
        for (const method of ['POST', 'PUT', 'DELETE', 'PATCH']) {
          const res = await fetch(`${base}/__local_research/studies/index.json`, { method });
          expect(res.status).toBe(405);
          expect(res.headers.get('allow')).toBe('GET, HEAD');
          expectSecurityHeaders(res.headers);
        }

        const headRes = await fetch(`${base}/__local_research/studies/index.json`, { method: 'HEAD' });
        expect(headRes.status).toBe(200);
        expect(await headRes.text()).toBe('');
        expectSecurityHeaders(headRes.headers);
      });
    } finally {
      await repo.cleanup();
    }
  });

  it('rejects path traversal, encoded dot segments, null bytes, bad IDs, and symlink escapes', async () => {
    const repo = await createTempRepo();
    const outsideDir = await mkdtemp(join(tmpdir(), 'alpha-outside-'));
    try {
      const outsideFile = join(outsideDir, 'secret.json');
      await writeFile(
        outsideFile,
        JSON.stringify({ study_id: 'escape', status: 'ready', research_only: true, trade_ready: false }),
      );

      await withBridgeServer(repo.root, async ({ base, handler }) => {
        for (const badUrl of [
          '/__local_research/studies/../secrets.json',
          '/__local_research/studies/%2e%2e/secrets.json',
          '/__local_research/studies/valid/%2e%2e%2fsecret.json',
          '/__local_research/studies/foo%00bar/abcdef12.json',
          '/__local_research/studies//etc/passwd',
          '/__local_research/studies/bad/not-a-hex-hash.json',
          '/__local_research/studies/bad/1234.json',
          '/__local_research/unknown/route.json',
        ]) {
          const res = await invokeHandlerMock(handler, {
            url: badUrl,
            headers: { host: '127.0.0.1:5173' },
            remoteAddress: '127.0.0.1',
          });
          expect([403, 404]).toContain(res.status);
          expect(res.headers['access-control-allow-origin']).toBeUndefined();
        }

        const studyDir = join(repo.root, 'artifacts/research_studies/symlink_study');
        await mkdir(studyDir, { recursive: true });
        const linkHash = 'a'.repeat(16);
        let symlinkCreated = true;
        try {
          await symlink(outsideFile, join(studyDir, `${linkHash}.json`));
        } catch (error) {
          if (error.code === 'EPERM') symlinkCreated = false;
          else throw error;
        }
        if (symlinkCreated) {
          const escapedReceipt = await fetch(`${base}/__local_research/studies/symlink_study/${linkHash}.json`);
          expect(escapedReceipt.status).toBe(403);
          const escapedIndex = await fetch(`${base}/__local_research/studies/index.json`);
          expect(escapedIndex.status).toBe(403);
        }
      });
    } finally {
      await repo.cleanup();
      await rm(outsideDir, { recursive: true, force: true });
    }
  });

  it('returns empty studies index gracefully when artifacts/research_studies does not exist', async () => {
    const repo = await createTempRepo();
    try {
      await withBridgeServer(repo.root, async ({ base }) => {
        const res = await fetch(`${base}/__local_research/studies/index.json`);
        expect(res.status).toBe(200);
        expectSecurityHeaders(res.headers);
        const body = await res.json();
        expect(body).toEqual({
          schema_version: '1.0',
          research_only: true,
          trade_ready: false,
          available: true,
          studies: [],
        });
      });
    } finally {
      await repo.cleanup();
    }
  });

  it('serves sorted study index and individual study receipts, and fails closed on non-research receipts', async () => {
    const repo = await createTempRepo();
    const olderHash = '1111111111111111';
    const newerHash = '2222222222222222';
    try {
      await repo.writeJson(`artifacts/research_studies/cross_sectional_xgb_v1/${olderHash}.json`, {
        schema_version: '1.0',
        study_id: 'cross_sectional_xgb_v1',
        study_hash: olderHash,
        status: 'ready',
        blocked_reasons: [],
        hypothesis_name: 'Older XGB Study',
        market: 'us',
        generated_at_utc: '2026-10-20T10:00:00Z',
        overall_oos_net_return: 0.0123,
        overall_oos_sharpe_ratio: 0.45,
        rank_ic: 0.021,
        experiment_receipt: { as_of_cutoff: '2025-06-30' },
        research_only: true,
        trade_ready: false,
      });
      await repo.writeJson(`artifacts/research_studies/ashare_rdi_v1/${newerHash}.json`, {
        schema_version: '1.0',
        study_id: 'ashare_rdi_v1',
        study_hash: newerHash,
        status: 'blocked',
        blocked_reasons: ['blocked_event_pit_coverage'],
        hypothesis_name: 'Newer RDI Study',
        market: 'cn',
        generated_at_utc: '2026-10-27T11:06:06Z',
        experiment_receipt: { as_of_cutoff: '2026-09-04' },
        research_only: true,
        trade_ready: false,
      });

      await withBridgeServer(repo.root, async ({ base }) => {
        const indexRes = await fetch(`${base}/__local_research/studies/index.json`);
        expect(indexRes.status).toBe(200);
        expectSecurityHeaders(indexRes.headers);
        const indexBody = await indexRes.json();
        expect(indexBody.research_only).toBe(true);
        expect(indexBody.trade_ready).toBe(false);
        expect(indexBody.studies).toHaveLength(2);
        expect(indexBody.studies[0]).toMatchObject({
          study_id: 'ashare_rdi_v1',
          receipt_hash: newerHash,
          template_id: 'ashare_rdi_v1',
          market: 'cn',
          cutoff: '2026-09-04',
          verdict: 'blocked',
          relative_path: `artifacts/research_studies/ashare_rdi_v1/${newerHash}.json`,
        });
        expect(indexBody.studies[1]).toMatchObject({
          study_id: 'cross_sectional_xgb_v1',
          receipt_hash: olderHash,
          cutoff: '2025-06-30',
          verdict: 'ready',
          summary_metrics: {
            overall_oos_net_return: 0.0123,
            overall_oos_sharpe_ratio: 0.45,
            rank_ic: 0.021,
          },
        });

        const receiptRes = await fetch(`${base}/__local_research/studies/cross_sectional_xgb_v1/${olderHash}.json`);
        expect(receiptRes.status).toBe(200);
        expectSecurityHeaders(receiptRes.headers);
        const receiptBody = await receiptRes.json();
        expect(receiptBody.study_id).toBe('cross_sectional_xgb_v1');
        expect(receiptBody.research_only).toBe(true);
        expect(receiptBody.trade_ready).toBe(false);

        // Violate trade_ready=false, missing research_only, corrupt JSON, and identity mismatches:
        // direct fetches MUST fail closed (422), while studies/index.json MUST fault-isolate and
        // still serve only the valid receipts without leaking any invalid ones.
        const badHash = '3333333333333333';
        await repo.writeJson(`artifacts/research_studies/bad_study/${badHash}.json`, {
          study_id: 'bad_study',
          status: 'ready',
          research_only: true,
          trade_ready: true,
        });
        expect((await fetch(`${base}/__local_research/studies/bad_study/${badHash}.json`)).status).toBe(422);

        const missingFlagHash = '4444444444444444';
        await repo.writeJson(`artifacts/research_studies/missing_flag/${missingFlagHash}.json`, {
          study_id: 'missing_flag',
          status: 'ready',
          trade_ready: false,
        });
        expect((await fetch(`${base}/__local_research/studies/missing_flag/${missingFlagHash}.json`)).status).toBe(422);

        const corruptHash = '5555555555555555';
        await repo.writeRaw(`artifacts/research_studies/corrupt_study/${corruptHash}.json`, '{not-valid-json');
        expect((await fetch(`${base}/__local_research/studies/corrupt_study/${corruptHash}.json`)).status).toBe(422);

        const wrongIdHash = '6666666666666666';
        await repo.writeJson(`artifacts/research_studies/expected_study/${wrongIdHash}.json`, {
          study_id: 'different_study',
          study_hash: wrongIdHash,
          status: 'ready',
          research_only: true,
          trade_ready: false,
        });
        expect((await fetch(`${base}/__local_research/studies/expected_study/${wrongIdHash}.json`)).status).toBe(422);

        const wrongHash = '7777777777777777';
        await repo.writeJson(`artifacts/research_studies/hash_mismatch/${wrongHash}.json`, {
          study_id: 'hash_mismatch',
          study_hash: '8888888888888888',
          status: 'ready',
          research_only: true,
          trade_ready: false,
        });
        expect((await fetch(`${base}/__local_research/studies/hash_mismatch/${wrongHash}.json`)).status).toBe(422);

        const isolatedIndexRes = await fetch(`${base}/__local_research/studies/index.json`);
        expect(isolatedIndexRes.status).toBe(200);
        expectSecurityHeaders(isolatedIndexRes.headers);
        const isolatedIndex = await isolatedIndexRes.json();
        expect(isolatedIndex.studies.map(item => item.study_id)).toEqual([
          'ashare_rdi_v1',
          'cross_sectional_xgb_v1',
        ]);
      });
    } finally {
      await repo.cleanup();
    }
  });

  it('serves untruncated data-readiness summary and fails closed on boundary or SHA256 mismatch', async () => {
    const repo = await createTempRepo();
    try {
      await seedDataReadiness(repo);
      await withBridgeServer(repo.root, async ({ base }) => {
        const res = await fetch(`${base}/__local_research/data-readiness/summary.json`);
        expect(res.status).toBe(200);
        expectSecurityHeaders(res.headers);
        const body = await res.json();
        expect(body.research_only).toBe(true);
        expect(body.trade_ready).toBe(false);
        expect(body.components[0].missing_symbols).toEqual(['SBGSY']);
        expect(body.training_profiles[0].failed_gates).toEqual(['factors.qlib_alpha158.panel.us.v1']);
        expect(body.governed_source_receipt.sources[0].source_id).toBe('us_events');
      });

      // Tamper source receipt SHA256 mismatch -> 422.
      await seedDataReadiness(repo, { sourceSha: 'f'.repeat(64) });
      await withBridgeServer(repo.root, async ({ base }) => {
        const res = await fetch(`${base}/__local_research/data-readiness/summary.json`);
        expect(res.status).toBe(422);
      });

      // Malformed non-hex SHA256 -> 422 fail-closed (never silently bypassed).
      await seedDataReadiness(repo, { sourceSha: 'not-a-valid-sha256' });
      await withBridgeServer(repo.root, async ({ base }) => {
        const res = await fetch(`${base}/__local_research/data-readiness/summary.json`);
        expect(res.status).toBe(422);
      });

      // Missing governed-source-receipt entry in source_receipts -> 422 fail-closed.
      await seedDataReadiness(repo, {
        readiness: {
          schema_version: '1.1',
          bundle_id: 'a'.repeat(64),
          built_at: '2026-11-27T18:37:35+00:00',
          evidence_cutoff: '2026-11-27',
          research_only: true,
          trade_ready: false,
          source_receipts: [],
          summary: {
            component_count: 1,
            ready_component_count: 0,
            partial_component_count: 1,
            blocked_component_count: 0,
            ready_training_profiles: [],
            blocked_training_profiles: [],
          },
        },
      });
      await withBridgeServer(repo.root, async ({ base }) => {
        const res = await fetch(`${base}/__local_research/data-readiness/summary.json`);
        expect(res.status).toBe(422);
      });

      // Omitted source_receipts field entirely -> 422 fail-closed.
      await seedDataReadiness(repo, {
        readiness: {
          schema_version: '1.1',
          bundle_id: 'a'.repeat(64),
          built_at: '2026-11-27T18:37:35+00:00',
          evidence_cutoff: '2026-11-27',
          research_only: true,
          trade_ready: false,
          summary: {
            component_count: 1,
            ready_component_count: 0,
            partial_component_count: 1,
            blocked_component_count: 0,
            ready_training_profiles: [],
            blocked_training_profiles: [],
          },
        },
      });
      await withBridgeServer(repo.root, async ({ base }) => {
        const res = await fetch(`${base}/__local_research/data-readiness/summary.json`);
        expect(res.status).toBe(422);
      });

      // Violate trade_ready=false inside data-components.json -> 422.
      await seedDataReadiness(repo, {
        components: [
          {
            component_id: 'fundamentals.us_selected_equities_v2',
            research_only: true,
            trade_ready: true,
          },
        ],
      });
      await withBridgeServer(repo.root, async ({ base }) => {
        const res = await fetch(`${base}/__local_research/data-readiness/summary.json`);
        expect(res.status).toBe(422);
      });
    } finally {
      await repo.cleanup();
    }
  });

  it('rejects study receipts exceeding the 8 MB size cap', async () => {
    const repo = await createTempRepo();
    const bigHash = '5555555555555555';
    try {
      const padding = 'x'.repeat(8 * 1024 * 1024 + 1024);
      await repo.writeJson(`artifacts/research_studies/oversized_study/${bigHash}.json`, {
        study_id: 'oversized_study',
        status: 'ready',
        research_only: true,
        trade_ready: false,
        note: padding,
      });
      await withBridgeServer(repo.root, async ({ base }) => {
        const res = await fetch(`${base}/__local_research/studies/oversized_study/${bigHash}.json`);
        expect(res.status).toBe(422);
        const indexRes = await fetch(`${base}/__local_research/studies/index.json`);
        expect(indexRes.status).toBe(200);
        expect((await indexRes.json()).studies).toEqual([]);
      });
    } finally {
      await repo.cleanup();
    }
  });

  it('rejects Q-ledger with broken hash chain even when manifest SHA256 matches', async () => {
    const repo = await createTempRepo();
    const v2 = racetrackFirstSeasonFixture();
    const runnerId = 'us87_ew_pool_runner_v1';
    const ref = v2.manifest.local_evidence[runnerId];
    const brokenLine = JSON.stringify({
      cash_weight: 0.0,
      effective_session: '2026-09-01',
      event_hash: ref.tip_hash,
      event_id: 'b'.repeat(64),
      parent_hash: '1'.repeat(64), // non-zero genesis parent_hash!
      runner_id: runnerId,
      target_weights: { A: 1.0 },
    }) + '\n';
    v2.files[ref.path] = brokenLine;
    ref.size_bytes = Buffer.byteLength(brokenLine);
    ref.sha256 = sha256(brokenLine);
    ref.event_count = 1;
    try {
      await seedRacetrack(repo, v2);
      await withBridgeServer(repo.root, async ({ base }) => {
        const res = await fetch(
          `${base}/__local_research/racetrack/us/versions/${v2.manifest.release_id}/rebalance-history/${runnerId}.json`,
        );
        expect(res.status).toBe(422);
      });
    } finally {
      await repo.cleanup();
    }
  });

  it('serves SHA256-verified sanitized rebalance history and fails closed on tampered Q-ledger', async () => {
    const repo = await createTempRepo();
    const v2 = racetrackFirstSeasonFixture();
    const v1 = racetrackFixture('cn', 2);
    try {
      await seedRacetrack(repo, v2);
      await seedRacetrack(repo, v1);

      await withBridgeServer(repo.root, async ({ base }) => {
        const runnerId = 'us87_ew_pool_runner_v1';
        const sha = v2.manifest.release_id;
        const res = await fetch(
          `${base}/__local_research/racetrack/us/versions/${sha}/rebalance-history/${runnerId}.json`,
        );
        expect(res.status).toBe(200);
        expectSecurityHeaders(res.headers);
        const body = await res.json();
        expect(body).toEqual({
          schema_version: '1.0',
          market: 'us',
          version_sha: sha,
          runner_id: runnerId,
          rebalance_count: 2,
          snapshots: [
            { date: '2026-09-01', weights: { A: 0.5, B: 0.5 }, turnover: 1, cash_weight: 0 },
            { date: '2026-10-01', weights: { A: 0.5, B: 0.5 }, turnover: 0, cash_weight: 0 },
          ],
          research_only: true,
          trade_ready: false,
        });
        // Ensure no raw Q-ledger metadata leaked.
        expect(JSON.stringify(body)).not.toContain('event_hash');
        expect(JSON.stringify(body)).not.toContain('parent_hash');
        expect(JSON.stringify(body)).not.toContain('event_id');

        // Unknown runner -> 404.
        expect(
          (await fetch(`${base}/__local_research/racetrack/us/versions/${sha}/rebalance-history/unknown_runner.json`))
            .status,
        ).toBe(404);

        // V1 publication without Q-ledger -> 404.
        expect(
          (await fetch(
            `${base}/__local_research/racetrack/cn/versions/${v1.manifest.release_id}/rebalance-history/fixture_cn_01.json`,
          )).status,
        ).toBe(404);

        // Tamper Q-ledger bytes -> 422 fail-closed!
        const evidenceRef = v2.manifest.local_evidence[runnerId];
        await repo.writeRaw(`data/racetrack/projections/us/${evidenceRef.path}`, 'tampered-ledger\n');
        const tampered = await fetch(
          `${base}/__local_research/racetrack/us/versions/${sha}/rebalance-history/${runnerId}.json`,
        );
        expect(tampered.status).toBe(422);
      });
    } finally {
      await repo.cleanup();
    }
  });

  it('passes non-bridge requests to next() without interference', async () => {
    const handler = createLocalResearchBridgeHandler(REPO_ROOT);
    const res = await invokeHandlerMock(handler, {
      url: '/__racetrack/us/manifest.json',
      headers: { host: 'localhost:5173' },
      remoteAddress: '127.0.0.1',
    });
    expect(res.fellThrough).toBe(true);
  });

  it('reads real repository data-readiness and study receipts cleanly over loopback', async () => {
    await withBridgeServer(REPO_ROOT, async ({ base }) => {
      const readinessRes = await fetch(`${base}/__local_research/data-readiness/summary.json`);
      expect(readinessRes.status).toBe(200);
      expectSecurityHeaders(readinessRes.headers);
      const readiness = await readinessRes.json();
      expect(readiness.research_only).toBe(true);
      expect(readiness.trade_ready).toBe(false);
      expect(readiness.components.length).toBeGreaterThanOrEqual(6);
      expect(readiness.training_profiles.length).toBeGreaterThanOrEqual(4);

      const studiesRes = await fetch(`${base}/__local_research/studies/index.json`);
      expect(studiesRes.status).toBe(200);
      expectSecurityHeaders(studiesRes.headers);
      const studies = await studiesRes.json();
      expect(studies.research_only).toBe(true);
      expect(studies.trade_ready).toBe(false);
      expect(Array.isArray(studies.studies)).toBe(true);
    });
  });
});
