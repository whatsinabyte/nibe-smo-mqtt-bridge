import { test, expect } from '@playwright/test';
import * as fs from 'fs';
import * as path from 'path';
import { readToken } from './support/ha-login';
import { mqttPublish } from './support/dynamic-scenarios';
import { bridgeEnabled, DEFAULT_BRIDGE_ENV, pointEntityId, recreateBridge } from './support/stack';
import { allStates } from './support/health';

/**
 * A value label reaches Home Assistant in the configured language, for each
 * of a spread of languages.
 *
 * translation.spec.ts proves it for Dutch. The translations are one file per
 * language, and what is wrong in one is wrong in none of the others: a key
 * that is missing falls back to English without a word, a file that fails to
 * load does the same, and a script other than Latin is where an encoding slip
 * would show. The label that point 3292 shows for its value 30 ("Active") is
 * read from each language's own file and compared with what Home Assistant
 * ends up showing, so the expectation cannot drift from the translations.
 *
 * English, Dutch (the harness's own), German, Bulgarian (Cyrillic) and
 * Norwegian are enough to cover the paths; each is a bridge restart.
 */

const LANGUAGES = ['en', 'nl', 'de', 'bg', 'no'];
const POINT = 3292; // "Operating mode Smart Price Adaption"; reads 30, which the bridge names "Active"
const TRANSLATIONS = path.join(__dirname, '..', '..', '..', 'translations');
const BRIDGE_DIR = path.join(__dirname, '..', 'bridge');

/** What a language file calls "Active", or "Active" itself for English. */
function activeIn(language: string): string {
  if (language === 'en') return 'Active';
  const text = fs.readFileSync(path.join(TRANSLATIONS, `${language}.yaml`), 'utf-8');
  const block = text.slice(text.indexOf('\nvalue_mappings:'));
  const m = /^ {2}Active: *(.+?) *$/m.exec(block);
  if (!m) throw new Error(`${language}.yaml has no value mapping for "Active"`);
  return m[1].replace(/^(["'])(.*)\1$/, '$2');
}

test('a value label is shown in each configured language', async () => {
  test.setTimeout(1_200_000);
  const token = readToken();
  const base = JSON.parse(fs.readFileSync(path.join(BRIDGE_DIR, 'options.json'), 'utf-8'));
  const written: string[] = [];
  const wasEnabled = bridgeEnabled(POINT);
  const shown: Record<string, string> = {};

  try {
    for (const language of LANGUAGES) {
      const file = path.join(BRIDGE_DIR, `options-tmp-lang-${language}.json`);
      fs.writeFileSync(file, JSON.stringify({ ...base, language }, null, 2));
      written.push(file);
      await recreateBridge({ ...DEFAULT_BRIDGE_ENV, BRIDGE_OPTIONS: `./bridge/options-tmp-lang-${language}.json` });
      if (!bridgeEnabled(POINT)) mqttPublish('homeassistant/text/nibe_enable_entity/set', String(POINT));

      const expected = activeIn(language);
      let entity = '';
      await expect
        .poll(async () => (entity = (await pointEntityId(token, POINT)) ?? ''), { timeout: 90_000 })
        .not.toBe('');
      await expect
        .poll(async () => {
          shown[language] = (await allStates(token)).find((s) => s.entity_id === entity)?.state ?? 'missing';
          return shown[language];
        }, { timeout: 120_000, message: `${language}: point ${POINT} did not show "${expected}"` })
        .toBe(expected);
    }
    // The point of a matrix: the languages really differ from each other.
    expect(new Set(Object.values(shown)).size, `labels were the same across languages: ${JSON.stringify(shown)}`).toBeGreaterThan(2);
  } finally {
    for (const file of written) fs.rmSync(file, { force: true });
    await recreateBridge(DEFAULT_BRIDGE_ENV);
    if (!wasEnabled) mqttPublish('homeassistant/text/nibe_disable_entity/set', String(POINT));
  }
});
