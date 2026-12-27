import { test, expect } from '@playwright/test';
import { execSync } from 'child_process';
import { readToken } from './support/ha-login';
import { allStates, liveEntities } from './support/health';
import { BRIDGE_CONTAINER, bridgeLogsSince, readRetained, retainedTopics } from './support/stack';

/**
 * The bridge goes away the way an MQTT client should, and comes back.
 *
 * Home Assistant stops and restarts an add-on for every update and every
 * change of its options, and a box can lose power. Two endings have to leave
 * the broker telling the truth:
 *
 *  - A stop (SIGTERM) is a clean shutdown: the bridge ends within Docker's
 *    ten second grace period (not killed by it), says so in its log, and
 *    leaves its entities' availability at "offline" rather than "online" for
 *    a bridge that is not there.
 *  - A kill (SIGKILL) gives it no chance to say anything: the broker's last
 *    will, registered when the bridge connected, must flip the bridge's own
 *    availability topic to "offline" on its behalf. Every data entity needs
 *    that topic "online" as well as its own, so Home Assistant must show them
 *    all unavailable rather than keep their last values looking live.
 *
 * Either way, starting it again must bring everything back to "online" with
 * its entities.
 */

const MGMT_AVAILABLE = 'homeassistant/sensor/nibe_bridge/available';
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

const entityAvailabilityTopics = () =>
  retainedTopics((t) => /^homeassistant\/[^/]+\/nibe_[^/]+\/available$/.test(t) && t !== MGMT_AVAILABLE);

const exitCode = () =>
  Number(execSync(`docker inspect -f '{{.State.ExitCode}}' ${BRIDGE_CONTAINER}`, { encoding: 'utf-8' }).trim());

async function startAndWaitReady(): Promise<void> {
  const since = new Date().toISOString();
  execSync(`docker start ${BRIDGE_CONTAINER}`, { stdio: 'ignore' });
  const deadline = Date.now() + 180_000;
  while (Date.now() < deadline) {
    if (bridgeLogsSince(since).includes('Bridge ready')) return;
    await sleep(2000);
  }
  throw new Error('bridge did not report ready within 180s of being started');
}

async function expectBackOnline(token: string, before: number, what: string): Promise<void> {
  await expect
    .poll(() => readRetained(MGMT_AVAILABLE), { timeout: 60_000, message: `${what}: the bridge did not announce itself` })
    .toBe('online');
  await expect
    .poll(async () => (await liveEntities(token)).size, {
      timeout: 180_000,
      message: `${what}: the entities did not come back`,
    })
    .toBeGreaterThanOrEqual(before);
  const topics = entityAvailabilityTopics().slice(0, 5);
  expect(topics.length, `${what}: no entity availability topics`).toBeGreaterThan(0);
  for (const t of topics) {
    await expect.poll(() => readRetained(t), { timeout: 60_000, message: `${what}: ${t} is not online` }).toBe('online');
  }
}

test('a stop ends within the grace period and leaves the entities offline, a restart brings them back', async () => {
  test.setTimeout(600_000);
  const token = readToken();
  const before = (await liveEntities(token)).size;
  const sample = entityAvailabilityTopics().slice(0, 5);
  expect(sample.length, 'precondition: no entity availability topics').toBeGreaterThan(0);

  const since = new Date().toISOString();
  const started = Date.now();
  execSync(`docker stop -t 10 ${BRIDGE_CONTAINER}`, { stdio: 'ignore' });
  const took = (Date.now() - started) / 1000;

  expect(took, `the stop took ${took.toFixed(1)} s of a 10 s grace period`).toBeLessThan(9.5);
  expect(exitCode(), 'Docker had to kill the bridge (137)').not.toBe(137);
  expect(bridgeLogsSince(since), 'no clean shutdown in the log').toContain('Shutting down');
  expect(bridgeLogsSince(since), 'a traceback was printed').not.toContain('Traceback (most recent call last)');
  for (const t of sample) {
    expect(readRetained(t), `${t} still claims the entity is available`).toBe('offline');
  }

  await startAndWaitReady();
  await expectBackOnline(token, before, 'after a stop');
});

test('a kill is announced by the broker, and a restart brings the bridge back', async () => {
  test.setTimeout(600_000);
  const token = readToken();
  const before = (await liveEntities(token)).size;
  expect(readRetained(MGMT_AVAILABLE), 'precondition: the bridge is not online').toBe('online');

  // Entities that have a value now: a kill must take it away from all of them.
  const live = await liveEntities(token);
  const stateOf = async () => new Map((await allStates(token)).map((s) => [s.entity_id, s.state]));
  const now = await stateOf();
  const withValue = [...live.values()].filter((e) => now.has(e) && now.get(e) !== 'unavailable');
  expect(withValue.length, 'precondition: no entity has a value').toBeGreaterThan(10);

  execSync(`docker kill -s KILL ${BRIDGE_CONTAINER}`, { stdio: 'ignore' });

  // The broker sees the connection drop and publishes the last will.
  await expect
    .poll(() => readRetained(MGMT_AVAILABLE), {
      timeout: 90_000,
      intervals: [3_000],
      message: "the broker did not publish the bridge's last will after it was killed",
    })
    .toBe('offline');
  await expect
    .poll(
      async () => {
        const states = await stateOf();
        return withValue.filter((e) => states.get(e) !== 'unavailable').length;
      },
      { timeout: 60_000, intervals: [2_000], message: 'entities still show their last value after the bridge was killed' },
    )
    .toBe(0);

  await startAndWaitReady();
  await expectBackOnline(token, before, 'after a kill');
  await expect
    .poll(
      async () => {
        const states = await stateOf();
        return withValue.filter((e) => states.get(e) === 'unavailable').length;
      },
      { timeout: 120_000, intervals: [3_000], message: 'entities did not get their values back after the restart' },
    )
    .toBeLessThan(withValue.length * 0.1);
});
