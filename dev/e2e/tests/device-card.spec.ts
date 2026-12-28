import { test, expect } from '@playwright/test';
import * as fs from 'fs';
import * as path from 'path';
import { loginToHa, gotoLoggedIn } from './support/ha-login';

/**
 * What Home Assistant's device page shows for the bridge's two devices.
 *
 * The data entities' device names the system the type codes name (unless the
 * API sent a product name of its own) and the firmware of the controller and
 * the heat pump's outdoor unit; the Management device shows the bridge's
 * version and hangs under the data entities' device. A unit test sees the
 * discovery configs; only the registry shows that Home Assistant accepted
 * them, `via_device` included, and that the entities' configs were published
 * again once the first poll had read the type codes.
 */

const CONFIG_YAML = path.join(__dirname, '..', '..', '..', 'config.yaml');
const bridgeVersion = (): string => {
  const match = fs.readFileSync(CONFIG_YAML, 'utf-8').match(/^version:\s*"([^"]+)"/m);
  if (!match) throw new Error('no version in config.yaml');
  return match[1];
};

interface RegistryDevice {
  id: string;
  name?: string;
  model?: string | null;
  manufacturer?: string | null;
  sw_version?: string | null;
  via_device_id?: string | null;
  serial_number?: string | null;
  identifiers?: Array<[string, string]>;
}

async function nibeDevices(page: import('@playwright/test').Page): Promise<RegistryDevice[]> {
  return page.evaluate(async () => {
    const root = document.querySelector('home-assistant') as any;
    const hass = root?.hass;
    if (!hass?.connection) throw new Error('hass connection not available on this page');
    const devices: RegistryDevice[] = await hass.connection.sendMessagePromise({
      type: 'config/device_registry/list',
    });
    return devices.filter((d) => (d.identifiers ?? []).some(([, id]) => /^nibe_/i.test(id ?? '')));
  });
}

const isManagement = (d: RegistryDevice) =>
  (d.identifiers ?? []).some(([, id]) => /_management$/.test(id));

test('the two devices show what the bridge knows about the system', async ({ page }) => {
  test.setTimeout(240_000);
  await loginToHa(page);
  await gotoLoggedIn(page, '/');

  // The entities' configs go out again once the first poll has read the type
  // codes, so wait for both devices to show it rather than reading the registry
  // once. Home Assistant keeps a device's last firmware line across a bridge
  // restart, so the data entities device alone is no sign the poll has happened:
  // the Management device's model is the one that only changes after it.
  await expect
    .poll(
      async () => {
        const all = await nibeDevices(page);
        const main = all.find((d) => !isManagement(d));
        const mgmt = all.find(isManagement);
        return `${main?.sw_version ?? ''} | ${mgmt?.model ?? ''}`;
      },
      { timeout: 120_000, intervals: [3_000], message: 'the devices never both showed the detected system' }
    )
    .toMatch(/^SMO S40 \d+\.\d+ · S2125-12 \d+\.\d+\.\d+ \| SMO S40( · S2125-12)?$/);

  const devices = await nibeDevices(page);
  const main = devices.find((d) => !isManagement(d))!;
  const management = devices.find(isManagement)!;
  expect(management, 'no Management device').toBeTruthy();

  expect(main.manufacturer).toBe('NIBE');
  expect(main.serial_number, 'the serial number is on the data entities device').toBeTruthy();
  // The API's own product name wins; without one it is the detected system.
  expect(main.model).toMatch(/^SMO S40( · S2125-12)?$/);

  expect(management.manufacturer).toBe('NIBE');
  expect(management.model).toMatch(/^SMO S40( · S2125-12)?$/);
  expect(management.sw_version, "the bridge's version").toBe(bridgeVersion());
  expect(management.via_device_id, 'the Management device hangs under the data entities device').toBe(
    main.id
  );
});
