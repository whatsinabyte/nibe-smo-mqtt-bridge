import { test, expect } from '@playwright/test';
import { execSync } from 'child_process';
import { readToken } from './support/ha-login';
import { enabledPoints, liveEntities, withoutValue } from './support/health';
import { BRIDGE_CONTAINER, haWs } from './support/stack';

/**
 * A controller that keeps going away and coming back leaves everything where
 * it was.
 *
 * controller-outage.spec.ts takes the controller away once, for long enough
 * to be an outage. A real one is often not that clean: a controller that is
 * rebooting, a wireless link that drops, a router that restarts. Each gap
 * is short, and every one passes through the paths for "unreachable" and for
 * "back" — marking entities unavailable, then available, withholding writes,
 * counting failed fetches. This takes it away six times, for less than the
 * absence grace each time, and then holds the bridge to: the same entities,
 * the same enabled set, no restart of the bridge, no entity removed or
 * left unavailable, and no notification that was not there before.
 */

const MOCK_API_CONTAINER = process.env.MOCK_API_CONTAINER || 'nibe-e2e-mock-api';
const CYCLES = 6;
const DOWN_MS = 25_000; // a couple of polls (15 s) at the harness's setting
const UP_MS = 20_000;
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

const bridgeStartedAt = () =>
  execSync(`docker inspect -f '{{.State.StartedAt}}' ${BRIDGE_CONTAINER}`, { encoding: 'utf-8' }).trim();

async function notificationIds(token: string): Promise<string[]> {
  const [resp] = await haWs(token, [{ type: 'persistent_notification/get' }]);
  return (resp.result ?? []).map((n: any) => n.notification_id).sort();
}

test('a controller that keeps going away and coming back leaves the entities as they were', async () => {
  test.setTimeout(600_000);
  const token = readToken();

  // Start from a settled, healthy bridge.
  const enabledBefore = [...enabledPoints()].sort((a, b) => a - b);
  let live = await liveEntities(token);
  await expect
    .poll(() => withoutValue(token, enabledBefore, live), { timeout: 120_000, message: 'precondition: not healthy' })
    .toEqual([]);
  const entitiesBefore = [...live.entries()].sort((a, b) => a[0] - b[0]);
  const notesBefore = await notificationIds(token);
  const startedBefore = bridgeStartedAt();

  try {
    for (let i = 0; i < CYCLES; i++) {
      execSync(`docker stop ${MOCK_API_CONTAINER}`, { stdio: 'ignore' });
      await sleep(DOWN_MS);
      execSync(`docker start ${MOCK_API_CONTAINER}`, { stdio: 'ignore' });
      await sleep(UP_MS);
    }
  } finally {
    execSync(`docker start ${MOCK_API_CONTAINER}`, { stdio: 'ignore' });
  }

  // Back: every entity has a value again.
  live = await liveEntities(token);
  await expect
    .poll(() => withoutValue(token, enabledBefore, live), {
      timeout: 120_000,
      message: 'entities without a value after the controller stayed back',
    })
    .toEqual([]);

  // Nothing was lost, added, or restarted.
  expect([...enabledPoints()].sort((a, b) => a - b), 'the enabled set changed').toEqual(enabledBefore);
  expect([...(await liveEntities(token)).entries()].sort((a, b) => a[0] - b[0]), 'the entities changed').toEqual(
    entitiesBefore
  );
  expect(bridgeStartedAt(), 'the bridge restarted').toBe(startedBefore);
  expect(await notificationIds(token), 'a notification appeared or went').toEqual(notesBefore);
});
