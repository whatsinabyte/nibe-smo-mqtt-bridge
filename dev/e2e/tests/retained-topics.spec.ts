import { test, expect } from '@playwright/test';
import * as fs from 'fs';
import * as path from 'path';
import { mock } from './support/dynamic-scenarios';
import { readToken } from './support/ha-login';
import { liveEntities } from './support/health';
import { execSync } from 'child_process';
import {
  BRIDGE_CONTAINER,
  bridgeLogsSince,
  DEFAULT_BRIDGE_ENV,
  isBridgeTopic,
  recreateBridge,
  retainedTopics,
} from './support/stack';

/**
 * Whatever the bridge goes through, it does not leave retained topics behind.
 *
 * A retained message stays on the broker until someone clears it. A bridge
 * that forgets to clear what it no longer publishes leaves ghost entities in
 * Home Assistant and a broker that grows with every mode change and restart.
 * Here the bridge is put through a restart, a recreation (an empty /data, as
 * after an upgrade that lost it), a stay in another mode and a controller
 * outage, and then the set of retained topics it owns must be the one it
 * started with.
 */

const BRIDGE_DIR = path.join(__dirname, '..', 'bridge');
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

/** Restarts the container and waits for the *new* run's "Bridge ready": the
 * old run's is still in `docker logs`, so only lines since the restart count. */
async function restartBridgeAndWaitForReady(): Promise<void> {
  const since = new Date().toISOString();
  execSync(`docker restart ${BRIDGE_CONTAINER}`, { stdio: 'ignore' });
  const deadline = Date.now() + 120_000;
  while (Date.now() < deadline) {
    if (bridgeLogsSince(since).includes('Bridge ready')) return;
    await sleep(2000);
  }
  throw new Error('bridge did not report ready within 120s of being restarted');
}

const owned = () => new Set(retainedTopics(isBridgeTopic));

async function settled(token: string): Promise<void> {
  const size = async () => (await liveEntities(token)).size;
  let last = -1;
  await expect
    .poll(async () => {
      const now = await size();
      const stable = now === last;
      last = now;
      return stable;
    }, { timeout: 180_000, intervals: [10_000] })
    .toBe(true);
}

test('retained topics do not accumulate over restarts, a mode change and an outage', async () => {
  test.setTimeout(1_500_000);
  const token = readToken();
  // Start from the default mode's own set: a point an earlier spec enabled or
  // the bridge learned is dropped by the mode round trip below (by design,
  // mode_switch_behavior=replace), and would then look like a missing topic.
  await recreateBridge(DEFAULT_BRIDGE_ENV);
  await settled(token);
  const baseline = owned();
  expect(baseline.size, 'precondition: the bridge owns no retained topics').toBeGreaterThan(50);

  const monitoring = path.join(BRIDGE_DIR, 'options-tmp-retained.json');
  const base = JSON.parse(fs.readFileSync(path.join(BRIDGE_DIR, 'options.json'), 'utf-8'));
  try {
    await restartBridgeAndWaitForReady();
    await restartBridgeAndWaitForReady();

    fs.writeFileSync(monitoring, JSON.stringify({ ...base, mode: 'monitoring' }, null, 2));
    await recreateBridge({ ...DEFAULT_BRIDGE_ENV, BRIDGE_OPTIONS: './bridge/options-tmp-retained.json' });
    await settled(token);

    await mock('/mock-control/fail', { count: 6 });
    await sleep(120_000);
  } finally {
    fs.rmSync(monitoring, { force: true });
    await mock('/mock-control/fail', { count: 0 });
    await recreateBridge(DEFAULT_BRIDGE_ENV);
  }
  await settled(token);
  await sleep(30_000);

  const after = owned();
  const left = [...after].filter((t) => !baseline.has(t)).sort();
  const gone = [...baseline].filter((t) => !after.has(t)).sort();
  expect(left, `retained topics left behind (${left.length})`).toEqual([]);
  expect(gone, `retained topics that went missing (${gone.length})`).toEqual([]);
});
