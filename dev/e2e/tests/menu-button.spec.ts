import { test, expect } from '@playwright/test';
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
 * The Entity Manager card's Menu button jumps to a point's menu on the Nibe
 * Menus dashboard.
 *
 * In menus mode the bridge publishes where each point is shown
 * (nibe/browser/menu_links). 32341 "Desired room temperature, zone 1" is in
 * two menus (1.1 and 1.3.4): its button offers the choice and a link opens
 * that menu's view. A point in one menu jumps straight there. Back in another
 * mode the retained links are cleared and the buttons are gone.
 *
 * On demand only. Run just this spec with:
 *   ./run.sh -- tests/menu-button.spec.ts
 */

const TWO_MENUS = 32341;

interface Links {
  slug: string;
  links: Record<string, { menu: string; title: string; path: string }[]>;
}

const retainedLinks = (): Links | null => {
  const raw = readRetained('nibe/browser/menu_links');
  return raw ? (JSON.parse(raw) as Links) : null;
};

test('the Menu button jumps to the point’s menu, and is gone outside menus mode', async ({
  page,
}) => {
  test.setTimeout(900_000);
  const recreatedAt = haNow();
  try {
    await recreateBridge({
      BRIDGE_OPTIONS: './bridge/options-menus.json',
      BRIDGE_SUPERVISOR_TOKEN: FAKE_SUPERVISOR_TOKEN,
    });
    await expect
      .poll(() => savedMenuDashboardMtime() >= recreatedAt && retainedLinks() !== null, {
        timeout: 300_000,
        message: 'no menu links were published in menus mode',
      })
      .toBe(true);

    const links = retainedLinks()!;
    expect(links.slug).toBe('nibe-menus');
    expect(links.links[String(TWO_MENUS)].map((l) => l.menu)).toEqual(['1.1', '1.3.4']);
    const [single] = Object.entries(links.links).filter(([id, m]) => m.length === 1 && Number(id) !== TWO_MENUS);

    await loginToHa(page);
    await gotoLoggedIn(page, '/nibe-bridge/entity-manager');
    const card = page.locator('nibe-entity-manager-card');
    await expect(card).toBeVisible({ timeout: 30_000 });
    const search = card.locator('#search-input');

    // Two menus: the button offers the choice, a link opens that menu.
    await search.fill(String(TWO_MENUS));
    const choose = card.locator(`#entity-table-body button[data-action="menu"][data-id="${TWO_MENUS}"]`);
    await expect(choose).toBeVisible({ timeout: 60_000 });
    await expect(choose).toContainText('▾');
    // The label fits its button, on the desktop table and on a phone card.
    const fits = (b: import('@playwright/test').Locator) =>
      b.evaluate((el: HTMLElement) => el.scrollWidth <= el.clientWidth);
    expect(await fits(choose), 'the Menu ▾ label overflows its table button').toBe(true);
    const desktop = page.viewportSize()!;
    await page.setViewportSize({ width: 390, height: 800 });
    const phone = card.locator(
      `#mobile-cards-container button[data-action="menu"][data-id="${TWO_MENUS}"]`
    );
    await expect(phone).toBeVisible({ timeout: 10_000 });
    expect(await fits(phone), 'the Menu ▾ label overflows its phone button').toBe(true);
    await page.setViewportSize(desktop);
    await choose.click();
    await expect(card.locator('#menu-content a')).toHaveCount(2);
    await card.locator('#menu-content a').first().click();
    await expect(page).toHaveURL(new RegExp(`/nibe-menus/${links.links[String(TWO_MENUS)][0].path}$`));
    await expect(page.locator('body')).toContainText('Desired room temperature, zone 1', {
      timeout: 30_000,
    });

    // One menu: straight there.
    await gotoLoggedIn(page, '/nibe-bridge/entity-manager');
    await expect(card).toBeVisible({ timeout: 30_000 });
    await search.fill(single[0]);
    const direct = card.locator(`#entity-table-body button[data-action="menu"][data-id="${single[0]}"]`);
    await expect(direct).toBeVisible({ timeout: 60_000 });
    await direct.click();
    await expect(page).toHaveURL(new RegExp(`/nibe-menus/${single[1][0].path}$`));
  } finally {
    await recreateBridge(DEFAULT_BRIDGE_ENV);
  }

  // Outside menus mode there is no dashboard: links cleared, buttons gone.
  await expect
    .poll(() => Object.keys(retainedLinks()?.links ?? { x: 1 }).length, {
      timeout: 120_000,
      message: 'the retained menu links were not cleared outside menus mode',
    })
    .toBe(0);
  await gotoLoggedIn(page, '/nibe-bridge/entity-manager');
  const card = page.locator('nibe-entity-manager-card');
  await expect(card).toBeVisible({ timeout: 30_000 });
  await expect(card.locator('tbody tr[data-id]').first()).toBeVisible({ timeout: 60_000 });
  await expect(card.locator('button[data-action="menu"]')).toHaveCount(0);
});
