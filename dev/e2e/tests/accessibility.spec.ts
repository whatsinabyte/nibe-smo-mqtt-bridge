import { test, expect } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { loginToHa, gotoLoggedIn } from './support/ha-login';

/**
 * The Entity Manager card has no serious accessibility violation.
 *
 * axe-core scans the card (and only the card: Home Assistant's own chrome is
 * not ours to fix) for what a keyboard or screen-reader user would hit: a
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

  const scan = async (where: string) => {
    const result = await new AxeBuilder({ page }).include('nibe-entity-manager-card').analyze();
    return result.violations.map((v) => ({
      where,
      impact: v.impact ?? 'minor',
      text: `${v.id}: ${v.help} (${v.nodes.length} element${v.nodes.length === 1 ? '' : 's'}; first: ${v.nodes[0]?.target.join(' ').slice(0, 120)})`,
    }));
  };

  const found = await scan('table');
  await rows.first().locator('td').nth(3).click();
  await expect(card.locator('#details-modal')).toBeVisible({ timeout: 10_000 });
  found.push(...(await scan('details modal')));

  for (const v of found.filter((f) => !BLOCKING.has(f.impact))) {
    test.info().annotations.push({ type: `a11y ${v.impact}`, description: `${v.where}: ${v.text}` });
  }
  const blocking = found.filter((f) => BLOCKING.has(f.impact)).map((f) => `[${f.impact}] ${f.where}: ${f.text}`);
  expect(blocking, 'accessibility violations in the card').toEqual([]);
});
