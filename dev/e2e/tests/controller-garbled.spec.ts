import { test, expect } from '@playwright/test';
import { execSync } from 'child_process';
import { readToken } from './support/ha-login';
import { entityFor, haState, mock, mqttPublish } from './support/dynamic-scenarios';
import { enabledPoints } from './support/health';
import { BRIDGE_CONTAINER, bridgeLogsSince, setMockValue } from './support/stack';

/**
 * A controller that answers badly is survived, and the bridge picks up again
 * when it answers well.
 *
 * controller-flapping covers a controller that is away, and one that answers
 * with an HTTP 500. A real controller, or the network between it and the
 * bridge, also fails in quieter ways: a proxy's HTML error page where JSON
 * should be, a body cut off by a dropped connection, an answer that arrives
 * after the client has given up (its timeout is 30 s). Each is injected for
 * one bulk fetch through the mock's /mock-control/fail, and each must leave
 * the bridge running, with no traceback, and a value changed on the controller
 * afterwards must reach Home Assistant.
 */

const POINT = 32341; // a °C setpoint, divisor 10

const KINDS: { kind: string; delay?: number }[] = [
  { kind: 'garbage' },
  { kind: 'truncated' },
  { kind: 'slow', delay: 35 },
];

test('a controller answering with garbage, half a body or too late is survived', async () => {
  test.setTimeout(900_000);
  const token = readToken();
  const enabledBefore = enabledPoints().includes(POINT);
  const entity = await entityFor(token, POINT);
  let value = 200;

  try {
    for (const { kind, delay } of KINDS) {
      const since = new Date().toISOString();
      await mock('/mock-control/fail', { count: 1, kind, delay: delay ?? 0 });

      // Let the bridge run into it, then show it a good answer with a new value.
      await new Promise((r) => setTimeout(r, 60_000));
      value += 10;
      await setMockValue(POINT, value);

      await expect
        .poll(() => haState(token, entity), {
          timeout: 180_000,
          intervals: [5_000],
          message: `${kind}: the new value never reached Home Assistant`,
        })
        .toBe(String(value / 10));

      const state = execSync(`docker inspect -f '{{.State.Status}}' ${BRIDGE_CONTAINER}`, { encoding: 'utf-8' }).trim();
      expect(state, `${kind}: the bridge is not running`).toBe('running');
      expect(bridgeLogsSince(since), `${kind}: a traceback was printed`).not.toContain('Traceback (most recent call last)');
    }
  } finally {
    await mock('/mock-control/fail', { count: 0 });
    await setMockValue(POINT, 210);
    // As found: a point this test enabled is left enabled for the next spec to trip over.
    if (!enabledBefore) mqttPublish('homeassistant/text/nibe_disable_entity/set', String(POINT));
  }
});
