import { test, expect } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { loginToHa, gotoLoggedIn } from './support/ha-login';

/**
 * The Entity Manager card has no serious accessibility violation.
 *
 * axe-core scans the page and the card's part of it is kept (Home Assistant's
 * own chrome is not ours to fix) for what a keyboard or screen-reader user would hit: a
 * control without a name, a form field without a label, text that cannot be
 * read against its background. It runs on the table, and again with the
 * details modal open. Violations of "critical" and "serious" impact fail the
 * spec; the lesser ones are listed in the test's annotations so they can be
 * worked off without blocking anything.
 */

const BLOCKING = new Set(['critical', 'serious']);

test('the card has no critical or serious accessibility violation', async ({ page }) => {
  test.setTimeout(180_000);
  await loginToHa(page);
  await gotoLoggedIn(page, '/nibe-bridge/entity-manager');
  const card = page.locator('nibe-entity-manager-card');
  await expect(card).toBeVisible({ timeout: 30_000 });
  const rows = card.locator('tbody tr[data-id]');
  await expect(rows.first()).toBeVisible({ timeout: 60_000 });

  // Home Assistant's page holds the card deep in shadow roots, which a CSS
  // `include` cannot reach; axe reads through open shadow roots, so the whole
  // page is scanned and only the nodes inside the card are kept.
  //
  // Home Assistant can navigate the page once more after the card has shown
  // (it did, mid-scan, in a long run: "Execution context was destroyed"), which
  // takes axe's context with it. `ready` puts the page back in the state being
  // scanned, so a retry never scans a different one.
  const analyze = async (ready: () => Promise<void>) => {
    for (let attempt = 1; ; attempt++) {
      try {
        return await new AxeBuilder({ page }).analyze();
      } catch (e) {
        if (attempt >= 3 || !/Execution context was destroyed|navigation/i.test(String(e))) throw e;
        await page.waitForLoadState('load');
        await ready();
      }
    }
  };
  const scan = async (where: string, ready: () => Promise<void>) => {
    const result = await analyze(ready);
    const out: { where: string; impact: string; text: string }[] = [];
    for (const v of result.violations) {
      const ours = v.nodes.filter((n) => JSON.stringify(n.target).includes('nibe-entity-manager-card'));
      if (ours.length === 0) continue;
      // For contrast: which colour pairs, so the fix can be made at their source.
      const pairs = new Set<string>();
      if (v.id === 'color-contrast') {
        for (const n of ours) {
          const d: any = n.any[0]?.data;
          if (d) pairs.add(`${d.fgColor} on ${d.bgColor} = ${d.contrastRatio} (needs ${d.expectedContrastRatio})`);
        }
      }
      out.push({
        where,
        impact: v.impact ?? 'minor',
        text: `${v.id}: ${v.help} (${ours.length} element${ours.length === 1 ? '' : 's'}; first: ${JSON.stringify(ours[0].target).slice(-120)})${pairs.size ? ` [${[...pairs].slice(0, 8).join('; ')}]` : ''}`,
      });
    }
    return out;
  };

  const tableReady = async () => {
    await expect(card).toBeVisible({ timeout: 30_000 });
    await expect(rows.first()).toBeVisible({ timeout: 60_000 });
  };
  const modalReady = async () => {
    await tableReady();
    if (!(await card.locator('#details-modal').isVisible())) await rows.first().locator('td').nth(3).click();
    await expect(card.locator('#details-modal')).toBeVisible({ timeout: 10_000 });
  };

  const found = await scan('table', tableReady);
  await modalReady();
  found.push(...(await scan('details modal', modalReady)));

  for (const v of found.filter((f) => !BLOCKING.has(f.impact))) {
    test.info().annotations.push({ type: `a11y ${v.impact}`, description: `${v.where}: ${v.text}` });
  }
  const blocking = found.filter((f) => BLOCKING.has(f.impact)).map((f) => `[${f.impact}] ${f.where}: ${f.text}`);
  expect(blocking, 'accessibility violations in the card').toEqual([]);
});
