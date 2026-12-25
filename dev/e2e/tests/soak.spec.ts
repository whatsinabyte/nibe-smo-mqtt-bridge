import { test, expect } from '@playwright/test';
import * as fs from 'fs';
import * as path from 'path';
import { execSync } from 'child_process';
import { readToken } from './support/ha-login';
import { enabledPoints, liveEntities, notAvailablePoints, withoutValue } from './support/health';
import { BRIDGE_CONTAINER, bridgeLogsSince, setMockValue } from './support/stack';

/**
 * The bridge runs for a long time under changing values without growing,
 * erroring or losing anything. Opt-in: E2E_SOAK=1 (the nightly run is about an
 * hour already). E2E_SOAK_MINUTES sets the length, 30 by default.
 *
 * Every few seconds the mock changes the values of a set of numeric sensors,
 * as a real controller's temperatures move. Once a minute the bridge's memory
 * is read. What must hold at the end: the memory has stopped climbing (it may
 * rise while it warms up, so the first five minutes are not counted), no ERROR
 * was logged, the bridge never restarted, and every entity still has a value.
 * A slow leak, a cache that never evicts or an error per poll would pass every
 * other spec, which last minutes.
 */

const MINUTES = Number(process.env.E2E_SOAK_MINUTES || 30);
const WARM_UP_MIN = Math.min(5, Math.floor(MINUTES / 3));
const CHURN_POINTS = 25;
const TICK_MS = 5_000;
const MAX_GROWTH_MIB = 25;
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const REFERENCE_DUMP = path.join(__dirname, '..', '..', '..', 'reference-dumps', 'all_points_en.json');

const bridgeStartedAt = () =>
  execSync(`docker inspect -f '{{.State.StartedAt}}' ${BRIDGE_CONTAINER}`, { encoding: 'utf-8' }).trim();

/** The bridge's resident memory in MiB, as `docker stats` reports it. */
function bridgeMemoryMiB(): number {
  const out = execSync(`docker stats --no-stream --format '{{.MemUsage}}' ${BRIDGE_CONTAINER}`, {
    encoding: 'utf-8',
  }).trim();
  const m = /^([\d.]+)\s*(KiB|MiB|GiB)/.exec(out);
  if (!m) throw new Error(`unreadable memory figure: ${out}`);
  const n = Number(m[1]);
  return m[2] === 'GiB' ? n * 1024 : m[2] === 'KiB' ? n / 1024 : n;
}

/** Enabled numeric sensors (a unit, an input register) and the value each reads now. */
function sensorsToMove(): Map<number, number> {
  const dump = JSON.parse(fs.readFileSync(REFERENCE_DUMP, 'utf-8'));
  const enabled = new Set(enabledPoints());
  const notFitted = notAvailablePoints();
  const out = new Map<number, number>();
  for (const p of Object.values<any>(dump)) {
    const id = p.metadata.variableId as number;
    if (out.size >= CHURN_POINTS) break;
    if (!enabled.has(id) || notFitted.has(id)) continue;
    if (p.metadata.modbusRegisterType !== 'MODBUS_INPUT_REGISTER' || !p.metadata.unit) continue;
    if (typeof p.value?.integerValue !== 'number' || Math.abs(p.value.integerValue) < 20) continue;
    out.set(id, p.value.integerValue);
  }
  return out;
}

test('the bridge runs under changing values without growing, erroring or losing entities', async () => {
  test.skip(!process.env.E2E_SOAK, 'opt-in: set E2E_SOAK=1 (E2E_SOAK_MINUTES for the length)');
  test.setTimeout((MINUTES + 15) * 60_000);
  const token = readToken();

  const base = sensorsToMove();
  expect(base.size, 'precondition: no enabled sensors to move').toBeGreaterThanOrEqual(10);
  const enabled = [...enabledPoints()];
  const startedBefore = bridgeStartedAt();
  const since = new Date().toISOString();
  const samples: number[] = [];

  try {
    const end = Date.now() + MINUTES * 60_000;
    let nextSample = Date.now() + 60_000;
    let tick = 0;
    while (Date.now() < end) {
      tick += 1;
      for (const [id, value] of base) {
        // Within ±3 % of what the dump holds, never a different sign.
        await setMockValue(id, Math.round(value * (1 + 0.03 * Math.sin(tick / 3 + id))));
      }
      if (Date.now() >= nextSample) {
        samples.push(bridgeMemoryMiB());
        nextSample += 60_000;
      }
      await sleep(TICK_MS);
    }
  } finally {
    for (const [id, value] of base) await setMockValue(id, value);
  }

  const settled = samples.slice(WARM_UP_MIN);
  test.info().annotations.push({
    type: 'memory MiB per minute',
    description: samples.map((s) => s.toFixed(1)).join(' '),
  });
  const growth = settled.length >= 2 ? Math.max(...settled) - settled[0] : 0;
  expect(growth, `the bridge grew ${growth.toFixed(1)} MiB after warming up`).toBeLessThanOrEqual(MAX_GROWTH_MIB);

  expect(bridgeStartedAt(), 'the bridge restarted').toBe(startedBefore);
  const errors = bridgeLogsSince(since)
    .split('\n')
    .filter((l) => l.includes('[ERROR'));
  expect(errors.slice(0, 5), 'errors were logged during the soak').toEqual([]);

  const live = await liveEntities(token);
  await expect
    .poll(() => withoutValue(token, enabled, live), { timeout: 90_000, message: 'entities without a value after the soak' })
    .toEqual([]);
});
