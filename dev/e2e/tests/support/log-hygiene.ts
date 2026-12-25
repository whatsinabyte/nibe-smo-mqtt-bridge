import * as fs from 'fs';

/**
 * Finds the WARNING and ERROR lines in a run's bridge logs that nobody
 * expects.
 *
 * The project's rule is that WARNING and ERROR mean someone has to act; what
 * is expected or documented behaviour logs at INFO or DEBUG. Over a whole run
 * the bridge is restarted, starved of its controller and given odd input on
 * purpose, so some of those lines are expected — each of those sits in
 * log-allowlist.json with the reason it is allowed. Anything else is either a
 * defect, or a line logged at too high a level.
 */

export interface AllowedLine {
  /** Regular expression, matched against the message after the logger name. */
  pattern: string;
  /** Why this line is expected during an e2e run. */
  why: string;
}

export interface LogLine {
  level: 'WARNING' | 'ERROR';
  logger: string;
  message: string;
}

export interface Finding {
  level: 'WARNING' | 'ERROR';
  logger: string;
  /** The message with its numbers replaced, so repeats group together. */
  template: string;
  count: number;
  example: string;
}

const LINE = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+ \[(WARNING|ERROR) {1,}\] ([\w.]+): (.*)$/;

/** The WARNING and ERROR lines of a log. A line the log collector fetched
 * twice (its windows overlap) counts once. */
export function parseLines(text: string): LogLine[] {
  const seen = new Set<string>();
  const out: LogLine[] = [];
  for (const raw of text.split('\n')) {
    const m = LINE.exec(raw);
    if (!m || seen.has(raw)) continue;
    seen.add(raw);
    out.push({ level: m[1] as LogLine['level'], logger: m[2], message: m[3] });
  }
  return out;
}

export function loadAllowList(file: string): AllowedLine[] {
  return JSON.parse(fs.readFileSync(file, 'utf-8')).allowed ?? [];
}

export function isAllowed(line: LogLine, allowed: AllowedLine[]): boolean {
  return allowed.some((a) => new RegExp(a.pattern).test(line.message));
}

function templateOf(message: string): string {
  return message.replace(/\d+(\.\d+)?/g, '#').slice(0, 160);
}

/** The unexpected lines, grouped by what they say. */
export function unexpected(lines: LogLine[], allowed: AllowedLine[]): Finding[] {
  const groups = new Map<string, Finding>();
  for (const line of lines) {
    if (isAllowed(line, allowed)) continue;
    const template = templateOf(line.message);
    const key = `${line.level}|${line.logger}|${template}`;
    const found = groups.get(key);
    if (found) found.count += 1;
    else
      groups.set(key, {
        level: line.level,
        logger: line.logger,
        template,
        count: 1,
        example: line.message.slice(0, 300),
      });
  }
  return [...groups.values()].sort((a, b) => b.count - a.count);
}

export function formatFindings(findings: Finding[]): string {
  if (findings.length === 0) return 'Log hygiene: no unexpected WARNING or ERROR lines.';
  const lines = [`Log hygiene: ${findings.length} kind(s) of unexpected WARNING/ERROR line:`];
  for (const f of findings) lines.push(`  ${String(f.count).padStart(4)} × ${f.level} ${f.logger}: ${f.example}`);
  lines.push(
    'Each is a defect, a line logged at too high a level, or expected behaviour that belongs in',
    'tests/support/log-allowlist.json with its reason.'
  );
  return lines.join('\n');
}

/** A WARNING or ERROR line of Home Assistant's own log, as the MQTT discovery
 * code writes it: `2026-12-26 00:30:00.123 WARNING (MainThread) [logger] text`. */
const HA_LINE = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+ (WARNING|ERROR) \([^)]*\) \[([\w.]+)\] (.*)$/;

/**
 * The WARNING and ERROR lines of Home Assistant's log that its MQTT
 * integration wrote (a discovery config it rejected, a payload it could not
 * parse). Everything else Home Assistant logs is its own business: the
 * harness image runs offline and loads integrations that complain about it.
 */
export function parseHaMqttLines(text: string): LogLine[] {
  const seen = new Set<string>();
  const out: LogLine[] = [];
  for (const raw of text.split('\n')) {
    const m = HA_LINE.exec(raw);
    if (!m || !m[2].startsWith('homeassistant.components.mqtt') || seen.has(raw)) continue;
    seen.add(raw);
    out.push({ level: m[1] as LogLine['level'], logger: m[2], message: m[3] });
  }
  return out;
}

/** Secrets worth looking for: the values in an options file whose key names a
 * credential, if they are long enough to be recognisable in a log ("dev" is
 * not). */
export function secretsFromOptions(options: Record<string, unknown>): { name: string; value: string }[] {
  return Object.entries(options)
    .filter(([k, v]) => /password|token|secret|api_key/i.test(k) && typeof v === 'string' && v.length >= 8)
    .map(([k, v]) => ({ name: k, value: v as string }));
}

/** Which of the secrets appear in the text, and how often. The secret itself
 * is never part of the answer: the report lands in a log. */
export function secretLeaks(text: string, secrets: { name: string; value: string }[]): { name: string; count: number }[] {
  const out: { name: string; count: number }[] = [];
  for (const s of secrets) {
    const count = text.split(s.value).length - 1;
    if (count > 0) out.push({ name: s.name, count });
  }
  return out;
}

/** Lines that print a credential next to its name ("password: hunter22"),
 * whatever its value. A line that masks it (***, <redacted>) doesn't count. */
const NAMED_SECRET = /(password|passwd|secret|api_key|token)["']?\s*[:=]\s*["']?(?!\*|<|\[|none\b|null\b|true\b|false\b|set\b|missing\b)[^\s"',}]{3,}/i;

export function namedSecretLines(text: string): string[] {
  return text.split('\n').filter((l) => NAMED_SECRET.test(l));
}
