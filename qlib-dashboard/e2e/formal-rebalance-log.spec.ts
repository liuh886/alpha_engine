import { expect, test, type Page } from '@playwright/test';
import { installMembershipFixture } from './membership-fixture';

/**
 * The Today page must expose the latest retained formal rebalance per strategy
 * without pretending it is current operations. Expectations are derived from
 * the same served trades sections the browser reads, so a slow-cadence strategy
 * legitimately asserts its older date instead of hiding it.
 */

interface CatalogRecord {
  manifest_path?: string;
  model_version_id?: string;
}

interface TradeRow {
  date?: string;
  action?: string;
  instrument?: string;
  previous_weight?: number | null;
  target_weight?: number | null;
}

interface SecuritySymbol {
  symbol?: string;
  source_instruments?: string[];
}

interface SecurityCatalog {
  symbols?: SecuritySymbol[];
}

interface Expectation {
  modelVersionId: string;
  latestDate: string;
  market: string;
  linkedInstrument: string | null;
}

async function loadExpectations(page: Page): Promise<Expectation[]> {
  const catalogResponse = await page.request.get('/data/formal-model-runs/catalog.json');
  expect(catalogResponse.ok()).toBeTruthy();
  const catalog = await catalogResponse.json() as { records?: CatalogRecord[] };
  const expectations: Expectation[] = [];

  for (const record of catalog.records ?? []) {
    const base = '/data/formal-model-runs/' + String(record.manifest_path).replace(/manifest\.json$/, '');
    const manifestResponse = await page.request.get(base + 'manifest.json');
    expect(manifestResponse.ok()).toBeTruthy();
    const manifest = await manifestResponse.json() as { comparability_key?: { market?: string } };
    const market = String(manifest.comparability_key?.market ?? '');
    expect(['us', 'cn']).toContain(market);

    const tradesResponse = await page.request.get(base + 'trades.json');
    expect(tradesResponse.ok()).toBeTruthy();
    const trades = await tradesResponse.json() as TradeRow[] | { records?: TradeRow[] };
    const rows = Array.isArray(trades) ? trades : trades.records ?? [];
    const latestDate = rows.reduce((latest, row) => (String(row.date ?? '') > latest ? String(row.date) : latest), '');
    expect(latestDate).toMatch(/^\d{4}-\d{2}-\d{2}$/);

    const changed = rows
      .filter(row => row.date === latestDate && typeof row.previous_weight === 'number' && typeof row.target_weight === 'number')
      .map(row => ({
        instrument: String(row.instrument ?? ''),
        delta: Number(row.target_weight) - Number(row.previous_weight),
      }))
      .filter(row => row.instrument && Math.abs(row.delta) > 1e-9)
      .sort((left, right) => Math.abs(right.delta) - Math.abs(left.delta) || left.instrument.localeCompare(right.instrument))
      .slice(0, 5);

    const securityResponse = await page.request.get(`/data/market-evidence/${market}/catalog.json`);
    expect(securityResponse.ok()).toBeTruthy();
    const security = await securityResponse.json() as SecurityCatalog;
    const resolve = (instrument: string): string | null => {
      const entry = (security.symbols ?? []).find(candidate => (
        candidate.symbol === instrument || (candidate.source_instruments ?? []).includes(instrument)
      ));
      return entry?.symbol ? String(entry.symbol) : null;
    };
    const linkedInstrument = changed.map(row => resolve(row.instrument)).find(Boolean) ?? null;

    expectations.push({
      modelVersionId: String(record.model_version_id),
      latestDate,
      market,
      linkedInstrument,
    });
  }

  expect(expectations.length).toBeGreaterThan(0);
  return expectations;
}

test('Today page shows every strategy’s latest retained formal rebalance', async ({ page }) => {
  await installMembershipFixture(page, { loading: false, isPro: false, user: null });
  const expectations = await loadExpectations(page);

  await page.goto('/#/app');
  const section = page.getByRole('region', { name: 'Formal rebalance change log' });
  await expect(section).toBeVisible();
  await expect(section).toContainText('formal history, not current operations');
  await expect(section).not.toContainText('current holdings');

  for (const expectation of expectations) {
    const entry = page.getByTestId('formal-rebalance-entry-' + expectation.modelVersionId);
    await expect(entry, `${expectation.modelVersionId}: rebalance entry`).toBeVisible();
    await expect(
      page.getByTestId('formal-rebalance-date-' + expectation.modelVersionId),
      `${expectation.modelVersionId}: latest retained date`,
    ).toContainText(expectation.latestDate);

    if (expectation.linkedInstrument) {
      const href = `#/securities/${expectation.market}/${encodeURIComponent(expectation.linkedInstrument)}`
        + `?model=${encodeURIComponent(expectation.modelVersionId)}`;
      await expect(
        entry.locator(`a[href="${href}"]`),
        `${expectation.modelVersionId}: changed instrument links to ${expectation.linkedInstrument}`,
      ).toHaveCount(1);
    }
  }
});
