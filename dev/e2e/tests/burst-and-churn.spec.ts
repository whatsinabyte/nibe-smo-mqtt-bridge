import { test, expect } from '@playwright/test';
import * as fs from 'fs';
import * as path from 'path';
import { execSync } from 'child_process';
import { readToken } from './support/ha-login';
import { enabledPoints, liveEntities, notAvailablePoints } from './support/health';
import { BRIDGE_CONTAINER, bridgeLogsSince, mockRawValue, setMockValue } from './support/stack';
import { entityFor, haCall, haState, mqttPublish } from './support/dynamic-scenarios';

/**
 * The bridge keeps up with a user, or a script, that is faster than it is.
 *
 * Writes run one at a time on an executor, and enabling or disabling a point
 * publishes or clears its entity: each is fine alone and each is covered. What
 * is not covered is a pile of them arriving together — a dashboard slider
 * dragged across a range, an automation looping over entities, a user holding
 * a button in the card. The properties that must hold under that load:
 *
 * - writes: the last one wins at the controller, the entity settles on it, and
 *   none of the earlier ones leaves an error behind.
 * - enable/disable: every enabled point gets its entity, every disabled one
 *   loses it, the bridge's own list agrees with Home Assistant at the end, and
 *   the bridge neither errors nor restarts.
 */

const SCALED = 32341; // a °C setpoint with divisor 10
const WRITES = 12;
const CHURN = 30;
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const REFERENCE_DUMP = path.join(__dirname, '..', '..', '..', 'reference-dumps', 'all_points_en.json');

const bridgeStartedAt = () =>
  execSync(`docker inspect -f '{{.State.StartedAt}}' ${BRIDGE_CONTAINER}`, { encoding: 'utf-8' }).trim();

/** Plain input-register points with a real value that the bridge has not enabled. */
function churnPoints(): number[] {
  const dump = JSON.parse(fs.readFileSync(REFERENCE_DUMP, 'utf-8'));
  const enabled = new Set(enabledPoints());
  const notFitted = notAvailablePoints();
  return Object.values<any>(dump)
    .filter((p) => p.metadata.modbusRegisterType === 'MODBUS_INPUT_REGISTER')
    .map((p) => p.metadata.variableId as number)
    .filter((id) => !enabled.has(id) && !notFitted.has(id))
    .sort((a, b) => a - b)
    .slice(0, CHURN);
}

test('a burst of writes ends on the last one, with nothing left behind', async () => {
  test.setTimeout(300_000);
  const token = readToken();
  const enabledBefore = enabledPoints().includes(SCALED);
  const entity = await entityFor(token, SCALED);
  try {
    await setMockValue(SCALED, 200);
    await expect.poll(() => haState(token, entity), { timeout: 60_000 }).toBe('20');
    const since = new Date().toISOString();

    // 20.5, 21.0, 21.5 … in a row, as fast as the service accepts them.
    const values = Array.from({ length: WRITES }, (_, i) => 20.5 + i * 0.5);
    for (const value of values) {
      await haCall(token, 'number', 'set_value', { entity_id: entity, value });
    }
    const last = values[values.length - 1];

    await expect
      .poll(() => mockRawValue(SCALED), {
        timeout: 200_000,
        message: 'the controller did not end on the last write',
      })
      .toBe(Math.round(last * 10));
    await expect
      .poll(() => haState(token, entity), { timeout: 90_000, message: 'the entity did not settle on the last write' })
      .toBe(String(last));
    const errors = bridgeLogsSince(since)
      .split('\n')
      .filter((l) => l.includes('[ERROR'));
    expect(errors, 'a write of the burst logged an error').toEqual([]);
  } finally {
    await setMockValue(SCALED, 210);
    if (!enabledBefore) mqttPublish('homeassistant/text/nibe_disable_entity/set', String(SCALED));
  }
});

test('enabling and disabling a crowd of points in quick succession leaves a consistent set', async () => {
  test.setTimeout(480_000);
  const token = readToken();
  const points = churnPoints();
  expect(points.length, 'precondition: not enough points to churn').toBe(CHURN);
  const startedBefore = bridgeStartedAt();
  const since = new Date().toISOString();

  try {
    for (const p of points) mqttPublish('homeassistant/text/nibe_enable_entity/set', String(p));
    await expect
      .poll(() => points.filter((p) => !enabledPoints().includes(p)), {
        timeout: 180_000,
        message: 'points the bridge never enabled',
      })
      .toEqual([]);
    await expect
      .poll(async () => {
        const live = await liveEntities(token);
        return points.filter((p) => !live.has(p));
      }, { timeout: 180_000, message: 'enabled points without an entity in Home Assistant' })
      .toEqual([]);

    for (const p of points) mqttPublish('homeassistant/text/nibe_disable_entity/set', String(p));
    await expect
      .poll(() => points.filter((p) => enabledPoints().includes(p)), {
        timeout: 180_000,
        message: 'points the bridge never disabled',
      })
      .toEqual([]);
    await expect
      .poll(async () => {
        const live = await liveEntities(token);
        return points.filter((p) => live.has(p));
      }, { timeout: 180_000, message: 'disabled points that still have an entity' })
      .toEqual([]);
  } finally {
    for (const p of points) mqttPublish('homeassistant/text/nibe_disable_entity/set', String(p));
    await sleep(3000);
  }

  expect(bridgeStartedAt(), 'the bridge restarted').toBe(startedBefore);
  const errors = bridgeLogsSince(since)
    .split('\n')
    .filter((l) => l.includes('[ERROR'));
  expect(errors, 'the churn logged errors').toEqual([]);
});
