import { test, expect } from '@playwright/test';
import { readToken } from './support/ha-login';
import { enabledPoints, liveEntities, withoutValue } from './support/health';
import {
  bridgeLogsSince,
  clearBridgeRetained,
  DEFAULT_BRIDGE_ENV,
  haWs,
  isBridgeTopic,
  recreateBridge,
  retainedTopics,
  stopBridge,
} from './support/stack';

/**
 * A bridge with no stored state starts into a complete, healthy set of
 * entities.
 *
 * Every other spec starts from a stack that already holds the bridge's
 * entities, and several prove what happens when something goes wrong with
 * them. None proves the plain first start: an install with nothing in the
 * broker and nothing in the add-on's own data. That is what every new user
 * runs first, and what a broker that lost its state runs again.
 *
 * The bridge's retained topics are cleared (its /data goes with recreating the
 * container), then it starts in the default `essential` mode. What the mode
 * enabled must then all exist in Home Assistant and have a value, with no
 * error logged on the way and no "started without device" notice.
 */

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));


test('a bridge with no stored state starts into a complete, healthy set of entities', async () => {
  test.setTimeout(480_000);
  const token = readToken();

  stopBridge();
  clearBridgeRetained();
  expect(retainedTopics(isBridgeTopic), 'precondition: the bridge still has retained topics').toEqual([]);

  const since = new Date().toISOString();
  await recreateBridge(DEFAULT_BRIDGE_ENV);

  // 1. The mode applied: a sensible number of points enabled, and the bridge
  // said so. The essential set is mostly the air/water outdoor unit's points
  // (EB101): on the ground-source S1155's data only 6 of its 31 exist, so that
  // pass sets E2E_MIN_ESSENTIAL_POINTS lower.
  const minEnabled = Number(process.env.E2E_MIN_ESSENTIAL_POINTS || 20);
  await expect
    .poll(() => enabledPoints().length, {
      timeout: 60_000,
      message: 'the default mode enabled no points on a first start',
    })
    .toBeGreaterThanOrEqual(minEnabled);
  const enabled = enabledPoints();

  // 2. Every enabled point has an entity in Home Assistant.
  let live = new Map<number, string>();
  await expect
    .poll(
      async () => {
        live = await liveEntities(token);
        return enabled.filter((p) => !live.has(p)).sort((a, b) => a - b);
      },
      { timeout: 150_000, message: 'enabled points without an entity in Home Assistant' }
    )
    .toEqual([]);

  // 3. Each of them has a value: none left unavailable once the first poll
  // has run, except a point the controller itself reports as not available.
  await expect
    .poll(() => withoutValue(token, enabled, live), {
      timeout: 120_000,
      message: 'entities with no value after the first poll',
    })
    .toEqual([]);

  // 4. Nothing went wrong on the way.
  const log = bridgeLogsSince(since);
  const errors = log.split('\n').filter((l) => l.includes('[ERROR'));
  expect(errors, 'the first start logged errors').toEqual([]);
  const [notes] = await haWs(token, [{ type: 'persistent_notification/get' }]);
  const ids: string[] = (notes.result ?? []).map((n: any) => n.notification_id);
  expect(ids, 'a first start with the controller up said it started without it').not.toContain(
    'nibe_discovery_incomplete'
  );

  // Let the stack settle before the next spec looks at it.
  await sleep(2000);
});
