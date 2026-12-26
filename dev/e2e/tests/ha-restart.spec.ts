import { test, expect } from '@playwright/test';
import { execSync } from 'child_process';
import { readToken } from './support/ha-login';
import { enabledPoints, liveEntities, withoutValue } from './support/health';
import {
  BRIDGE_CONTAINER,
  bridgeLogsSince,
  haWs,
  HA_CONTAINER,
  HA_URL,
  mockRawValue,
  setMockValue,
} from './support/stack';
import { entityFor, haCall, haState } from './support/dynamic-scenarios';

/**
 * Home Assistant restarting while the bridge keeps running leaves the bridge's
 * entities, and what the user did to them, as they were.
 *
 * Home Assistant restarts for every update and every configuration change.
 * The bridge does not: it holds the entities' retained configs on the broker
 * and republishes them when Home Assistant announces itself (its MQTT birth
 * message). What has to come out of that: the same entities with the same ids
 * (no "_2" duplicates), every one with a value again, a name the user gave an
 * entity still the user's, the bridge still the same process without an error
 * logged, and a write from Home Assistant still reaching the controller.
 *
 * controller-outage and broker-flapping cover the other two parties leaving;
 * this is the third.
 */

const SCALED = 32341; // a °C setpoint, divisor 10
const CUSTOM_NAME = 'E2E custom name';
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

const bridgeStartedAt = () =>
  execSync(`docker inspect -f '{{.State.StartedAt}}' ${BRIDGE_CONTAINER}`, { encoding: 'utf-8' }).trim();

async function waitForHaRunning(token: string): Promise<void> {
  await sleep(5000);
  const deadline = Date.now() + 240_000;
  while (Date.now() < deadline) {
    try {
      const resp = await fetch(`${HA_URL}/api/config`, { headers: { Authorization: `Bearer ${token}` } });
      if (resp.ok && (await resp.json()).state === 'RUNNING') return;
    } catch {
      // not accepting connections yet
    }
    await sleep(3000);
  }
  throw new Error('Home Assistant did not reach RUNNING within 240s of being restarted');
}

async function registryName(token: string, entityId: string): Promise<string | null | undefined> {
  const [resp] = await haWs(token, [{ type: 'config/entity_registry/list' }]);
  return (resp.result ?? []).find((e: any) => e.entity_id === entityId)?.name;
}

test('Home Assistant restarting leaves the entities, their names and the writes working', async () => {
  test.setTimeout(900_000);
  const token = readToken();
  const entity = await entityFor(token, SCALED);

  const enabledBefore = [...enabledPoints()].sort((a, b) => a - b);
  let live = await liveEntities(token);
  await expect
    .poll(() => withoutValue(token, enabledBefore, live), { timeout: 120_000, message: 'precondition: not healthy' })
    .toEqual([]);
  const entitiesBefore = [...live.entries()].sort((a, b) => a[0] - b[0]);
  const startedBefore = bridgeStartedAt();
  const since = new Date().toISOString();

  // The user's own name for one entity.
  const [renamed] = await haWs(token, [{ type: 'config/entity_registry/update', entity_id: entity, name: CUSTOM_NAME }]);
  expect(renamed.success, JSON.stringify(renamed)).toBe(true);

  try {
    execSync(`docker restart ${HA_CONTAINER}`, { stdio: 'ignore' });
    await waitForHaRunning(token);

    // Home Assistant's birth message makes the bridge publish again.
    await expect
      .poll(async () => (live = await liveEntities(token)).size, {
        timeout: 180_000,
        message: 'the entities did not come back after Home Assistant restarted',
      })
      .toBe(entitiesBefore.length);
    await expect
      .poll(() => withoutValue(token, enabledBefore, live), {
        timeout: 180_000,
        message: 'entities without a value after Home Assistant restarted',
      })
      .toEqual([]);

    expect([...(await liveEntities(token)).entries()].sort((a, b) => a[0] - b[0]), 'the entities changed').toEqual(
      entitiesBefore
    );
    expect(await registryName(token, entity), 'the name the user gave was lost').toBe(CUSTOM_NAME);
    expect([...enabledPoints()].sort((a, b) => a - b), 'the enabled set changed').toEqual(enabledBefore);
    expect(bridgeStartedAt(), 'the bridge restarted').toBe(startedBefore);
    const errors = bridgeLogsSince(since)
      .split('\n')
      .filter((l) => l.includes('[ERROR'));
    expect(errors.slice(0, 5), 'errors were logged around the restart').toEqual([]);

    // And it still writes.
    await setMockValue(SCALED, 210);
    await expect.poll(() => haState(token, entity), { timeout: 90_000 }).toBe('21');
    await haCall(token, 'number', 'set_value', { entity_id: entity, value: 22 });
    await expect
      .poll(() => mockRawValue(SCALED), { timeout: 90_000, message: 'a write after the restart never reached the controller' })
      .toBe(220);
  } finally {
    await haWs(token, [{ type: 'config/entity_registry/update', entity_id: entity, name: null }]).catch(() => undefined);
    await setMockValue(SCALED, 210);
  }
});
