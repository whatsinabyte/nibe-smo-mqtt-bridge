import { test, expect, request as pwRequest } from '@playwright/test';
import { readToken } from './support/ha-login';

/**
 * GitHub discussion #32: the alarm, statistics and start-time sensors made Home
 * Assistant's recorder store a new row on every poll, because a time value in
 * the state or an attribute changed each time. With nothing happening on the
 * controller, several polls must leave their history untouched.
 */

const HA_URL = process.env.HA_URL || 'http://localhost:18123';

/** poll_interval in dev/e2e/bridge/options.json. */
const POLL_INTERVAL_S = 15;
const WATCH_POLLS = 6;

type State = { entity_id: string; state: string; attributes: Record<string, unknown> };

async function get(path: string): Promise<any> {
  const ctx = await pwRequest.newContext();
  try {
    const resp = await ctx.get(`${HA_URL}${path}`, {
      headers: { Authorization: `Bearer ${readToken()}` },
    });
    expect(resp.ok()).toBeTruthy();
    return await resp.json();
  } finally {
    await ctx.dispose();
  }
}

test('quiet polls record nothing for the alarm, statistics and start-time sensors', async () => {
  test.setTimeout(240_000);

  // Each of the three is recognised by an attribute only it has.
  const marks = { alarms: 'alarms', statistics: 'discrepancy', started: 'consecutive_failures' };
  let watched: Record<string, State> = {};
  await expect
    .poll(
      async () => {
        const states: State[] = await get('/api/states');
        watched = {};
        for (const [name, attribute] of Object.entries(marks)) {
          const found = states.find(
            (s) => s.entity_id.startsWith('sensor.') && attribute in s.attributes
          );
          if (found) watched[name] = found;
        }
        return Object.keys(watched).sort();
      },
      { timeout: 90_000 }
    )
    .toEqual(['alarms', 'started', 'statistics']);

  // Let startup's own changes (entity counts, first values) settle.
  await new Promise((resolve) => setTimeout(resolve, 3 * POLL_INTERVAL_S * 1000));
  const since = new Date().toISOString();
  await new Promise((resolve) => setTimeout(resolve, WATCH_POLLS * POLL_INTERVAL_S * 1000));

  const rows: Record<string, number> = {};
  for (const [name, entity] of Object.entries(watched)) {
    const history = await get(
      `/api/history/period/${since}?filter_entity_id=${entity.entity_id}&significant_changes_only=0`
    );
    // The first item is the state already in place at `since`.
    rows[name] = history[0].length - 1;
  }
  expect(rows).toEqual({ alarms: 0, statistics: 0, started: 0 });
  expect(watched.started.attributes.device_class).toBe('timestamp');
  expect(Number.isNaN(Date.parse(watched.started.state))).toBe(false);
});
