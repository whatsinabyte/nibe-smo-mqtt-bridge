import { test, expect } from '@playwright/test';
import { createHash } from 'crypto';
import { execSync } from 'child_process';
import * as fs from 'fs';
import * as path from 'path';
import { readToken } from './support/ha-login';
import { enabledPoints, liveEntities, unenabledSensors, withoutValue } from './support/health';
import { mqttPublish } from './support/dynamic-scenarios';
import {
  BRIDGE_CONTAINER,
  clearBridgeRetained,
  DEFAULT_BRIDGE_ENV,
  haWs,
  recreateBridge,
  recreateBridgeKeepingData,
  stopBridge,
} from './support/stack';

/**
 * An upgrade from the last release keeps what the user has.
 *
 * Every other spec starts the bridge on the code under test. A user starts it
 * on the code under test *after* running the one before, with that release's
 * retained topics in the broker and its files in /data. A change that is fine
 * from a clean start can still orphan entities, re-announce everything or drop
 * a customisation when it meets the previous release's state: renamed
 * unique_ids, a retained payload read differently, a file whose shape changed.
 *
 * The latest release tag is extracted (git archive, so nothing is committed
 * and no data of the dump is stored), and the stack's bridge runs on it, with
 * a manual addition. Then the bridge is replaced by the current code with
 * /data kept, as an add-on upgrade does. The same entities must be there, the
 * same ids, the same enabled set, each with a value, and no new notification
 * about a problem.
 *
 * Skipped where git has no release tag (a shallow clone).
 */

const REPO = path.join(__dirname, '..', '..', '..');
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function latestTag(): string {
  try {
    return execSync('git tag --sort=-v:refname', { cwd: REPO, encoding: 'utf-8' }).split('\n')[0].trim();
  } catch {
    return '';
  }
}

const sha = (buf: Buffer | string) => createHash('sha256').update(buf).digest('hex');

/** Whether the code the bridge container runs is this file, byte for byte. */
function bridgeRuns(file: string): boolean {
  const inside = execSync(`docker exec ${BRIDGE_CONTAINER} sha256sum /app/nibe_entity_manager.py`, {
    encoding: 'utf-8',
  }).split(' ')[0];
  return inside === sha(fs.readFileSync(file));
}

async function notificationIds(token: string): Promise<string[]> {
  const [resp] = await haWs(token, [{ type: 'persistent_notification/get' }]);
  return (resp.result ?? []).map((n: any) => n.notification_id).sort();
}

test('the current code, started on the last release\'s state, keeps its entities', async () => {
  const tag = latestTag();
  test.skip(!tag, 'no release tag in this checkout');
  test.setTimeout(900_000);
  const token = readToken();
  // Inside the repo, not the system temp folder: the Docker VM shares the
  // user's folders, not /var/folders, and a mount of the latter is empty.
  const old = fs.mkdtempSync(path.join(__dirname, '..', '.release-'));
  let upgraded = false;
  let manual = 0;

  try {
    execSync(`git archive ${tag} app translations | tar -x -C "${old}"`, { cwd: REPO, stdio: 'ignore', shell: '/bin/bash' });

    // The last release, from nothing, with a customisation of the user's own:
    // a point the default mode does not enable.
    stopBridge();
    clearBridgeRetained();
    await recreateBridge({ ...DEFAULT_BRIDGE_ENV, BRIDGE_APP_DIR: path.join(old, 'app') });
    manual = unenabledSensors(1)[0];
    mqttPublish('homeassistant/text/nibe_enable_entity/set', String(manual));
    let live = await liveEntities(token);
    await expect
      .poll(async () => (live = await liveEntities(token)).has(manual), { timeout: 90_000 })
      .toBe(true);
    expect(
      bridgeRuns(path.join(old, 'app', 'nibe_entity_manager.py')),
      `precondition: the bridge is not running ${tag}`
    ).toBe(true);
    const enabledBefore = [...enabledPoints()].sort((a, b) => a - b);
    await expect
      .poll(() => withoutValue(token, enabledBefore, live), {
        timeout: 120_000,
        message: `precondition: release ${tag} is not healthy on its own`,
      })
      .toEqual([]);
    const entitiesBefore = [...live.entries()].sort((a, b) => a[0] - b[0]);
    const notesBefore = await notificationIds(token);

    // The upgrade: the current code, same /data, same broker.
    await recreateBridgeKeepingData({ ...DEFAULT_BRIDGE_ENV, BRIDGE_APP_DIR: '' });
    upgraded = true;
    expect(bridgeRuns(path.join(REPO, 'app', 'nibe_entity_manager.py')), 'the upgrade did not switch to the current code').toBe(
      true
    );
    await sleep(15_000);

    expect([...enabledPoints()].sort((a, b) => a - b), 'the upgrade changed the enabled set').toEqual(enabledBefore);
    live = await liveEntities(token);
    expect([...live.entries()].sort((a, b) => a[0] - b[0]), `entities changed in the upgrade from ${tag}`).toEqual(
      entitiesBefore
    );
    await expect
      .poll(() => withoutValue(token, enabledBefore, live), {
        timeout: 120_000,
        message: 'entities without a value after the upgrade',
      })
      .toEqual([]);
    const added = (await notificationIds(token)).filter((id) => !notesBefore.includes(id));
    test.info().annotations.push({ type: `notifications added by the upgrade from ${tag}`, description: added.join(', ') });
    expect(added, 'the upgrade raised notifications').toEqual([]);
  } finally {
    fs.rmSync(old, { recursive: true, force: true });
    // Put the stack back; a failure here must not hide what failed above.
    try {
      if (!upgraded) await recreateBridge(DEFAULT_BRIDGE_ENV);
      if (manual) mqttPublish('homeassistant/text/nibe_disable_entity/set', String(manual));
    } catch (e) {
      console.log(`upgrade-path: putting the stack back failed: ${e}`);
    }
  }
});
