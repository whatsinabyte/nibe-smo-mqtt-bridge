import { test, expect } from '@playwright/test';
import { readToken } from './support/ha-login';
import { bridgeLogsSince, mockRawValue, readRetained, setMockValue } from './support/stack';
import { entityFor, haCall, haState, mqttPublish, waitForLog } from './support/dynamic-scenarios';

/**
 * A write from Home Assistant reaches the controller in the controller's own
 * units, and a write that cannot be right never reaches it.
 *
 * switch-write.spec.ts and translation.spec.ts cover the switch and select
 * paths. These cover the number path, which has two things the others do not:
 * a scale (a divisor, so 21.5 in Home Assistant is 215 in the register) and a
 * declared range. The command topic is open to any MQTT client, not just
 * Home Assistant (which checks the range itself), so the bridge checks again.
 *
 * - 32341 "Desired room temperature for zone 1": divisor 10, a °C setpoint.
 * - 5025 "Cooling curve climate system 1": divisor 1, range 0–9.
 */

const SCALED = 32341;
const RANGED = 5025;
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

const wasEnabled = (point: number) =>
  (JSON.parse(readRetained('nibe/browser/enabled_state') ?? '{}').enabled_points ?? []).includes(point);

test('a decimal number written from Home Assistant arrives scaled and the entity settles on it', async () => {
  test.setTimeout(240_000);
  const token = readToken();
  const enabledBefore = wasEnabled(SCALED);
  const entity = await entityFor(token, SCALED);
  try {
    await setMockValue(SCALED, 210);
    await expect.poll(() => haState(token, entity), { timeout: 60_000 }).toBe('21');

    await haCall(token, 'number', 'set_value', { entity_id: entity, value: 21.5 });

    // The controller holds the register's own number, not the display one.
    await expect
      .poll(() => mockRawValue(SCALED), { timeout: 60_000, message: 'the controller never got the write' })
      .toBe(215);
    await expect
      .poll(() => haState(token, entity), { timeout: 90_000, message: 'the entity never showed the written value' })
      .toBe('21.5');

    // Settled, not a passing flicker: the guard against a stale poll must not
    // let the old value back in over the next polls.
    for (let i = 0; i < 6; i++) {
      await sleep(2500);
      expect(await haState(token, entity), 'the entity went back to the old value').toBe('21.5');
    }
  } finally {
    await setMockValue(SCALED, 210);
    if (!enabledBefore) mqttPublish('homeassistant/text/nibe_disable_entity/set', String(SCALED));
  }
});

test('a number outside its range, sent to the command topic, is refused and never reaches the controller', async () => {
  test.setTimeout(240_000);
  const token = readToken();
  const enabledBefore = wasEnabled(RANGED);
  const entity = await entityFor(token, RANGED);
  try {
    await setMockValue(RANGED, 3);
    await expect.poll(() => haState(token, entity), { timeout: 60_000 }).toBe('3');
    const config = JSON.parse(readRetained(`homeassistant/number/nibe_${RANGED}/config`) ?? '{}');
    expect(config.command_topic, `precondition: ${RANGED} is not a number entity`).toBeTruthy();

    const since = new Date().toISOString();
    mqttPublish(config.command_topic, '50'); // the declared range is 0–9
    await waitForLog(since, 'Number out of range', 30_000);

    await sleep(8000);
    expect(await mockRawValue(RANGED), 'an out-of-range value reached the controller').toBe(3);
    expect(await haState(token, entity), 'the entity took an out-of-range value').toBe('3');
    expect(bridgeLogsSince(since)).not.toContain(`to point ${RANGED}`);
  } finally {
    await setMockValue(RANGED, 0);
    if (!enabledBefore) mqttPublish('homeassistant/text/nibe_disable_entity/set', String(RANGED));
  }
});
