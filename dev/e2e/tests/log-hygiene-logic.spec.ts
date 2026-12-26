import { test, expect } from '@playwright/test';
import * as fs from 'fs';
import { ALLOWLIST_FILE } from './support/log-hygiene-reporter';
import { formatFindings, loadAllowList, parseLines, unexpected } from './support/log-hygiene';

/**
 * The scanner behind the whole-run log check (support/log-hygiene.ts): what it
 * reads, what it lets through and how it groups the rest. It needs no stack.
 */

const line = (level: string, logger: string, message: string, t = '12:00:00.000') =>
  `2026-12-25 ${t} [${level.padEnd(8)}] ${logger}: ${message}`;

test('only WARNING and ERROR lines are read, and a line fetched twice counts once', () => {
  const log = [
    line('INFO', 'nibe.startup', 'Bridge ready'),
    line('DEBUG', 'nibe.api', 'poll'),
    line('WARNING', 'nibe.api', 'Request failed'),
    line('WARNING', 'nibe.api', 'Request failed'),
    line('ERROR', 'nibe.discovery', 'Initial discovery failed', '12:00:01.000'),
    'Traceback (most recent call last):',
  ].join('\n');
  const lines = parseLines(log);
  expect(lines.map((l) => `${l.level} ${l.logger}`)).toEqual(['WARNING nibe.api', 'ERROR nibe.discovery']);
});

test('an allowed line is let through, the rest is grouped by what it says', () => {
  const lines = parseLines(
    [
      line('WARNING', 'nibe.startup', 'TLS: Certificate verification disabled (self-signed cert).'),
      line('WARNING', 'nibe.api', 'Request to https://x/points failed after 3 tries', '12:00:01.000'),
      line('WARNING', 'nibe.api', 'Request to https://x/points failed after 5 tries', '12:00:02.000'),
      line('ERROR', 'nibe.mqtt', 'Publish refused', '12:00:03.000'),
    ].join('\n')
  );
  const found = unexpected(lines, [{ pattern: '^TLS: ', why: 'self-signed' }]);
  expect(found.map((f) => [f.level, f.count])).toEqual([
    ['WARNING', 2],
    ['ERROR', 1],
  ]);
  expect(formatFindings(found)).toContain('2 × WARNING nibe.api');
  expect(formatFindings([])).toContain('no unexpected');
});

test('every allow-list entry compiles and says why it is allowed', () => {
  const allowed = loadAllowList(ALLOWLIST_FILE);
  expect(allowed.length).toBeGreaterThan(0);
  for (const a of allowed) {
    expect(() => new RegExp(a.pattern), a.pattern).not.toThrow();
    expect(a.why.length, `${a.pattern} needs a reason`).toBeGreaterThan(10);
  }
  expect(fs.existsSync(ALLOWLIST_FILE)).toBe(true);
});
