import { test, expect, request as pwRequest } from '@playwright/test';
import { execSync } from 'child_process';
import * as path from 'path';
import {
  E2E_DIR,
  FAKE_SUPERVISOR_TOKEN,
  DEFAULT_BRIDGE_ENV,
  haNow,
  recreateBridge,
  savedMenuDashboardText,
  savedMenuDashboardMtime,
  setMockValue,
} from './support/stack';

/**
 * Which menus the Menus dashboard shows for which kind of system.
 *
 * Each scenario brings up the mock controller as one kind of system (its
 * dump, product name and the two type codes), puts the bridge in `menus`
 * mode through the fake Supervisor, and reads the saved dashboard from Home
 * Assistant's own storage. A menu tagged with a family in menu_structure.yaml
 * must have its "Menu <id>" heading on the dashboard for that family and not
 * for the other; with the family unknown nothing is filtered.
 *
 * On demand only (like the rest of this harness), not part of CI or the
 * nightly run. Run just this spec with:
 *   ./run.sh -- tests/menus-by-system.spec.ts
 *
 * One menu per tag, ids as in menu_structure.yaml:
 *   4.11.3  Fan de-icing                (family: air_water)
 *   7.2.25  NIBE PVT source             (family: water_water)
 *   7.1.2.2 ground-source settings      (family: water_water)
 *   7.2.11  ERS heat exchanger          (no accessory_flags: always shown)
 *   S135    a row of 7.2.13             (accessory_flags: only once an S135 is added)
 *   pool    rows of 3.1.12              (accessory_flags: only once pool 1 / pool 2 is added)
 *
 * A scenario can also change values while the bridge keeps running (`then`),
 * to check that the dashboard follows without a restart.
 */

const AIR_WATER_ONLY = ['4.11.3'];
const GROUND_SOURCE_ONLY = ['7.2.25', '7.1.2.2'];

// 7.2.11 Vent. heat exchanger (ERS) is never gated: the ERS has more than one
// version, each with its own add switches.
const ERS_MENU = '7.2.11';
// A row of 7.2.13 Exhaust Air Module (S135) that is only on the dashboard once
// an S135 is added (flag 5184, accessory_flags in menu_structure.yaml); the
// menu heading is there either way. "text:" matches the dashboard's text.
const S135_ROW = 'text:Defrosting sensor (S135-BT76';

// The pool 1 and pool 2 compressor rows of heat pump 1 in the statistics menu
// 3.1.12: on the dashboard only while the pool accessory is switched on (flags
// 4538 and 4537); the rest of that menu is there either way.
const POOL_ROW = 'text:Compressor total time pool, heat pump 1';
const POOL2_ROW = 'text:Compressor total time pool 2, heat pump 1';

const S40_DUMP = '../../reference-dumps/all_points_en.json';
const S1155_DUMP = '../../reference-dumps/all_points_en_s1155_issue82.json';

interface Scenario {
  name: string;
  dump: string;
  /** What the API reports as the product name; empty = none reported. */
  productName: string;
  /** Overrides for the type codes (2527 controller, 2471 heat pump). */
  codes?: Record<number, number>;
  /** The bridge's options file; debug mode shows every menu. */
  options?: string;
  shown: string[];
  hidden: string[];
  /** Changes made while the bridge keeps running, each with the menus that
   * must then be on the dashboard: the dashboard has to follow by itself. */
  then?: { codes: Record<number, number>; shown: string[]; hidden: string[] }[];
}

const SCENARIOS: Scenario[] = [
  {
    name: 'SMO S40 with an S2125 shows the air/water menus only',
    dump: S40_DUMP,
    productName: 'SMO S40',
    // The ERS menu is always there; the S135 rows only once an S135 is added.
    shown: [...AIR_WATER_ONLY, ERS_MENU],
    hidden: [...GROUND_SOURCE_ONLY, S135_ROW, POOL_ROW, POOL2_ROW],
  },
  {
    name: 'S1155 ground source shows the ground-source menus only',
    dump: S1155_DUMP,
    productName: 'S1155',
    shown: GROUND_SOURCE_ONLY,
    hidden: AIR_WATER_ONLY,
  },
  {
    name: 'adding an S135 (flag 5184) shows its rows',
    dump: S40_DUMP,
    productName: 'SMO S40',
    codes: { 5184: 1 },
    shown: [...AIR_WATER_ONLY, ERS_MENU, S135_ROW],
    hidden: GROUND_SOURCE_ONLY,
  },
  {
    // The flag changes on a running bridge: no restart in between.
    name: 'the S135 rows follow the flag while the bridge runs',
    dump: S40_DUMP,
    productName: 'SMO S40',
    shown: AIR_WATER_ONLY,
    hidden: [S135_ROW],
    then: [
      { codes: { 5184: 1 }, shown: [S135_ROW], hidden: [] },
      { codes: { 5184: 0 }, shown: [], hidden: [S135_ROW] },
    ],
  },
  {
    name: 'debug mode shows every menu on an air/water system',
    dump: S40_DUMP,
    productName: 'SMO S40',
    options: './bridge/options-menus-debug.json',
    shown: [...AIR_WATER_ONLY, ...GROUND_SOURCE_ONLY, ERS_MENU, S135_ROW, POOL_ROW, POOL2_ROW],
    hidden: [],
  },
  {
    name: 'adding pool 1 (flag 4538) shows the pool 1 rows and not the pool 2 rows',
    dump: S40_DUMP,
    productName: 'SMO S40',
    codes: { 4538: 1 },
    shown: [...AIR_WATER_ONLY, POOL_ROW],
    hidden: [POOL2_ROW],
  },
  {
    name: 'the pool rows follow the flags while the bridge runs',
    dump: S40_DUMP,
    productName: 'SMO S40',
    shown: AIR_WATER_ONLY,
    hidden: [POOL_ROW, POOL2_ROW],
    then: [
      { codes: { 4538: 1, 4537: 1 }, shown: [POOL_ROW, POOL2_ROW], hidden: [] },
      { codes: { 4538: 0 }, shown: [POOL2_ROW], hidden: [POOL_ROW] },
    ],
  },
  {
    // No name and codes that match nothing: the family stays unknown, and an
    // unknown family filters nothing.
    name: 'an unrecognised system shows every menu',
    dump: S40_DUMP,
    productName: '',
    codes: { 2527: 0, 2471: 0 },
    shown: [...AIR_WATER_ONLY, ...GROUND_SOURCE_ONLY],
    hidden: [],
  },
];

/** Recreate the mock controller as another system (its own dump and name). */
function recreateMock(dump: string, productName: string): void {
  execSync('docker compose up -d --no-deps --force-recreate mock-nibe-api', {
    cwd: E2E_DIR,
    env: { ...process.env, MOCK_DUMP: path.normalize(dump), MOCK_PRODUCT_NAME: productName },
    stdio: 'ignore',
  });
}

async function waitForMock(): Promise<void> {
  const ctx = await pwRequest.newContext({ ignoreHTTPSErrors: true });
  try {
    await expect
      .poll(
        async () => {
          try {
            return (await ctx.get(`${process.env.MOCK_API_URL}/mock-control/last-request`)).ok();
          } catch {
            return false; // still starting: the connection is refused or dropped
          }
        },
        { timeout: 60_000, message: 'the mock controller did not come back after being recreated' }
      )
      .toBe(true);
  } finally {
    await ctx.dispose();
  }
}

/** Wait for a dashboard saved after `since` that shows `shown` and not
 * `hidden`. It may be regenerated once more while the entities of the
 * scenario's points settle, so the outcome is polled, not read once. */
async function expectMenus(
  since: number,
  shown: string[],
  hidden: string[],
  label: string
): Promise<void> {
  await expect
    .poll(
      () => {
        if (savedMenuDashboardMtime() < since) return 'no dashboard saved yet';
        const text = savedMenuDashboardText();
        if (text.length < 10_000) return 'dashboard still empty';
        const has = (id: string) =>
          id.startsWith('text:') ? text.includes(id.slice(5)) : text.includes(`Menu ${id} `);
        const wrong = [
          ...shown.filter((id) => !has(id)).map((id) => `menu ${id} missing`),
          ...hidden.filter(has).map((id) => `menu ${id} should be hidden`),
        ];
        return wrong.length ? wrong.join(', ') : 'ok';
      },
      { timeout: 300_000, intervals: [5_000], message: `wrong menus for: ${label}` }
    )
    .toBe('ok');
}

test.describe.configure({ mode: 'serial' });

test.afterAll(async () => {
  // Back to the harness default (S40 dump, essential mode, no Supervisor).
  recreateMock(S40_DUMP, 'SMO S40');
  await waitForMock();
  await recreateBridge(DEFAULT_BRIDGE_ENV);
});

for (const scenario of SCENARIOS) {
  test(scenario.name, async () => {
    test.setTimeout(600_000);
    recreateMock(scenario.dump, scenario.productName);
    await waitForMock();
    for (const [point, value] of Object.entries(scenario.codes ?? {})) {
      await setMockValue(point, value);
    }

    const recreatedAt = haNow();
    await recreateBridge({
      BRIDGE_OPTIONS: scenario.options ?? './bridge/options-menus.json',
      BRIDGE_SUPERVISOR_TOKEN: FAKE_SUPERVISOR_TOKEN,
    });

    await expectMenus(recreatedAt, scenario.shown, scenario.hidden, scenario.name);

    for (const step of scenario.then ?? []) {
      const changedAt = haNow();
      for (const [point, value] of Object.entries(step.codes)) {
        await setMockValue(point, value);
      }
      await expectMenus(
        changedAt,
        step.shown,
        step.hidden,
        `${scenario.name}, after ${JSON.stringify(step.codes)}`
      );
    }
  });
}
