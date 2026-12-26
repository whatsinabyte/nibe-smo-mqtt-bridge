import { test, expect } from '@playwright/test';
import { execSync } from 'child_process';
import * as fs from 'fs';
import * as path from 'path';
import { readToken } from './support/ha-login';
import { enabledPoints, liveEntities, withoutValue } from './support/health';
import { BRIDGE_CONTAINER, bridgeLogsSince, DEFAULT_BRIDGE_ENV, recreateBridge } from './support/stack';

/**
 * The bridge with every point enabled keeps up.
 *
 * The default mode enables about thirty points; a user who picks `all` gets
 * more than a thousand entities. The unit tests measure the poll loop on that
 * many points (test_scale_soak.py), but not Home Assistant taking their
 * discovery, nor the bridge's real memory, nor a poll cycle that has to finish
 * inside its interval. Here the real stack is given the `all` mode and held
 * to: every enabled point has an entity, each with a value (except those the
 * controller reports as not available), an entity update that finishes well
 * inside the poll interval, memory that stays modest, and no error logged.
 * Afterwards the bridge is put back in its default mode and the stack must be
 * back at the entities it started with, since the specs after this one share
 * it.
 */

const POLL_INTERVAL_S = 15; // dev/e2e/bridge/options.json
const MAX_UPDATE_MS = POLL_INTERVAL_S * 1000 * 0.8;
const MAX_MEMORY_MIB = 600;
const BRIDGE_DIR = path.join(__dirname, '..', 'bridge');
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function bridgeMemoryMiB(): number {
  const out = execSync(`docker stats --no-stream --format '{{.MemUsage}}' ${BRIDGE_CONTAINER}`, {
    encoding: 'utf-8',
  }).trim();
  const m = /^([\d.]+)\s*(KiB|MiB|GiB)/.exec(out);
  if (!m) throw new Error(`unreadable memory figure: ${out}`);
  const n = Number(m[1]);
  return m[2] === 'GiB' ? n * 1024 : m[2] === 'KiB' ? n / 1024 : n;
}

/** The "entity updates N ms" of each poll the bridge logged since `since`. */
function entityUpdateMs(since: string): number[] {
  return [...bridgeLogsSince(since).matchAll(/Poll timing: .*entity updates (\d+) ms/g)].map((m) => Number(m[1]));
}

test('the bridge with every point enabled keeps up', async () => {
  test.setTimeout(1_800_000);
  const token = readToken();
  const baseline = await liveEntities(token);
  const baselineCount = baseline.size;
  const base = JSON.parse(fs.readFileSync(path.join(BRIDGE_DIR, 'options.json'), 'utf-8'));
  const file = path.join(BRIDGE_DIR, 'options-tmp-all.json');
  fs.writeFileSync(file, JSON.stringify({ ...base, mode: 'all' }, null, 2));
  const since = new Date().toISOString();

  try {
    await recreateBridge({ ...DEFAULT_BRIDGE_ENV, BRIDGE_OPTIONS: './bridge/options-tmp-all.json' });

    await expect
      .poll(() => enabledPoints().length, { timeout: 300_000, message: 'the all mode enabled too few points' })
      .toBeGreaterThan(1000);
    const enabled = [...enabledPoints()];

    let live = new Map<number, string>();
    await expect
      .poll(
        async () => {
          live = await liveEntities(token);
          return enabled.filter((p) => !live.has(p)).length;
        },
        { timeout: 900_000, intervals: [10_000], message: 'enabled points without an entity in Home Assistant' }
      )
      .toBe(0);
    await expect
      .poll(async () => (await withoutValue(token, enabled, live)).slice(0, 10), {
        timeout: 600_000,
        intervals: [10_000],
        message: 'entities without a value',
      })
      .toEqual([]);

    // A few full polls with everything enabled.
    await sleep(POLL_INTERVAL_S * 4 * 1000);
    const updates = entityUpdateMs(since).slice(-4);
    expect(updates.length, 'no poll timings were logged').toBeGreaterThan(0);
    expect(Math.max(...updates), `an entity update took ${Math.max(...updates)} ms of a ${POLL_INTERVAL_S} s poll`).toBeLessThan(
      MAX_UPDATE_MS
    );
    const memory = bridgeMemoryMiB();
    test.info().annotations.push({ type: 'all points', description: `${enabled.length} enabled, ${memory.toFixed(0)} MiB, updates ${updates.join('/')} ms` });
    expect(memory, 'the bridge uses more memory than a small box can spare').toBeLessThan(MAX_MEMORY_MIB);
    const errors = bridgeLogsSince(since)
      .split('\n')
      .filter((l) => l.includes('[ERROR'));
    expect(errors.slice(0, 5), 'errors were logged with every point enabled').toEqual([]);
  } finally {
    fs.rmSync(file, { force: true });
    await recreateBridge(DEFAULT_BRIDGE_ENV);
    // The specs after this one share the stack: back to the default mode's
    // entities. The bridge's own list is the yardstick, not the count from
    // before: a mode switch replaces the enabled set, so a point learned or
    // enabled by an earlier spec is gone by design (mode_switch_behavior).
    await expect
      .poll(
        async () => {
          const wanted = enabledPoints().length;
          const live = (await liveEntities(token)).size;
          return wanted > 0 && wanted <= baselineCount && live === wanted;
        },
        {
          timeout: 900_000,
          intervals: [10_000],
          message: 'the stack did not go back to the default mode entities after the all mode',
        }
      )
      .toBe(true);
  }
});
