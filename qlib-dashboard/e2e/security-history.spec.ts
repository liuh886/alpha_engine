import { expect, test } from '@playwright/test';

test('formal instrument link opens one chart-first price history with model markers and a retained ledger', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/#/strategies/qqqi_qqq_tqqq_v4_3');
  await page.getByRole('tab', { name: 'Trades', exact: true }).click();
  const link = page.getByRole('link', { name: 'View QQQ price and model events', exact: true }).first();
  await expect(link).toBeVisible();
  await link.click();
  await expect(page).toHaveURL(/#\/securities\/us\/QQQ/);
  await expect(page).toHaveTitle('Instrument Evidence — Alpha Engine');
  await expect(page.getByRole('heading', { name: 'QQQ', exact: true })).toBeVisible();

  const chart = page.getByTestId('security-history-chart');
  await expect(chart).toBeVisible();
  await expect(page.getByRole('region', { name: 'Price and model events' })).toBeVisible();
  await expect(page.getByTestId('security-lightweight-chart-container')).toHaveCount(1);
  await expect(page.getByText('TradingView Lightweight Charts™', { exact: false }).first()).toBeVisible();
  await expect(page.getByTestId('security-last-close')).toHaveText(/\d/);
  await expect(page.getByTestId('security-one-week-change')).toContainText('%');
  await expect(page.getByTestId('security-chart-baseline')).toContainText('Baseline: QQQ · governed US market index');
  await expect(page.getByTestId('security-chart-basis')).toContainText('Raw OHLC price candles');
  await expect(page.getByTestId('security-chart-basis')).toContainText('not split or dividend adjusted');

  // The chart engine selector is retired: exactly one chart, price mode by default.
  await expect(page.getByRole('button', { name: 'TradingView', exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Recharts Classic', exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Side-by-side POC', exact: true })).toHaveCount(0);
  const baselineControl = page.getByRole('button', { name: 'US baseline: No baseline', exact: true });
  await expect(baselineControl).toBeVisible();
  const disabledReason = page.getByTestId('security-baseline-disabled');
  await expect(disabledReason).toBeVisible();
  await expect(disabledReason).toContainText('QQQ is the governed US market baseline');
  await baselineControl.click();
  const selfOption = page.getByRole('option', { name: /QQQ/ });
  await expect(selfOption).toHaveAttribute('aria-disabled', 'true');
  await expect(selfOption).toContainText('comparing it with itself would add no information');
  await page.keyboard.press('Escape');
  await expect(page.getByTestId('security-lightweight-chart-container')).toHaveCount(1);

  // The marker list is the keyboard-accessible equivalent of the canvas markers.
  await expect(page.getByRole('list', { name: 'Event markers in range' })).toBeVisible();
  const marker = page.getByTestId('security-trade-marker').first();
  await expect(marker).toBeVisible();
  await marker.focus();
  await expect(marker).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(marker).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByTestId('security-selected-event')).toContainText('QQQR v4.3');
  await expect(page.getByTestId('security-selected-event')).toContainText('Weight');

  // Hiding the only bound model with events clears markers without recreating the chart.
  const toggle = page.getByRole('checkbox', { name: /QQQR v4\.3/ });
  await toggle.uncheck();
  await expect(chart).toHaveAttribute('data-marker-count', '0');
  await expect(page.getByTestId('security-trade-marker')).toHaveCount(0);
  await toggle.check();
  await expect(chart).not.toHaveAttribute('data-marker-count', '0');
  await expect(page.getByTestId('security-trade-marker').first()).toBeVisible();

  await page.getByRole('button', { name: '1M', exact: true }).click();
  await expect(page).toHaveURL(/[?&]range=1m/);
  await expect(page.getByRole('button', { name: '1M', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByTestId('security-visible-dates')).toContainText('observed sessions');
  await expect(page.getByTestId('security-lightweight-chart-container')).toHaveCount(1);
  await expect(page.locator('vite-error-overlay')).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)).toBe(false);

  await page.getByRole('checkbox', { name: 'Show complete ledger' }).check();
  await expect(page.getByText('Full retained ledger, including events outside price coverage.', { exact: false })).toBeVisible();
  expect(errors).toEqual([]);
});

test('governed indicators toggle on the security chart and VIX is available', async ({ page }, testInfo) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/#/securities/us/QQQ');
  await expect(page.getByRole('heading', { name: 'QQQ', exact: true })).toBeVisible();

  // Default: one governed SMA 20 line, browser-derived and disclosed.
  await expect(page.getByTestId('indicator-legend')).toContainText('SMA 20');
  await expect(page.getByTestId('indicator-disclosure')).toContainText('not a signal');
  await expect(page.getByTestId('security-lightweight-chart-container')).toHaveCount(1);

  const control = page.getByRole('button', { name: 'US indicators: 1 active', exact: true });
  await control.focus();
  await expect(control).toBeFocused();
  await page.keyboard.press('Enter');
  const group = page.getByRole('group', { name: 'US chart indicators' });
  await expect(group).toBeVisible();

  // Registry-driven picks, including the governed US VIX market indicator.
  await expect(group.getByText('SMA 200', { exact: true })).toBeVisible();
  await expect(group.getByText('MACD 12/26/9', { exact: true })).toBeVisible();
  await expect(group.getByText('Volume SMA 20', { exact: true })).toBeVisible();
  await expect(group.getByText('VIX SMA 20', { exact: true })).toBeVisible();

  // The VIX series is published, so the market option is selectable and no
  // unavailable disclosure is rendered. This asserts the real catalog, not a
  // stale "data is absent" assumption.
  const vixToggle = group.getByRole('button', { name: /^VIX SMA 20/ });
  await expect(vixToggle).toBeVisible();
  await expect(vixToggle).not.toContainText('Unavailable');
  await expect(page.getByTestId('indicator-vix-unavailable')).toHaveCount(0);
  await expect(vixToggle).toHaveAttribute('aria-pressed', 'false');
  await vixToggle.click();
  await expect(vixToggle).toHaveAttribute('aria-pressed', 'true');

  const rsiToggle = group.getByRole('button', { name: /^RSI 14/ });
  await expect(rsiToggle).toHaveAttribute('aria-pressed', 'false');
  await rsiToggle.click();
  await expect(rsiToggle).toHaveAttribute('aria-pressed', 'true');
  await page.keyboard.press('Escape');

  await expect(page.getByRole('button', { name: 'US indicators: 3 active', exact: true })).toBeVisible();
  await expect(page.getByTestId('indicator-legend')).toContainText('VIX SMA 20');
  await expect(page.getByTestId('indicator-legend')).toContainText('RSI 14');
  await expect(page.getByTestId('security-lightweight-chart-container')).toHaveCount(1);
  await expect(page.locator('vite-error-overlay')).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)).toBe(false);

  await page.getByTestId('security-lightweight-chart-container').scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath(`indicator-overlays-${testInfo.project.name}.png`), fullPage: false });

  await page.getByRole('button', { name: 'Use dark theme', exact: true }).click();
  await expect(page.locator('html')).toHaveClass(/dark/);
  await page.getByTestId('security-lightweight-chart-container').scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath(`indicator-overlays-dark-${testInfo.project.name}.png`), fullPage: false });
  expect(errors).toEqual([]);
});

test('an unpublished VIX series is disclosed without substituting a series', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/data/market-evidence/us/symbols/VIX.json', route => route.fulfill({ status: 404, body: 'not published' }));
  await page.goto('/#/securities/us/QQQ');
  await expect(page.getByRole('heading', { name: 'QQQ', exact: true })).toBeVisible();

  const note = page.getByTestId('indicator-vix-unavailable');
  await expect(note).toBeVisible();
  await expect(note).toContainText('VIX unavailable.');
  await expect(note).toContainText('no substitute series is shown', { ignoreCase: true });

  await page.getByRole('button', { name: /US indicators:/ }).click();
  const group = page.getByRole('group', { name: 'US chart indicators' });
  await expect(group.getByRole('button', { name: /^VIX Unavailable/ })).toBeVisible();
  await expect(page.getByTestId('indicator-legend')).not.toContainText('VIX');
  expect(errors).toEqual([]);
});

test('the shared baseline control indexes the instrument and the governed market index on exact common dates', async ({ page }, testInfo) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/#/securities/cn/002594');
  await expect(page.getByRole('heading', { name: 'BYD · 002594' })).toBeVisible();
  const chart = page.getByTestId('security-history-chart');
  await expect(chart).toBeVisible();
  await expect(page.getByTestId('security-lightweight-chart-container')).toHaveCount(1);

  const baselineControl = page.getByRole('button', { name: 'CN baseline: No baseline', exact: true });
  await expect(baselineControl).toBeVisible();
  await baselineControl.click();
  await page.getByRole('option', { name: /CSI 300/ }).click();
  await expect(page.getByRole('button', { name: 'CN baseline: CSI 300 (000300.SH)', exact: true })).toBeVisible();
  await expect(page.getByTestId('security-chart-baseline')).toContainText('CSI 300 (000300.SH)');
  await expect(page.getByTestId('security-chart-baseline')).toContainText('governed CN market index');
  await expect(page.getByTestId('security-chart-basis')).toContainText('Open-to-open price return');
  await expect(page.getByTestId('security-chart-basis')).toContainText(/indexed to 100 at \d{4}-\d{2}-\d{2} – \d{4}-\d{2}-\d{2}/);
  await expect(page.getByRole('list', { name: 'Chart series' })).toContainText('000300');
  await expect(page.getByRole('list', { name: 'Chart series' })).toContainText('not total return');
  await expect(page.getByTestId('security-lightweight-chart-container')).toHaveCount(1);
  await expect(page.getByTestId('security-chart-basis')).not.toContainText('raw OHLC');

  // Model identity survives the marker grouping and the shared legend.
  const modelKey = page.getByRole('list', { name: 'Model marker key' });
  await expect(modelKey).toBeVisible();
  await expect(modelKey.getByTestId('model-marker-swatch').first()).toBeVisible();
  await expect(page.getByRole('list', { name: 'Marker direction key' })).toContainText('Buy / increase');

  // Markers stay selectable in baseline mode, and a range change keeps the mode.
  const marker = page.getByTestId('security-trade-marker').first();
  await expect(marker).toBeVisible();
  await marker.focus();
  await page.keyboard.press('Enter');
  const detail = page.getByTestId('security-selected-event');
  await expect(detail).toBeVisible();
  await expect(detail).toContainText('Model');
  await expect(detail).toContainText('Weight');
  await expect(detail).toContainText('Historical ledger dates only');
  await page.screenshot({ path: testInfo.outputPath(`security-marker-detail-${testInfo.project.name}.png`), fullPage: false });

  await page.getByRole('button', { name: '3M', exact: true }).click();
  await expect(page).toHaveURL(/[?&]range=3m/);
  await expect(page.getByRole('button', { name: 'CN baseline: CSI 300 (000300.SH)', exact: true })).toBeVisible();
  await expect(page.getByTestId('security-history-chart')).toHaveAttribute('data-marker-count', /\d+/);
  await expect(page.getByTestId('security-chart-basis')).toContainText('Open-to-open price return');

  await page.getByRole('button', { name: 'Use dark theme', exact: true }).click();
  await expect(page.locator('html')).toHaveClass(/dark/);
  await page.screenshot({ path: testInfo.outputPath(`security-marker-detail-dark-${testInfo.project.name}.png`), fullPage: false });

  await expect(page.locator('vite-error-overlay')).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)).toBe(false);
  expect(errors).toEqual([]);
});

test('compare mode indexes any same-market entity on one exact common window', async ({ page }, testInfo) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/#/securities/us/QQQ');
  await expect(page.getByRole('heading', { name: 'QQQ', exact: true })).toBeVisible();

  // Enter compare through the keyboard-operable toggle.
  const toggle = page.getByTestId('security-compare-toggle');
  await toggle.focus();
  await expect(toggle).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(toggle).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByTestId('compare-scope')).toContainText('Same-market comparison only');
  await expect(page.getByTestId('security-chart-basis')).toContainText('exact common start');
  await expect(page.getByTestId('security-lightweight-chart-container')).toHaveCount(1);

  // Search and add a same-market instrument.
  const control = page.getByTestId('compare-control-trigger');
  await expect(control).toHaveAccessibleName(/US compare: 0 of 4 overlays/);
  await control.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByTestId('compare-search')).toBeFocused();
  await page.getByTestId('compare-search').fill('MSFT');
  const msft = page.getByTestId('compare-option-instrument:us:MSFT');
  await expect(msft).toBeVisible();
  await msft.click();
  const msftLegend = page.getByTestId('compare-legend-instrument:us:MSFT');
  await expect(msftLegend).toContainText('MSFT');
  await expect(page.getByTestId('compare-loading-instrument:us:MSFT')).toHaveCount(0);

  // Add a formal model NAV overlay from the same market.
  await page.getByTestId('compare-search').fill('QQQR');
  await page.getByTestId('compare-option-model:us:qqqi_qqq_tqqq_v4_3').click();
  const modelLegend = page.getByTestId('compare-legend-model:us:qqqi_qqq_tqqq_v4_3');
  await expect(modelLegend).toContainText('QQQR');
  await expect(page.getByTestId('compare-loading-model:us:qqqi_qqq_tqqq_v4_3')).toHaveCount(0);
  await page.keyboard.press('Escape');

  // One indexed axis and one global exact common start across every entity.
  await expect(page.getByTestId('security-chart-basis')).toContainText(
    /Indexed to 100 at the exact common start \d{4}-\d{2}-\d{2} – \d{4}-\d{2}-\d{2} · 3 series/,
  );
  await expect(page.getByTestId('security-lightweight-chart-container')).toHaveCount(1);
  await expect(page.locator('vite-error-overlay')).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)).toBe(false);

  await page.getByTestId('security-lightweight-chart-container').scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath(`entity-compare-${testInfo.project.name}.png`), fullPage: false });

  // The cap is four overlays and the extra options state it plainly. Reopen the
  // picker at the current scroll position so the portalled list stays in view.
  await page.keyboard.press('Escape');
  await control.scrollIntoViewIfNeeded();
  await control.click();
  await expect(page.getByTestId('compare-search')).toBeFocused();
  for (const symbol of ['AAPL', 'NVDA']) {
    await page.getByTestId('compare-search').fill(symbol);
    await page.getByTestId(`compare-option-instrument:us:${symbol}`).click();
  }
  await expect(page.getByTestId('compare-max-message')).toContainText('Compare is limited to 4 overlays');
  await page.getByTestId('compare-search').fill('');
  await expect(page.getByTestId('compare-option-instrument:us:ADP')).toHaveAttribute('aria-disabled', 'true');
  await page.keyboard.press('Escape');

  // Remove one entity; the survivors keep their identity and the chart stays mounted.
  await page.getByRole('button', { name: 'Remove MSFT from comparison' }).click();
  await expect(page.getByTestId('compare-legend-instrument:us:MSFT')).toHaveCount(0);
  await expect(page.getByTestId('compare-legend-model:us:qqqi_qqq_tqqq_v4_3')).toBeVisible();
  await expect(page.getByTestId('security-lightweight-chart-container')).toHaveCount(1);

  await page.getByRole('button', { name: 'Use dark theme', exact: true }).click();
  await expect(page.locator('html')).toHaveClass(/dark/);
  await page.getByTestId('security-lightweight-chart-container').scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath(`entity-compare-dark-${testInfo.project.name}.png`), fullPage: false });
  expect(errors).toEqual([]);
});

test('instrument detail states selected-pool standing and explicit absence', async ({ page }) => {
  const rankingRequests: string[] = [];
  page.on('request', request => {
    if (request.url().includes('/data/stock-rankings/')) rankingRequests.push(request.url());
  });
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));

  await page.goto('/#/securities/us/AAPL');
  await expect(page.getByTestId('entity-title')).toContainText('AAPL');
  const panel = page.getByTestId('security-pool-standing');
  await expect(panel).toBeVisible();
  await expect(panel.getByTestId('pool-standing-membership')).toHaveText('Selected pool candidate');
  await expect(panel.getByTestId('pool-formal-events')).toHaveText(/^\d+$/);
  await expect(panel.getByTestId('pool-rank-1m')).toHaveText(/^\d+ of \d+$/);
  await expect(panel.getByTestId('pool-percentile-1m')).toHaveText(/^\d+(st|nd|rd|th) percentile$/);
  await expect(panel.getByTestId('pool-ranking-cutoff')).toHaveText(/^\d{4}-\d{2}-\d{2}$/);
  await expect(panel.getByTestId('pool-standing-absent')).toHaveCount(0);

  await page.goto('/#/securities/us/QQQ');
  await expect(page.getByTestId('entity-title')).toContainText('QQQ');
  const benchmarkPanel = page.getByTestId('security-pool-standing');
  await expect(benchmarkPanel.getByTestId('pool-standing-membership')).toHaveText('Market benchmark');
  await expect(benchmarkPanel.getByText('Benchmark context, not a selected-pool candidate.')).toBeVisible();
  await expect(benchmarkPanel.getByTestId('pool-standing-absent')).toHaveText(
    /not in the published US selected-pool ranking/,
  );
  await expect(benchmarkPanel.getByTestId('pool-standing-absent')).toHaveText(/No rank or percentile is assigned/);
  await expect(benchmarkPanel.getByTestId('pool-rank-1m')).toHaveCount(0);

  // US instrument pages never read the CN ranking projection.
  expect(rankingRequests.length).toBeGreaterThan(0);
  expect(rankingRequests.every(url => url.endsWith('/data/stock-rankings/us.json'))).toBe(true);
  expect(errors).toEqual([]);
});

test('compare mode states the indexed-strength trade-off and offers an obvious exit', async ({ page }, testInfo) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/#/securities/us/QQQ');
  await expect(page.getByRole('heading', { name: 'QQQ', exact: true })).toBeVisible();

  const toggle = page.getByTestId('security-compare-toggle');
  await toggle.focus();
  await expect(toggle).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(toggle).toHaveAttribute('aria-pressed', 'true');

  const note = page.getByTestId('compare-scope');
  await expect(note).toBeVisible();
  await expect(note).toContainText('Compare shows indexed strength only');
  await expect(note).toContainText('Model buy/sell markers, price indicators and volume are hidden');
  await expect(note).toContainText('Same-market comparison only');

  const exit = page.getByTestId('compare-exit');
  await expect(exit).toHaveText('Exit compare to show markers and indicators');
  await exit.focus();
  await expect(exit).toBeFocused();

  await note.scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath(`compare-note-light-${testInfo.project.name}.png`), fullPage: false });
  await page.getByRole('button', { name: 'Use dark theme', exact: true }).click();
  await expect(page.locator('html')).toHaveClass(/dark/);
  await page.screenshot({ path: testInfo.outputPath(`compare-note-dark-${testInfo.project.name}.png`), fullPage: false });

  // The note's own exit restores price mode, markers and indicators.
  await exit.click();
  await expect(toggle).toHaveAttribute('aria-pressed', 'false');
  await expect(page.getByTestId('compare-scope')).toHaveCount(0);
  await expect(page.getByRole('list', { name: 'Marker direction key' })).toBeVisible();
  await expect(page.getByRole('button', { name: /US indicators:/ })).toBeVisible();
  await expect(page.getByTestId('security-chart-basis')).toContainText('Raw OHLC price candles');
  expect(errors).toEqual([]);
});
