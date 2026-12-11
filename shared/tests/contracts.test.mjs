import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import Ajv2020 from 'ajv/dist/2020.js';
import addFormats from 'ajv-formats';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const contracts = path.resolve(root, '..', 'contracts');
const ajv = new Ajv2020({ strict: false, allErrors: true });
addFormats(ajv);

async function validator(name) {
  const schema = JSON.parse(await readFile(path.join(contracts, name), 'utf-8'));
  return ajv.compile(schema);
}

test('SSE fixtures validate against the SSE contract', async () => {
  const validate = await validator('sse-events.schema.json');
  const fixtures = [
    { event: 'model', model: 'mock' },
    { event: 'thinking_start' },
    { event: 'thinking_delta', delta: 'plan' },
    { event: 'thinking_end' },
    { event: 'text_delta', delta: 'ok' },
    { event: 'tool_start', id: 't1', toolName: 'tool_get_temperature_supervision', command: '{}' },
    { event: 'tool_end', id: 't1', durationMs: 12, duration: 'took 0.0s' },
    { event: 'experiment_run', run_id: '20261126_213012' },
    { event: 'ui_request', id: 'r1', method: 'confirm', title: 'Start?', message: '60 °C' },
    { event: 'error', error: 'boom' },
    { event: 'done' },
  ];
  for (const fixture of fixtures) {
    assert.ok(validate(fixture), `invalid SSE payload: ${JSON.stringify(validate.errors)} ${JSON.stringify(fixture)}`);
  }
});

test('temperature result, supervision and device capability fixtures validate', async () => {
  const result = await validator('temperature-control-result.schema.json');
  assert.ok(result({
    run_id: '20261126_213012', target_c: 70, stop_reason: 'completed',
    target_reached: true, target_reached_any: true, target_reached_final: true,
    target_held: false, target_held_final: true, target_held_stable: false,
    hold_band_c: 2, hold_max_deviation_c: 5.3, power_cap_saturated: true,
    finalization_sec: 1.16, report_finalized: true,
  }), JSON.stringify(result.errors));

  const supervision = await validator('supervision.schema.json');
  assert.ok(supervision({
    running: true, phase: 'ramp', target_c: 70, window_sec: 20, sample_count: 4,
    flags: { tracking_error_high: false, power_cap_saturated: false },
  }), JSON.stringify(supervision.errors));

  const observation = await validator('observation-health.schema.json');
  assert.ok(observation({
    overall: 'degraded', cam_id: 'cam2', run_id: '20260101_010101',
    checked_at: '2026-01-01T01:01:01Z',
    camera: { cam_id: 'cam2', connected: false, streaming: false, has_frame: false,
      frame_age_sec: null, reasons: ['cam2 is not streaming'] },
    vlm: { configured: true, provider: '1', model: 'qwen', base_url: 'http://vlm',
      last_read_c: null, valid: false, last_error: null, reasons: [] },
    monitor: { running: false, plan_id: null, batch_id: null, sample_interval: 10 },
    chart: { available: false, reasons: ['no run_id supplied'] },
    reasons: ['cam2 is not streaming'],
  }), JSON.stringify(observation.errors));

  const device = await validator('device-capability.schema.json');
  assert.ok(device({
    device_id: 'psu-1', kind: 'power_supply', adapter: 'mp711057',
    capabilities: [
      { name: 'set_current', unit: 'A', min: 0, max: 10, modes: ['CC', 'CV'] },
      { name: 'read_vi', read_only: true },
    ],
    constraints: { max_voltage_v: 30, max_power_w: 300 },
  }), JSON.stringify(device.errors));
});
