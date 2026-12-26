import { test, expect } from '@playwright/test';
import { loginToHa, gotoLoggedIn } from './support/ha-login';

/**
 * Using the Entity Manager card raises no error in the browser.
 *
 * The card's own tests run it against a stubbed `hass`, and the e2e specs
 * drive it for what they are about; neither reads the browser's console, so
 * an exception thrown in a handler (a null where a point has no unit, a
 * missing element on a narrow screen) would leave a card that looks
 * half-working with nothing to say why. This runs the usual round of
 * actions — search, filter, sort, open and close the details — at a desktop
 * and at a phone width, and fails on any uncaught error or console error
 * that comes from the card.
 *
 * Home Assistant logs plenty of its own to the console, so only what names
 * the card (its file, its element, or "nibe") counts.
 */

const FROM_THE_CARD = /nibe-entity-manager-card|entity-manager|nibe/i;

for (const [name, viewport] of [
  ['a desktop width', { width: 1400, height: 900 }],
  ['a phone width', { width: 390, height: 800 }],
] as const) {
  test(`the card raises no browser error at ${name}`, async ({ page }) => {
    test.setTimeout(180_000);
    const issues: string[] = [];
    page.on('pageerror', (e) => {
      if (FROM_THE_CARD.test(`${e.stack ?? ''} ${e.message}`)) issues.push(`uncaught: ${e.message}`);
    });
    page.on('console', (m) => {
      if (m.type() === 'error' && FROM_THE_CARD.test(`${m.location().url} ${m.text()}`)) {
        issues.push(`console: ${m.text().slice(0, 200)}`);
      }
    });

    await page.setViewportSize(viewport);
    await loginToHa(page);
    await gotoLoggedIn(page, '/nibe-bridge/entity-manager');
    const card = page.locator('nibe-entity-manager-card');
    await expect(card).toBeVisible({ timeout: 30_000 });
    const phone = viewport.width <= 600; // the card swaps its table for a list of cards
    const rows = phone ? card.locator('#mobile-cards-container .entity-card') : card.locator('tbody tr[data-id]');
    await expect(rows.first()).toBeVisible({ timeout: 60_000 });

    // Search, and back.
    const search = card.locator('#search-input');
    await search.fill('temperature');
    await expect(rows.first()).toBeVisible({ timeout: 10_000 });
    await search.fill('');
    await expect(rows.first()).toBeVisible({ timeout: 10_000 });

    // Every type in the filter, one after the other, then all.
    if (phone) {
      await card.evaluate((el: any) => el.shadowRoot.getElementById('mobile-filter-toggle')?.click());
    }
    const typeFilter = card.locator(phone ? '#mobile-type-filter' : '#type-filter');
    const types = await typeFilter.locator('option').evaluateAll((os) => os.map((o: any) => o.value));
    for (const type of types) {
      await typeFilter.selectOption(type);
      await page.waitForTimeout(150);
    }
    await typeFilter.selectOption(types[0] ?? '');

    // Sort by each column that can be (the phone sorts from its filter panel).
    for (const th of await card.locator('th[data-sort]').all()) {
      if (await th.isVisible()) await th.click();
    }

    // The details of the first row, open and closed.
    await (phone ? rows.first() : rows.first().locator('td').nth(3)).click();
    const details = card.locator('#details-modal');
    await expect(details).toBeVisible({ timeout: 10_000 });
    await details.locator('.modal-close').first().click();
    await expect(details).toBeHidden({ timeout: 10_000 });

    expect(issues, 'the card raised errors in the browser').toEqual([]);
  });
}
