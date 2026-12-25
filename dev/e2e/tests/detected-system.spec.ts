import { test, expect } from '@playwright/test';
import { FAKE_SUPERVISOR_TOKEN, haNow, readRetained, recreateBridge, savedMenuDashboardMtime, savedMenuDashboardText } from './support/stack';

/**
 * The Management device's "Detected System" sensor names the controller and
 * heat pump from the controller's own type codes (points 2527 and 2471), and
 * the Nibe Menus dashboard takes its family menus from them.
 *
 * The reference dump reads 40 (SMO S40) and 17 (S2125-12). Run on the default
 * stack, the sensor says so.
 *
 * The second test is the case a user reported: a controller that sends no
 * product name, so the bridge's Model reads "Nibe S-series". It used to hide
 * the air/water menus, menu 4.11.3 Fan de-icing among them. It needs a stack
 * whose mock sends an empty name:
 *
 *   MOCK_PRODUCT_NAME= ./stacks.sh up-one 4
 *   E2E_STACK=4 MOCK_PRODUCT_NAME= npx playwright test tests/detected-system.spec.ts
 *   ./stacks.sh down-one 4
 */

const STATE = 'homeassistant/sensor/nibe_detected_system/state';
const ATTRS = 'homeassistant/sensor/nibe_detected_system/attributes';
const CONFIG = 'homeassistant/sensor/nibe_detected_system/config';

async function sensorReads(expected: string): Promise<void> {
  await expect
    .poll(() => readRetained(STATE), { timeout: 120_000, intervals: [5_000], message: 'no Detected System state' })
    .toBe(expected);
  const attrs = JSON.parse(readRetained(ATTRS) ?? '{}');
  expect(attrs).toEqual({
    controller_type_code: 40,
    heat_pump_size: 12,
    heat_pump_type_code: 17,
    menu_family: 'air_water',
    recognised: true,
  });
}

test('the Detected System sensor names the controller and the heat pump', async () => {
  test.skip(process.env.MOCK_PRODUCT_NAME === '', 'this stack sends no product name');
  test.setTimeout(300_000);
  await recreateBridge({ BRIDGE_OPTIONS: './bridge/options.json', BRIDGE_SUPERVISOR_TOKEN: '' });
  await sensorReads('SMO S40 · S2125-12');
  const config = JSON.parse(readRetained(CONFIG) ?? '{}');
  expect(config.unique_id).toBe('nibe_detected_system');
  expect(config.entity_category).toBe('diagnostic');
});

test('a controller that sends no product name keeps its air/water menus', async () => {
  test.skip(process.env.MOCK_PRODUCT_NAME !== '', 'needs a stack whose mock sends an empty product name');
  test.setTimeout(600_000);
  const recreatedAt = haNow();
  await recreateBridge({
    BRIDGE_OPTIONS: './bridge/options-menus.json',
    BRIDGE_SUPERVISOR_TOKEN: FAKE_SUPERVISOR_TOKEN,
  });
  // The family comes from the heat pump's type code, not from the name.
  await sensorReads('SMO S40 · S2125-12');
  await expect
    .poll(
      () => (savedMenuDashboardMtime() >= recreatedAt ? savedMenuDashboardText() : ''),
      { timeout: 360_000, intervals: [10_000], message: 'the Menus dashboard was not saved' }
    )
    .toContain('Fan de-icing');
});
