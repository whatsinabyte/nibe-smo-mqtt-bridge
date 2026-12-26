import { expect, request as pwRequest } from '@playwright/test';
import * as fs from 'fs';
import * as path from 'path';
import { haWs, HA_URL, readRetained } from './stack';

/** What the bridge's entities should look like when it is healthy. */

// The dump the mock controller serves: MOCK_DUMP (a path relative to dev/e2e, as
// docker-compose reads it) when a pass uses another model's data, else the
// reference dump.
const REFERENCE_DUMP = process.env.MOCK_DUMP
  ? path.resolve(__dirname, '..', '..', process.env.MOCK_DUMP)
  : path.join(__dirname, '..', '..', '..', '..', 'reference-dumps', 'all_points_en.json');
// What a register reads when its sensor is not fitted or nothing was ever set:
// the "not available" of its own size (the bridge's own table, in
// nibe_entity_manager.py), which the bridge publishes as unavailable. The
// manual hourly prices (points 26817-26840) read the s32 maximum when unset.
const NOT_AVAILABLE_BY_SIZE: Record<string, number> = {
  s8: -128,
  u8: 255,
  s16: -32768,
  u16: 65535,
  s32: -2147483648,
  u32: 4294967295,
};
const UNSET_AT_MAX = { from: 26817, to: 26840, value: 2147483647 };

/** The points the mock serves as "not available": unavailable is right for them. */
export function notAvailablePoints(): Set<number> {
  const dump = JSON.parse(fs.readFileSync(REFERENCE_DUMP, 'utf-8'));
  const out = new Set<number>();
  for (const p of Object.values<any>(dump)) {
    const id = p.metadata.variableId;
    const raw = p.value?.integerValue;
    if (raw === NOT_AVAILABLE_BY_SIZE[p.metadata.variableSize]) out.add(id);
    // A writable register whose value lies outside the range the controller
    // itself gives for it is shown as unavailable rather than as a misleading
    // value (an unused heating zone reads 0 in a 5-35 degree range).
    const m = p.metadata;
    if (m.modbusRegisterType === 'MODBUS_HOLDING_REGISTER' && m.minValue < m.maxValue && (raw < m.minValue || raw > m.maxValue)) out.add(id);
    if (id >= UNSET_AT_MAX.from && id <= UNSET_AT_MAX.to && raw === UNSET_AT_MAX.value) out.add(id);
  }
  return out;
}

export async function allStates(token: string): Promise<Array<{ entity_id: string; state: string }>> {
  const ctx = await pwRequest.newContext();
  const resp = await ctx.get(`${HA_URL}/api/states`, { headers: { Authorization: `Bearer ${token}` } });
  expect(resp.ok()).toBeTruthy();
  const body = await resp.json();
  await ctx.dispose();
  return body;
}

/** point id → entity id, for the bridge's entities that are not disabled. */
export async function liveEntities(token: string): Promise<Map<number, string>> {
  const [resp] = await haWs(token, [{ type: 'config/entity_registry/list' }]);
  const out = new Map<number, string>();
  for (const e of resp.result ?? []) {
    const m = /^nibe_(\d+)$/.exec(e.unique_id ?? '');
    if (m && !e.disabled_by) out.set(Number(m[1]), e.entity_id);
  }
  return out;
}

/** The points the bridge has enabled, from its own retained list. */
export function enabledPoints(): number[] {
  const raw = readRetained('nibe/browser/enabled_state');
  return raw ? (JSON.parse(raw).enabled_points ?? []) : [];
}

/** The enabled points whose entity has no value: missing or unavailable,
 * except a point the controller itself reports as not available. */
export async function withoutValue(token: string, enabled: number[], _seen?: Map<number, string>): Promise<string[]> {
  // The entities are read again on every call: a caller polling this with the
  // map it read once would wait for entities that had long since appeared.
  const live = await liveEntities(token);
  const notFitted = notAvailablePoints();
  const byId = new Map((await allStates(token)).map((s) => [s.entity_id, s.state]));
  return enabled
    .filter((p) => !notFitted.has(p))
    .map((p) => ({ point: p, entity: live.get(p), state: live.has(p) ? byId.get(live.get(p)!) : undefined }))
    .filter((e) => e.state === undefined || e.state === 'unavailable')
    .map((e) => `${e.point} ${e.entity ?? 'no entity'}: ${e.state ?? 'missing'}`);
}

/** Plain input-register points with a real value that the bridge has not enabled. */
export function unenabledSensors(count: number): number[] {
  const dump = JSON.parse(fs.readFileSync(REFERENCE_DUMP, 'utf-8'));
  const enabled = new Set(enabledPoints());
  const notFitted = notAvailablePoints();
  return Object.values<any>(dump)
    .filter((p) => p.metadata.modbusRegisterType === 'MODBUS_INPUT_REGISTER')
    .map((p) => p.metadata.variableId as number)
    .filter((id) => !enabled.has(id) && !notFitted.has(id))
    .sort((a, b) => a - b)
    .slice(0, count);
}
