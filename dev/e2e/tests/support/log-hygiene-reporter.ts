import type { FullResult, Reporter } from '@playwright/test/reporter';
import * as fs from 'fs';
import * as path from 'path';
import { BRIDGE_LOG_DIR } from './bridge-log-reporter';
import { formatFindings, loadAllowList, parseLines, unexpected } from './log-hygiene';

export const ALLOWLIST_FILE = path.join(__dirname, 'log-allowlist.json');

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
    const text = formatFindings(findings);
    console.log(`\n${text}`);
    fs.writeFileSync(path.join(BRIDGE_LOG_DIR, 'log-hygiene.txt'), `${text}\n`);
    if (process.env.E2E_LOG_HYGIENE === 'enforce' && findings.length > 0 && result.status === 'passed') {
      return { status: 'failed' };
    }
  }

  printsToStdio(): boolean {
    return false;
  }
}
