import type { FullResult, Reporter } from '@playwright/test/reporter';
import * as fs from 'fs';
import * as path from 'path';
import { BRIDGE_LOG_DIR } from './bridge-log-reporter';
import { execSync } from 'child_process';
import {
  formatFindings,
  loadAllowList,
  namedSecretLines,
  parseHaMqttLines,
  parseLines,
  secretLeaks,
  secretsFromOptions,
  unexpected,
} from './log-hygiene';
import { stackEnv, stackFor } from './stacks';

export const ALLOWLIST_FILE = path.join(__dirname, 'log-allowlist.json');
export const HA_ALLOWLIST_FILE = path.join(__dirname, 'ha-log-allowlist.json');
const E2E_DIR = path.join(__dirname, '..', '..');

/**
 * After the run: lists the bridge's WARNING and ERROR lines that
 * log-allowlist.json doesn't explain (see log-hygiene.ts).
 *
 * It only reports unless E2E_LOG_HYGIENE=enforce, which fails an otherwise
 * passing run — meant for the full suite (the nightly run), where the
 * allow-list was calibrated.
 *
 * Listed after the bridge log reporter, whose onEnd fetches the last lines.
 */
export default class LogHygieneReporter implements Reporter {
  private startedAt = 0;

  onBegin(): void {
    this.startedAt = Date.now();
  }

  onEnd(result: FullResult): { status: FullResult['status'] } | void {
    // Only the logs this run wrote: the directory also holds the logs of
    // stacks an earlier run used and this one did not.
    const written = (f: string) => fs.statSync(path.join(BRIDGE_LOG_DIR, f)).mtimeMs >= this.startedAt - 5_000;
    const logs = fs.existsSync(BRIDGE_LOG_DIR)
      ? fs
          .readdirSync(BRIDGE_LOG_DIR)
          .filter((f) => f.endsWith('-bridge.log') && !f.endsWith('.prev.log') && written(f))
      : [];
    const lines = logs.flatMap((f) => parseLines(fs.readFileSync(path.join(BRIDGE_LOG_DIR, f), 'utf-8')));
    const findings = unexpected(lines, loadAllowList(ALLOWLIST_FILE));
    const haText = this.homeAssistantLogs();
    const haFindings = unexpected(parseHaMqttLines(haText), loadAllowList(HA_ALLOWLIST_FILE));
    const leaks = this.leaks(logs, haText);
    const text = [
      formatFindings(findings),
      formatFindings(haFindings).replace('Log hygiene:', "Home Assistant's MQTT log:").replace('log-allowlist.json', 'ha-log-allowlist.json'),
      leaks.length === 0 ? 'Secrets in the logs: none found.' : `Secrets in the logs:\n${leaks.map((l) => `  ${l}`).join('\n')}`,
    ].join('\n');
    console.log(`\n${text}`);
    fs.writeFileSync(path.join(BRIDGE_LOG_DIR, 'log-hygiene.txt'), `${text}\n`);
    if (
      process.env.E2E_LOG_HYGIENE === 'enforce' &&
      (findings.length > 0 || haFindings.length > 0 || leaks.length > 0) &&
      result.status === 'passed'
    ) {
      return { status: 'failed' };
    }
  }

  /** What Home Assistant logged since the run began, on each stack in it. */
  private homeAssistantLogs(): string {
    const since = new Date(this.startedAt - 5_000).toISOString();
    const forced = process.env.E2E_STACK;
    const indexes = forced ? [Number(forced)] : [...Array(Number(process.env.E2E_STACKS || 1)).keys()];
    return indexes
      .map((i) => {
        try {
          return execSync(`docker logs --since ${since} ${stackEnv(stackFor(i)).HA_CONTAINER} 2>&1`, {
            encoding: 'utf-8',
            maxBuffer: 256 * 1024 * 1024,
          });
        } catch {
          return ''; // container gone
        }
      })
      .join('\n');
  }

  /** Credentials that ended up in a log, named but never quoted. */
  private leaks(bridgeLogs: string[], haText: string): string[] {
    const text = bridgeLogs.map((f) => fs.readFileSync(path.join(BRIDGE_LOG_DIR, f), 'utf-8')).join('\n');
    const secrets = secretsFromOptions(JSON.parse(fs.readFileSync(path.join(E2E_DIR, 'bridge', 'options.json'), 'utf-8')));
    const forced = process.env.E2E_STACK;
    const indexes = forced ? [Number(forced)] : [...Array(Number(process.env.E2E_STACKS || 1)).keys()];
    for (const i of indexes) {
      const file = path.join(E2E_DIR, stackFor(i).seedOut, 'token.txt');
      if (fs.existsSync(file)) secrets.push({ name: `Home Assistant token (stack ${i})`, value: fs.readFileSync(file, 'utf-8').trim() });
    }
    const out = secretLeaks(`${text}\n${haText}`, secrets).map((l) => `${l.count} × the value of ${l.name}`);
    const named = namedSecretLines(text);
    if (named.length > 0) out.push(`${named.length} bridge log line(s) print a credential next to its name (grep the bridge logs for password, token and secret)`);
    return out;
  }

  printsToStdio(): boolean {
    return false;
  }
}
