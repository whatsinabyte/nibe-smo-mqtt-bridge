import { test, expect } from '@playwright/test';
import { execSync } from 'child_process';
import { readToken } from './support/ha-login';
import { entityFor, haState, mqttPublish } from './support/dynamic-scenarios';
import { unenabledSensors } from './support/health';
import {
  BRIDGE_CONTAINER,
  bridgeLogsSince,
  DEFAULT_BRIDGE_ENV,
  pointEntityId,
  recreateBridge,
  setMockValue,
} from './support/stack';

/**
 * A bridge that can't write its own files carries on, and doesn't flood the log.
 *
 * Everything the bridge remembers between runs (the points it enabled, the
 * dynamic points it learned, the snapshots, the running totals) sits as files
 * in /data. On a small box that disk fills up, or an SD card goes read-only,
 * and every write after that fails. The bridge's job is still to bridge: values
 * keep reaching Home Assistant, a new entity can still be switched on. What it
 * may not do is stop, print a traceback, or log the same failure every poll —
 * it is the log of a box that is already in trouble.
 *
 * Writing as root can't be refused with permissions, so each file is replaced
 * by a directory of its name: opening it for writing fails, the way a full
 * disk does.
 */

const FILES = ['wanted_points.json', 'dynamic_point_map.json', 'snapshots.json', 'running_totals.json', 'reclassified_points.json', 'firmware_record.json'];
const SCALED = 32341;
const MAX_REPEATS = 10; // lines of one kind of complaint over the whole spell

const exec = (cmd: string) => execSync(`docker exec ${BRIDGE_CONTAINER} sh -c '${cmd}'`, { stdio: 'ignore' });

test('a bridge whose /data cannot be written keeps bridging and logs sparingly', async () => {
  test.setTimeout(600_000);
  const token = readToken();
  const entity = await entityFor(token, SCALED);
  const [sensor] = unenabledSensors(1);

  const since = new Date().toISOString();
  try {
    for (const f of FILES) exec(`rm -rf /data/${f} && mkdir /data/${f}`);

    // Something that makes the bridge write: a new entity switched on by hand.
    mqttPublish('homeassistant/text/nibe_enable_entity/set', String(sensor));
    await expect
      .poll(() => pointEntityId(token, sensor), { timeout: 120_000, message: 'the new entity did not appear' })
      .toBeTruthy();

    // And values keep flowing.
    await setMockValue(SCALED, 230);
    await expect
      .poll(() => haState(token, entity), { timeout: 120_000, intervals: [5_000], message: 'values stopped reaching Home Assistant' })
      .toBe('23');
    await new Promise((r) => setTimeout(r, 90_000)); // several polls more

    const state = execSync(`docker inspect -f '{{.State.Status}}' ${BRIDGE_CONTAINER}`, { encoding: 'utf-8' }).trim();
    expect(state, 'the bridge stopped').toBe('running');
    const log = bridgeLogsSince(since);
    expect(log, 'a traceback was printed').not.toContain('Traceback (most recent call last)');

    const complaints = log.split('\n').filter((l) => /\[(WARNING|ERROR) +\]/.test(l) && /\/data\/|Is a directory/.test(l));
    const kinds = new Map<string, number>();
    for (const l of complaints) {
      const k = l.replace(/^\S+ \S+ /, '').replace(/\d+/g, '#').slice(0, 120);
      kinds.set(k, (kinds.get(k) ?? 0) + 1);
    }
    const worst = [...kinds.entries()].sort((a, b) => b[1] - a[1])[0];
    expect(worst?.[1] ?? 0, `the log repeats one complaint: ${worst?.[0]}`).toBeLessThanOrEqual(MAX_REPEATS);
  } finally {
    await setMockValue(SCALED, 210);
    await recreateBridge(DEFAULT_BRIDGE_ENV); // a new container: /data is whole again
  }
});
