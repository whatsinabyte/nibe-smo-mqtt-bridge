import { test, expect } from '@playwright/test';
import * as fs from 'fs';
import * as path from 'path';
import { gotoLoggedIn, loginToHa } from './support/ha-login';
import {
  DEFAULT_BRIDGE_ENV,
  FAKE_SUPERVISOR_TOKEN,
  haNow,
  readRetained,
  recreateBridge,
  savedMenuDashboardMtime,
} from './support/stack';

/**
 * The card screenshots in docs/img/, taken from the real card in menus mode.
 *
 * Not a test: it skips unless DOCS_SHOTS is set, and writes into DOCS_IMG_DIR
 * (default: ../../docs/img). The mock controller serves a real S40 dump, so
 * the entities are real ones and nothing personal is in view. Run it with:
 *
 *   DOCS_SHOTS=1 DOCS_IMG_DIR=/some/dir ./run.sh -- tests/docs-screenshots.spec.ts
 *
 * then look at the pictures before copying them over the ones in docs/img/.
 */

const OUT = process.env.DOCS_IMG_DIR || path.join(__dirname, '..', '..', '..', 'docs', 'img');

test('card screenshots for the docs', async ({ page }) => {
  test.skip(!process.env.DOCS_SHOTS, 'only when DOCS_SHOTS is set');
  test.setTimeout(900_000);
  fs.mkdirSync(OUT, { recursive: true });
  const recreatedAt = haNow();
  try {
    await recreateBridge({
      BRIDGE_OPTIONS: './bridge/options-menus.json',
      BRIDGE_SUPERVISOR_TOKEN: FAKE_SUPERVISOR_TOKEN,
    });
    await expect
      .poll(() => savedMenuDashboardMtime() >= recreatedAt && readRetained('nibe/browser/menu_links') !== null, {
        timeout: 300_000,
      })
      .toBe(true);
    const links = JSON.parse(readRetained('nibe/browser/menu_links')!).links as Record<string, unknown[]>;
    console.log(
      'menu links for candidates:',
      JSON.stringify(Object.fromEntries(['4', '781', '2691', '849', '32341'].map((id) => [id, (links[id] || []).length]))),
    );

    await page.addInitScript(() =>
      localStorage.setItem('selectedTheme', JSON.stringify({ dark: true })),
    );
    await page.setViewportSize({ width: 1700, height: 1000 });
    await loginToHa(page);
    await gotoLoggedIn(page, '/nibe-bridge/entity-manager');
    const card = page.locator('nibe-entity-manager-card');
    await expect(card).toBeVisible({ timeout: 30_000 });
    await expect(card.locator('tbody tr[data-id]').first()).toBeVisible({ timeout: 60_000 });

    // Home Assistant's masonry layout gives the card one narrow column, which
    // shows the phone layout. Lift it out of the layout, full width, as in a
    // panel view.
    const lift = (height: string) =>
      card.evaluate((el, h) => {
        Object.assign(el.style, {
          display: 'block',
          position: 'fixed',
          left: '0',
          top: '0',
          width: '1600px',
          height: h,
          overflow: 'hidden',
          zIndex: '99999',
          background: 'var(--card-background-color, #1c1c1c)',
        });
        window.dispatchEvent(new Event('resize'));
      }, height);
    await lift('auto');
    await expect(card.locator('#entity-table-body')).toBeVisible();
    const shot = async (file: string, height: number) => {
      await page.waitForTimeout(600);
      await page.screenshot({
        path: path.join(OUT, file),
        clip: { x: 0, y: 0, width: 1600, height },
      });
    };

    // 1. The search, with the Menu buttons.
    await card.locator('#search-input').fill('degree');
    await expect(card.locator('#entity-table-body tr[data-id]')).toHaveCount(3, { timeout: 30_000 });
    const box = (await card.boundingBox())!;
    await shot('card-search.png', Math.floor(box.height));
    // Tall enough that the dimmed backdrop of a dialog fills the whole picture.
    await lift('1000px');

    // 2. A point that is in several menus, its list open.
    await card.locator('#entity-table-body button[data-action="menu"][data-id="781"]').click();
    await expect(card.locator('#menu-content a').first()).toBeVisible();
    await shot('card-menu-list.png', 700);
    await page.keyboard.press('Escape');
    await lift('1000px');

    // 3. The details of the outdoor temperature, with its "Found in" links.
    await card.locator('#search-input').fill('4');
    const row = card.locator('#entity-table-body tr[data-id="4"]');
    await expect(row).toBeVisible({ timeout: 30_000 });
    await row.locator('td').nth(3).click();
    await expect(card.locator('#details-modal .modal-content')).toBeVisible({ timeout: 10_000 });
    await card.locator('#search-input').evaluate((el) => (el as HTMLInputElement).blur());
    await lift('1000px');
    await shot('card-details.png', 893);
  } finally {
    await recreateBridge(DEFAULT_BRIDGE_ENV);
  }
});
