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
  savedMenuDashboardText,
} from './support/stack';

/**
 * The screenshots in docs/img/, each in the dark and the light theme
 * (card-search-dark.png, card-search-light.png, ...): the card, taken in menus mode,
 * and three Home Assistant pages (the Management device, the attributes of a
 * select, a menu of the Nibe Menus dashboard).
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
      BRIDGE_OPTIONS: './bridge/options-menus-en.json',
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

    for (const theme of ['dark', 'light'] as const) {
      // The session stays logged in between the themes; the init script added
      // last wins, so the light pass overrides the dark one on the next load.
      await page.addInitScript(
        (dark) => localStorage.setItem('selectedTheme', JSON.stringify({ dark })),
        theme === 'dark',
      );
      await page.setViewportSize({ width: 1700, height: 1000 });
      if (theme === 'dark') await loginToHa(page);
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
            background:
              getComputedStyle(el.shadowRoot!.querySelector('.container')!).backgroundColor,
          });
          window.dispatchEvent(new Event('resize'));
        }, height);
      await lift('auto');
      await expect(card.locator('#entity-table-body')).toBeVisible();
      const shot = async (file: string, height: number) => {
        await page.waitForTimeout(600);
        // A picture of the Home Assistant loading screen (the page reloaded
        // under us) must fail the run, not end up in docs/img.
        const lifted = () => card.evaluate((el) => el.style.position === 'fixed');
        expect(await lifted(), `the card was lifted before ${file}`).toBe(true);
        await page.screenshot({
          path: path.join(OUT, file),
          clip: { x: 0, y: 0, width: 1600, height },
        });
        expect(await lifted(), `the card was still lifted after ${file}`).toBe(true);
      };

      // 1. The search, with the Menu buttons.
      await card.locator('#search-input').fill('degree');
      await expect(card.locator('#entity-table-body tr[data-id]')).toHaveCount(3, { timeout: 30_000 });
      const box = (await card.boundingBox())!;
      await shot(`card-search-${theme}.png`, Math.floor(box.height));
      // Tall enough that the dimmed backdrop of a dialog fills the whole picture.
      await lift('1000px');

      // 2. A point that is in several menus, its list open.
      await card.locator('#entity-table-body button[data-action="menu"][data-id="781"]').click();
      await expect(card.locator('#menu-content a').first()).toBeVisible();
      await shot(`card-menu-list-${theme}.png`, 700);
      await card.locator('#close-menu').click();
      await expect(card.locator('#menu-modal.show')).toHaveCount(0);
      await lift('1000px');

      // 3. The details of the outdoor temperature, with its "Found in" links.
      // In the light pass the card element has been seen to be replaced right
      // after the dialog opened (no page navigation, but the lifted style is
      // gone), so a lost lift starts this step over on a freshly loaded panel.
      for (let attempt = 1; ; attempt++) {
        try {
          await card.locator('#search-input').fill('4');
          const row = card.locator('#entity-table-body tr[data-id="4"]');
          await expect(row).toBeVisible({ timeout: 30_000 });
          await row.locator('td').nth(3).click();
          await expect(card.locator('#details-modal .modal-content')).toBeVisible({ timeout: 10_000 });
          await card.locator('#search-input').evaluate((el) => (el as HTMLInputElement).blur());
          await lift('1000px');
          await shot(`card-details-${theme}.png`, 893);
          break;
        } catch (e) {
          if (attempt >= 3) throw e;
          console.log(`[${theme}] details shot attempt ${attempt} failed: ${String(e).split('\n')[0]}`);
          await gotoLoggedIn(page, '/nibe-bridge/entity-manager');
          await expect(card.locator('tbody tr[data-id]').first()).toBeVisible({ timeout: 60_000 });
          await lift('auto');
          await lift('1000px');
        }
      }
    }

    // The three Home Assistant pages (not the card): the Management device,
    // a select's attributes in its more-info dialog, and a menu on the Nibe
    // Menus dashboard. A page of its own per theme, in the logged-in context.
    const views = (JSON.parse(savedMenuDashboardText()).data.config.views || []) as Array<{
      title?: string;
      path?: string;
    }>;
    const viewIndex = views.findIndex((v) => /4\.2\s*[–-]?\s*Plus functions/.test(v.title || ''));
    expect(viewIndex, 'no "4.2 Plus functions" view on the saved Nibe Menus dashboard').toBeGreaterThanOrEqual(0);
    const menuUrl = `/nibe-menus/${views[viewIndex].path ?? viewIndex}`;

    for (const theme of ['dark', 'light'] as const) {
      const themed = async (width: number, height: number) => {
        const p = await page.context().newPage();
        await p.addInitScript(
          (dark) => {
            localStorage.setItem('selectedTheme', JSON.stringify({ dark }));
            localStorage.setItem('dockedSidebar', JSON.stringify('always_hidden'));
          },
          theme === 'dark',
        );
        await p.setViewportSize({ width, height });
        return p;
      };

      // 4. The Management device page.
      let p = await themed(1600, 1150);
      await gotoLoggedIn(p, '/config/devices/dashboard');
      const deviceId = await p.evaluate(async () => {
        const hass = (document.querySelector('home-assistant') as any).hass;
        const devices: Array<{ id: string; identifiers?: Array<[string, string]> }> =
          await hass.connection.sendMessagePromise({ type: 'config/device_registry/list' });
        return devices.find((d) => (d.identifiers ?? []).some(([, id]) => /^nibe_.*_management$/i.test(id)))?.id;
      });
      expect(deviceId, 'the Management device is not in the registry').toBeTruthy();
      await gotoLoggedIn(p, `/config/devices/device/${deviceId}`);
      await expect(p.getByText('Detected System').first()).toBeVisible({ timeout: 60_000 });
      await p.waitForTimeout(3000);
      await p.screenshot({ path: path.join(OUT, `management-device-${theme}.png`) });
      await p.close();

      // 5. The attributes of a select, in its more-info dialog over a menu.
      p = await themed(1600, 868);
      await gotoLoggedIn(p, menuUrl);
      await expect(p.getByText('Menu 4.2').first()).toBeVisible({ timeout: 60_000 });
      const selectId = await p.evaluate(() => {
        const hass = (document.querySelector('home-assistant') as any).hass;
        const isPoint = (a: Record<string, unknown>) =>
          Object.entries(a).some(([k, v]) => /point.?id/i.test(k) && Number(v) === 4796);
        return Object.keys(hass.states).find(
          (id) => id.startsWith('select.') && isPoint(hass.states[id].attributes),
        );
      });
      expect(selectId, 'no select entity for point 4796').toBeTruthy();
      await p.evaluate((entityId) => {
        document
          .querySelector('home-assistant')!
          .dispatchEvent(
            new CustomEvent('hass-more-info', { detail: { entityId, view: 'details' }, bubbles: true, composed: true }),
          );
      }, selectId);
      await expect(p.getByText('Default status').first()).toBeVisible({ timeout: 30_000 });
      await p.waitForTimeout(1000);
      await p.screenshot({ path: path.join(OUT, `entity-attributes-${theme}.png`) });
      await p.close();

      // 6. A menu on the Nibe Menus dashboard, cropped below the toolbar.
      p = await themed(950, 865);
      await gotoLoggedIn(p, menuUrl);
      await expect(p.getByText('Menu 4.2 – Plus functions').first()).toBeVisible({ timeout: 60_000 });
      await p.waitForTimeout(3000);
      await p.screenshot({
        path: path.join(OUT, `menus-plus-functions-${theme}.png`),
        clip: { x: 0, y: 56, width: 950, height: 809 },
      });
      await p.close();
    }
  } finally {
    await recreateBridge(DEFAULT_BRIDGE_ENV);
  }
});
