import { test, expect } from '@playwright/test';
import { execSync } from 'child_process';
import * as fs from 'fs';
import * as path from 'path';
import { readToken } from './support/ha-login';
import { liveEntities } from './support/health';
import { BRIDGE_CONTAINER, bridgeLogsSince, DEFAULT_BRIDGE_ENV, recreateBridge } from './support/stack';

/**
 * A bridge given options it can't use starts anyway, says what it ignored,
 * and does not crash.
 *
 * Home Assistant checks the add-on's options against config.yaml's schema,
 * but a hand-edited options file (a standalone container, an options file
 * restored from a backup) is not checked. The loader's rule is that a value
 * it can't use is ignored with a warning and the bridge carries on with the
 * default, because one bad option must not take the TLS settings after it
 * down with it. Each case here writes such a file, recreates the bridge on it
 * and expects: it reaches "Bridge ready", the container is running, one
 * warning names the option, nothing printed a traceback, and the entities are
 * there.
 */

const BRIDGE_DIR = path.join(__dirname, '..', 'bridge');

const CASES: { name: string; change: Record<string, unknown> | string; warns: RegExp }[] = [
  { name: 'a mode that does not exist', change: { mode: 'everything' }, warns: /mode='everything' is not valid .* using 'essential'/ },
  { name: 'a log level that does not exist', change: { log_level: 'chatty' }, warns: /log_level='chatty' is not valid .* using 'info'/ },
  { name: 'a poll interval that is not a number', change: { poll_interval: 'often' }, warns: /poll_interval='often' is not a whole number/ },
  {
    name: 'a mode switch behaviour that does not exist',
    change: { mode_switch_behavior: 'sideways' },
    warns: /mode_switch_behavior='sideways' is not valid .* using 'replace'/,
  },
];

// An options file that is not JSON holds no credentials either, so the bridge
// can't connect: what it owes then is a clear message, not a start.
const NOT_JSON = '{ "mode": "essential", ';

test('a bridge with options it cannot use starts anyway and says what it ignored', async () => {
  test.setTimeout(1_200_000);
  const token = readToken();
  const base = JSON.parse(fs.readFileSync(path.join(BRIDGE_DIR, 'options.json'), 'utf-8'));
  const before = (await liveEntities(token)).size;
  const written: string[] = [];

  try {
    for (const [i, c] of CASES.entries()) {
      const file = path.join(BRIDGE_DIR, `options-tmp-bad-${i}.json`);
      fs.writeFileSync(file, typeof c.change === 'string' ? c.change : JSON.stringify({ ...base, ...c.change }, null, 2));
      written.push(file);
      const since = new Date().toISOString();
      await recreateBridge({ ...DEFAULT_BRIDGE_ENV, BRIDGE_OPTIONS: `./bridge/options-tmp-bad-${i}.json` });

      const log = bridgeLogsSince(since);
      expect(log, `${c.name}: no warning named it`).toMatch(c.warns);
      expect(log, `${c.name}: a traceback was printed`).not.toContain('Traceback (most recent call last)');
      const state = execSync(`docker inspect -f '{{.State.Status}}' ${BRIDGE_CONTAINER}`, { encoding: 'utf-8' }).trim();
      expect(state, `${c.name}: the bridge is not running`).toBe('running');
      await expect
        .poll(async () => (await liveEntities(token)).size, {
          timeout: 180_000,
          message: `${c.name}: the entities did not come back`,
        })
        .toBeGreaterThanOrEqual(before);
    }

    // The unreadable file: the bridge says so and says what is missing, and ends
    // without a traceback.
    const file = path.join(BRIDGE_DIR, 'options-tmp-bad-json.json');
    fs.writeFileSync(file, NOT_JSON);
    written.push(file);
    const since = new Date().toISOString();
    execSync('docker compose up -d --no-deps --force-recreate bridge', {
      cwd: path.join(__dirname, '..'),
      env: { ...process.env, ...DEFAULT_BRIDGE_ENV, BRIDGE_OPTIONS: './bridge/options-tmp-bad-json.json' },
      stdio: 'ignore',
    });
    await expect
      .poll(() => bridgeLogsSince(since), { timeout: 60_000, message: 'no word on the unreadable options file' })
      .toMatch(/Could not read \/data\/options\.json/);
    const log = bridgeLogsSince(since);
    expect(log, 'it does not say what is missing').toContain('Could not find Nibe API credentials');
    expect(log, 'a traceback was printed').not.toContain('Traceback (most recent call last)');
  } finally {
    for (const f of written) fs.rmSync(f, { force: true });
    await recreateBridge(DEFAULT_BRIDGE_ENV);
  }
});
