import { test, expect } from '@playwright/test';
import { execSync } from 'child_process';
import { readToken } from './support/ha-login';
import { enabledPoints, liveEntities, withoutValue } from './support/health';
import { BRIDGE_CONTAINER, MQTT_CONTAINER, mockRawValue, readRetained, setMockValue } from './support/stack';
import { entityFor, haCall, haState } from './support/dynamic-scenarios';

/**
 * A broker that keeps going away and coming back leaves the bridge working.
 *
 * broker-state-loss.spec.ts covers one restart of the broker: the bridge
 * reconnects and puts its retained topics back. A broker that is restarting
 * in a loop, a Mosquitto add-on being updated, or a network that drops, gives
 * the bridge the same thing repeatedly, with entities going unavailable in
 * Home Assistant and its own retained state lost each time (this harness's
 * broker keeps nothing across a restart). After three of them the bridge
 * must still be the same process, with the same entities and enabled set,
 * every entity with a value, its retained state back — and a write from Home
 * Assistant must still get through to the controller.
 */

const CYCLES = 3;
const DOWN_MS = 20_000;
const UP_MS = 45_000;
const SCALED = 32341; // a °C setpoint, divisor 10
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

const bridgeStartedAt = () =>
  execSync(`docker inspect -f '{{.State.StartedAt}}' ${BRIDGE_CONTAINER}`, { encoding: 'utf-8' }).trim();

test('a broker that keeps going away leaves the bridge working', async () => {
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

  try {
    for (let i = 0; i < CYCLES; i++) {
      execSync(`docker stop ${MQTT_CONTAINER}`, { stdio: 'ignore' });
      await sleep(DOWN_MS);
      execSync(`docker start ${MQTT_CONTAINER}`, { stdio: 'ignore' });
      await sleep(UP_MS);
    }
  } finally {
    execSync(`docker start ${MQTT_CONTAINER}`, { stdio: 'ignore' });
  }

  // Its retained state is back, and Home Assistant sees everything again.
  await expect
    .poll(() => (readRetained('nibe/browser/enabled_state') ? enabledPoints().length : 0), {
      timeout: 120_000,
      message: 'the bridge never put its enabled list back on the broker',
    })
    .toBe(enabledBefore.length);
  live = await liveEntities(token);
  await expect
    .poll(() => withoutValue(token, enabledBefore, (live = live)), {
      timeout: 180_000,
      message: 'entities without a value after the broker stayed back',
    })
    .toEqual([]);
  expect([...enabledPoints()].sort((a, b) => a - b), 'the enabled set changed').toEqual(enabledBefore);
  expect([...(await liveEntities(token)).entries()].sort((a, b) => a[0] - b[0]), 'the entities changed').toEqual(
    entitiesBefore
  );
  expect(bridgeStartedAt(), 'the bridge restarted').toBe(startedBefore);

  // And it still writes.
  try {
    await setMockValue(SCALED, 210);
    await expect.poll(() => haState(token, entity), { timeout: 90_000 }).toBe('21');
    await haCall(token, 'number', 'set_value', { entity_id: entity, value: 22.5 });
    await expect
      .poll(() => mockRawValue(SCALED), { timeout: 90_000, message: 'a write after the outages never reached the controller' })
      .toBe(225);
  } finally {
    await setMockValue(SCALED, 210);
  }
});
