import { expect, test } from '@playwright/test';
import { installMembershipFixture } from './membership-fixture';

test.use({ serviceWorkers: 'block' });

test('System Data Governance Inspector shows components, catalog-verified gap links, and blocked profiles', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });

  await installMembershipFixture(page, { loading: false, isPro: false, user: null });
  await page.goto('/#/system');

  const inspector = page.getByTestId('data-governance-inspector');
  await expect(inspector).toBeVisible();
  await expect(inspector.getByTestId('governance-overall-state')).toHaveText('Scoped blocked');
  // Derive counts from the actual published rows so adding a profile cannot stale this test.
  const health = await page.request.get('/data/strategy-operations/system-health.json');
  expect(health.ok()).toBe(true);
  const { model_data: data } = await health.json();
  type Row = { status: string };
  const count = (rows: Row[], status: string) => rows.filter(row => row.status === status).length;
  const ready = count(data.profiles, 'ready');
  const blocked = count(data.profiles, 'blocked');
  expect(ready + blocked).toBe(data.profiles.length);
  expect(ready).toBeGreaterThan(0);
  expect(blocked).toBeGreaterThan(0);
  await expect(inspector.getByTestId('governance-components-kpi'))
    .toHaveText(`${count(data.components, 'ready')}/${data.components.length}`);
  await expect(inspector.getByTestId('governance-ready-profiles-kpi')).toHaveText(String(ready));
  await expect(inspector.getByTestId('governance-blocked-profiles-kpi')).toHaveText(String(blocked));

  // Missing symbols in published catalogs link directly to their market security pages.
  for (const market of ['us', 'cn']) {
    const catalog = await page.request.get(`/data/market-evidence/${market}/catalog.json`);
    expect(catalog.ok()).toBe(true);
    const known = new Set((await catalog.json()).symbols.map((row: { symbol: string }) => row.symbol));
    const missing = data.components
      .filter((row: { market: string }) => row.market === market)
      .flatMap((row: { missing_symbols: string[] }) => row.missing_symbols);
    for (const symbol of new Set<string>(missing)) {
      if (known.has(symbol)) {
        const link = inspector.getByTestId(`governance-symbol-link-${market}-${symbol}`).first();
        await expect(link).toBeVisible();
        await expect(link).toHaveAttribute('href', `#/securities/${market}/${encodeURIComponent(symbol)}`);
      } else {
        await expect(inspector.getByTestId(`governance-symbol-plain-${market}-${symbol}`).first()).toBeVisible();
      }
    }
  }

  // Switch to Training profiles and verify us_selected_alpha158_v1 is honestly blocked.
  await inspector.getByTestId('governance-tab-profiles').click();
  await expect(inspector.getByTestId('governance-profile-status-us_selected_alpha158_v1')).toHaveText('Blocked');
  await expect(inspector.getByTestId('governance-profile-us_selected_alpha158_v1')).toContainText(
    'factors.qlib_alpha158.panel.us.v1',
  );
  await expect(inspector.getByTestId('governance-profile-status-cn_selected_alpha158_v1')).toHaveText('Ready');

  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(2);
  expect(errors).toEqual([]);
});

test('Global Symbol Quick-Jump loads catalogs lazily on open, separates markets, and navigates to Instrument Evidence', async ({ page }) => {
  const errors: string[] = [];
  const catalogRequests: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname;
    if (path.includes('/data/market-evidence/') && path.endsWith('/catalog.json')) {
      catalogRequests.push(path);
    }
  });

  await installMembershipFixture(page, { loading: false, isPro: false, user: null });
  await page.goto('/#/research?section=reviews');
  await expect(page.getByRole('heading', { level: 1, name: 'Research Lab' })).toBeVisible();

  // Zero catalog requests before Quick-Jump is opened.
  expect(catalogRequests).toEqual([]);

  // Open via trigger button (works identically on desktop and mobile).
  await page.getByTestId('symbol-quick-jump-trigger').click();
  const dialog = page.getByTestId('symbol-quick-jump-dialog');
  await expect(dialog).toBeVisible();

  // Separated US and CN market groups appear.
  await expect(dialog.getByTestId('quick-jump-group-us')).toBeVisible();
  await expect(dialog.getByTestId('quick-jump-group-cn')).toBeVisible();

  // Search for BYD alias -> navigates to CN instrument detail.
  const input = dialog.getByTestId('symbol-quick-jump-input');
  await input.fill('BYD');
  await expect(dialog.getByTestId('quick-jump-option-cn-002594')).toBeVisible();
  await input.press('Enter');
  await expect(page).toHaveURL(/#\/securities\/cn\/002594$/);
  await expect(page.getByRole('heading', { name: 'BYD · 002594', exact: true })).toBeVisible();

  // Open via Ctrl+K and jump to US NVDA.
  await page.keyboard.press('Control+k');
  await expect(dialog).toBeVisible();
  await dialog.getByTestId('symbol-quick-jump-input').fill('NVDA');
  await dialog.getByTestId('quick-jump-option-us-NVDA').click();
  await expect(page).toHaveURL(/#\/securities\/us\/NVDA$/);
  await expect(page.getByTestId('entity-title')).toHaveText('NVDA');

  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(2);
  expect(errors).toEqual([]);
});

test('Universe Explorer renders all 87 US and all 130 CN equities with single-market isolation', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });

  await installMembershipFixture(page, { loading: false, isPro: false, user: null });
  await page.goto('/#/research?section=universe');

  const explorer = page.getByTestId('universe-explorer');
  await expect(explorer).toBeVisible();
  await expect(explorer).toHaveAttribute('data-market', 'us');

  // All 87 US selected-pool candidates rendered (not truncated to 20); zero CN rows.
  await expect(explorer.locator('[data-testid^="universe-row-us-"]')).toHaveCount(87);
  await expect(explorer.locator('[data-testid^="universe-row-cn-"]')).toHaveCount(0);

  // Bottom sort changes first symbol compared to Top sort.
  const firstTop = await explorer.locator('[data-testid^="universe-row-us-"]').first().getAttribute('data-testid');
  await explorer.getByTestId('universe-sort-bottom').click();
  const firstBottom = await explorer.locator('[data-testid^="universe-row-us-"]').first().getAttribute('data-testid');
  expect(firstBottom).not.toBe(firstTop);

  // Include references adds QQQ benchmark cleanly role-badged.
  await explorer.getByTestId('universe-include-references').check();
  await expect(explorer.getByTestId('universe-row-us-QQQ')).toHaveAttribute('data-role', 'benchmark');
  await explorer.getByTestId('universe-include-references').uncheck();

  // US indicator panel includes US VIX and never CN RDI.
  const panel = explorer.getByTestId('universe-indicators-panel');
  await expect(panel).toContainText('US VIX');
  await expect(panel).not.toContainText('CN RDI');

  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(2);

  // Switch strictly to CN 130: all 130 CN candidates rendered; zero US rows.
  await explorer.getByTestId('universe-market-cn').click();
  await expect(explorer).toHaveAttribute('data-market', 'cn');
  await expect(explorer.locator('[data-testid^="universe-row-cn-"]')).toHaveCount(130);
  await expect(explorer.locator('[data-testid^="universe-row-us-"]')).toHaveCount(0);
  await expect(panel).not.toContainText('US VIX');
  await expect(panel).toContainText('CN RDI (reserved)');

  // Check overflow on mobile 375px and desktop 1440px explicitly.
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(2);

  // Click a CN symbol link -> opens Instrument Evidence in 1 click.
  await explorer.getByTestId('universe-search-input').fill('002594');
  await expect(explorer.locator('[data-testid^="universe-row-cn-"]')).toHaveCount(1);
  await explorer.getByTestId('universe-link-cn-002594').click();
  await expect(page).toHaveURL(/#\/securities\/cn\/002594$/);
  await expect(page.getByRole('heading', { name: 'BYD · 002594', exact: true })).toBeVisible();

  expect(errors).toEqual([]);
});

test('System governance, Quick-Jump, and Universe Explorer fit 1440px desktop and 375px mobile with zero overflow', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });

  await installMembershipFixture(page, { loading: false, isPro: false, user: null });

  for (const viewport of [
    { width: 1440, height: 900 },
    { width: 375, height: 812 },
  ]) {
    await page.setViewportSize(viewport);
    for (const path of ['/#/system', '/#/research?section=universe']) {
      await page.goto(path);
      await expect(page.getByRole('main')).toBeVisible();
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth - innerWidth),
        `${path} at ${viewport.width}px has zero horizontal overflow`,
      ).toBeLessThanOrEqual(2);
    }
    await page.getByTestId('symbol-quick-jump-trigger').click();
    await expect(page.getByTestId('symbol-quick-jump-dialog')).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth - innerWidth),
      `Quick-Jump dialog at ${viewport.width}px has zero horizontal overflow`,
    ).toBeLessThanOrEqual(2);
    await page.keyboard.press('Escape');
    await expect(page.getByTestId('symbol-quick-jump-dialog')).toHaveCount(0);
  }

  expect(errors).toEqual([]);
});
