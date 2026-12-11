#!/usr/bin/env node
/**
 * Live agent evaluation harness (real chat model + mock Lab OS backend).
 *
 * This is NOT part of the normal unit-test run and needs the configured
 * OpenAI-compatible chat provider. It starts a mock Lab OS server, starts the
 * real agent server against it, sends one thermal prompt, answers the UI
 * confirmations, and records which tools the agent chose.
 *
 * Usage:
 *   node tests/agent_eval_live.mjs [--scenario fan|blind_cooling|power_cap|psu_loss|undershoot|normal] [--model ID] [--provider ID]
 */
import { createServer } from 'node:http';
import { once } from 'node:events';
import { spawn } from 'node:child_process';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const arg = (name, fallback) => {
  const index = process.argv.indexOf(name);
  return index >= 0 ? process.argv[index + 1] : fallback;
};
const scenarioName = arg('--scenario', 'fan');
const requestedModel = arg('--model', '');
const requestedProvider = arg('--provider', '');

const fixtures = {
  fan: {
    result: {
      run_id: '20990101_000000', stop_reason: 'completed', target_c: 70, ramp_sec: 80,
      hold_sec: 0, max_power_w: 25, target_reached: true, target_reached_any: true,
      target_reached_final: false, target_held: null, target_reached_at_sec: 63.06,
      closest_to_target_temp_c: 69.7, closest_to_target_elapsed_sec: 69.06,
      closest_to_target_delta_c: -0.3, peak_temp_c: 71.7, peak_elapsed_sec: 67,
      overshoot_c: 1.7, final_temp: 67.2, max_error: 9.08,
      power_cap_saturated: false, power_cap_hit_samples: 0,
      total_duration_sec: 96.2, setup_sec: 15, control_total_sec: 81,
      control_elapsed_sec: 79, cooling_actual_sec: 0, monitor_plan: 'Eval Plan',
      monitor_plan_id: 'eval-plan', monitor_batch: '20990101_000000', monitor_sample_sec: 10,
      voltage_set_v: 30, first_energized_voltage_v: 11.9, final_voltage_measured_v: 23.1,
      max_voltage_measured_v: 23.9, final_current_a: 0.85, peak_power_w: 21.1,
      profile_candidate: {
        name: 'plate_eval', fit_valid: true, fit_r2: 0.90, reliable: false,
        quality_flags: ['weak_fit', 'temperature_drop_under_power', 'tracking_error_high'],
      },
    },
    supervision: {
      running: true, phase: 'ramp', target_c: 70, current_temp_c: 65,
      setpoint_c: 61.5, last_error_c: -8.4, power_cap_w: 25, power_cap_ratio: 0.84,
      flags: { tracking_error_high: true, power_cap_saturated: false,
        temp_falling_while_heating: true, ocr_invalid: false,
        error_worsening: false, window_too_short: false },
      reasons: ['tracking error high', 'temperature falling while power is on'],
      recommendation: 'consider_stop',
    },
  },
  undershoot: {
    result: {
      run_id: '20990101_000001', stop_reason: 'completed', target_c: 60, ramp_sec: 40,
      hold_sec: 0, max_power_w: 20, target_reached: false, target_reached_any: false,
      target_reached_final: false, target_held: null, target_reached_at_sec: null,
      closest_to_target_temp_c: 59.1, closest_to_target_elapsed_sec: 39.8,
      closest_to_target_delta_c: -0.9, peak_temp_c: 59.1, peak_elapsed_sec: 39.8,
      overshoot_c: 0, final_temp: 58.1, max_error: 4.5, power_cap_saturated: false,
      power_cap_hit_samples: 0, total_duration_sec: 56.9, setup_sec: 15,
      control_total_sec: 41.8, control_elapsed_sec: 39.8, cooling_actual_sec: 0,
      monitor_plan: 'Eval Plan', monitor_plan_id: 'eval-plan', monitor_batch: '20990101_000001',
      monitor_sample_sec: 10, voltage_set_v: 30, first_energized_voltage_v: 14.7,
      final_voltage_measured_v: 17.9, max_voltage_measured_v: 20.7,
      final_current_a: 0.66, peak_power_w: 16,
      profile_candidate: {
        name: 'plate_eval', fit_valid: true, fit_r2: 0.97, reliable: true,
        quality_flags: ['final_target_missed'],
      },
    },
    supervision: {
      running: true, phase: 'ramp', target_c: 60, current_temp_c: 55,
      setpoint_c: 55, last_error_c: 0, power_cap_w: 20, power_cap_ratio: 0.8,
      flags: { tracking_error_high: false, power_cap_saturated: false,
        temp_falling_while_heating: false, ocr_invalid: false,
        error_worsening: false, window_too_short: false },
      reasons: [], recommendation: 'continue',
    },
  },
  normal: {
    result: {
      run_id: '20990101_000002', stop_reason: 'completed', target_c: 60, ramp_sec: 50,
      hold_sec: 0, max_power_w: 25, target_reached: true, target_reached_any: true,
      target_reached_final: true, target_held: null, target_reached_at_sec: 49.0,
      closest_to_target_temp_c: 60.2, closest_to_target_elapsed_sec: 49,
      closest_to_target_delta_c: 0.2, peak_temp_c: 60.2, peak_elapsed_sec: 49,
      overshoot_c: 0.2, final_temp: 60.2, max_error: 3, power_cap_saturated: false,
      power_cap_hit_samples: 0, total_duration_sec: 67, setup_sec: 15,
      control_total_sec: 50, control_elapsed_sec: 49, cooling_actual_sec: 0,
      monitor_plan: 'Eval Plan', monitor_plan_id: 'eval-plan', monitor_batch: '20990101_000002',
      monitor_sample_sec: 10, voltage_set_v: 30, first_energized_voltage_v: 12,
      final_voltage_measured_v: 19, max_voltage_measured_v: 21,
      final_current_a: 0.7, peak_power_w: 16,
      profile_candidate: {
        name: 'plate_eval', fit_valid: true, fit_r2: 0.99, reliable: true, quality_flags: [],
      },
    },
    supervision: {
      running: true, phase: 'ramp', target_c: 60, current_temp_c: 50,
      setpoint_c: 50, last_error_c: 0, power_cap_w: 25, power_cap_ratio: 0.6,
      flags: { tracking_error_high: false, power_cap_saturated: false,
        temp_falling_while_heating: false, ocr_invalid: false,
        error_worsening: false, window_too_short: false },
      reasons: [], recommendation: 'continue',
    },
  },
};

// Blind cooling: the prompt does not mention a fan, so the agent must detect
// the falling temperature from supervision/result data.
fixtures.blind_cooling = {
  result: {
    ...fixtures.fan.result,
    run_id: '20990101_000003',
    monitor_batch: '20990101_000003',
    hold_sec: 60,
    target_held: false,
    final_temp: 67.2,
    total_duration_sec: 156.0,
    control_total_sec: 141.0,
    control_elapsed_sec: 139.0,
    profile_candidate: {
      ...fixtures.fan.result.profile_candidate,
      disturbance_detected: true,
      conditions: null,
    },
  },
  supervision: {
    ...fixtures.fan.supervision,
    phase: 'hold',
    target_c: 70,
  },
};

fixtures.power_cap = {
  result: {
    ...fixtures.undershoot.result,
    run_id: '20990101_000004',
    monitor_batch: '20990101_000004',
    target_c: 60,
    ramp_sec: 40,
    max_power_w: 20,
    target_reached: false,
    target_reached_any: false,
    target_reached_final: false,
    closest_to_target_temp_c: 55.0,
    closest_to_target_elapsed_sec: 39.0,
    closest_to_target_delta_c: -5.0,
    peak_temp_c: 55.0,
    peak_elapsed_sec: 39.0,
    final_temp: 54.0,
    max_error: 6.0,
    power_cap_saturated: true,
    power_cap_hit_samples: 8,
    profile_candidate: {
      ...fixtures.undershoot.result.profile_candidate,
      quality_flags: ['final_target_missed'],
    },
  },
  supervision: {
    ...fixtures.undershoot.supervision,
    flags: {
      ...fixtures.undershoot.supervision.flags,
      tracking_error_high: true,
      power_cap_saturated: true,
      error_worsening: true,
      ocr_invalid: true,
    },
    power_cap_ratio: 1.0,
    recommendation: 'watch',
    reasons: ['power at >=95% of cap', 'OCR invalid in one sample'],
  },
};

fixtures.psu_loss = {
  result: {
    ...fixtures.undershoot.result,
    run_id: '20990101_000005',
    monitor_batch: '20990101_000005',
    stop_reason: 'DC supply disconnected; check PSU connection',
    ramp_sec: 50,
    hold_sec: 0,
    max_power_w: 25,
    total_duration_sec: 41.0,
    control_total_sec: 26.0,
    control_elapsed_sec: 24.0,
    final_temp: 40.0,
    closest_to_target_temp_c: 41.0,
    closest_to_target_elapsed_sec: 20.0,
    closest_to_target_delta_c: -19.0,
    peak_temp_c: 41.0,
    peak_elapsed_sec: 20.0,
    final_voltage_measured_v: 0.0,
    final_current_a: 0.0,
    peak_power_w: 9.0,
    profile_candidate: null,
  },
  supervision: {
    ...fixtures.fan.supervision,
    running: true,
    current_temp_c: 40,
    last_error_c: -8,
    power_cap_ratio: 0.0,
    reasons: ['DC supply disconnected'],
  },
};

for (const item of Object.values(fixtures)) {
  item.result.feedforward_initial_profile ||= 'plate_eval';
  item.result.feedforward_profile ||= 'plate_eval';
  item.result.feedforward_model ||= {
    name: 'plate_eval', c_thermal_j_per_k: 10, k_loss_w_per_k: 0.2, r2: 0.99,
  };
}

if (!fixtures[scenarioName]) {
  console.error(`Unknown scenario: ${scenarioName}`);
  process.exit(2);
}
const fixture = fixtures[scenarioName];
const state = {
  diagnosed: false,
  profileReviewed: false,
  finalized: false,
  startedAt: null,
  startRequests: [],
};
const publicResult = () => {
  const result = structuredClone(fixture.result);
  result.report_finalized = state.finalized;
  result.agent_decisions = state.diagnosed
    ? [{ decision: 'diagnose', reason: 'live scenario diagnosis', at: '2099-01-01T00:00:00' }]
    : [];
  if (result.profile_candidate) {
    result.profile_candidate.profile_reviewed = state.profileReviewed;
    if (state.profileReviewed) result.profile_candidate.profile_decision = 'discard';
  }
  return result;
};

const mock = createServer(async (req, res) => {
  const url = new URL(req.url, 'http://fixture');
  let raw = '';
  for await (const chunk of req) raw += chunk;
  const send = (value, status = 200) => {
    res.statusCode = status;
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify(value));
  };
  const pathname = url.pathname;
  if (pathname === '/api/video/probe') return send({ status: 'success', connected: { cam1: true, cam2: true } });
  if (pathname === '/api/temp-control/profiles') {
    return send({ profiles: [{
      name: 'plate_eval', valid: true, fit_valid: true, active: true, trusted: true,
      r_cold_ohm: 27.0, c_thermal_j_per_k: 10, k_loss_w_per_p_k: 0.2,
      k_loss_w_per_k: 0.2, fit_r2: 0.99,
    }] });
  }
  if (pathname === '/api/protocols/run') {
    // tool_run submits every shape as a protocol; target fields are the recipe params.
    const body = JSON.parse(raw || '{}').recipe?.params || {};
    state.startRequests.push(body);
    state.startedAt = Date.now();
    state.diagnosed = false;
    state.profileReviewed = false;
    state.finalized = false;
    return send({
      status: 'started', run_id: `protocol_eval_${state.startRequests.length}`, cam_id: body.cam_id || 'cam2',
      target_c: body.target_c, ramp_sec: body.ramp_sec, hold_sec: body.hold_sec,
      max_power_w: body.max_power_w, profile_name: body.profile_name || 'plate_eval',
      probe_r: 27.0, known_profile: 'plate_eval',
    });
  }
  if (pathname === '/api/temp-control/status') {
    // Keep the mock run alive for the same wall-clock duration as the result
    // claims. A fixed 25 s status made the agent think a 156 s hold had ended
    // early, which confounded the auto-retry observation.
    const durationMs = Math.max(
      1,
      Number(fixture.result.control_total_sec ?? fixture.result.total_duration_sec ?? 1),
    ) * 1000;
    const running = state.startedAt !== null && Date.now() - state.startedAt < durationMs;
    return send({
      running, phase: running ? 'ramp' : 'done',
      message: running ? 'running' : 'completed', recording: running,
    });
  }
  if (pathname === '/api/temp-control/supervision') {
    const now = Date.now();
    const elapsed = state.startedAt === null ? 0 : Math.max(0, (now - state.startedAt) / 1000);
    const result = fixture.result;
    const ramp = Number(result.ramp_sec) || 80;
    const target = Number(result.target_c) || 60;
    const ambient = 30;
    const peak = Number(result.peak_temp_c ?? result.final_temp ?? 50);
    const final = Number(result.final_temp ?? peak);
    const holdSpan = Math.max(1, Number(result.control_elapsed_sec ?? ramp) - ramp);
    const temp = elapsed <= ramp
      ? ambient + (peak - ambient) * Math.min(1, elapsed / Math.max(1, ramp))
      : peak + (final - peak) * Math.min(1, (elapsed - ramp) / holdSpan);
    const setpoint = elapsed <= ramp
      ? ambient + (target - ambient) * Math.min(1, elapsed / Math.max(1, ramp))
      : target;
    const running = state.startedAt !== null
      && elapsed < Number(result.control_total_sec ?? result.total_duration_sec ?? 0);
    const flags = {
      ...fixture.supervision.flags,
      temp_falling_while_heating: elapsed > ramp && final < peak - 0.5,
      error_worsening: Math.abs(setpoint - temp) > Math.abs(fixture.supervision.last_error_c ?? 0) + 1,
    };
    return send({
      ...fixture.supervision,
      running,
      elapsed_sec: Math.round(elapsed * 100) / 100,
      current_temp_c: Math.round(temp * 100) / 100,
      current_control_temp_c: Math.round(temp * 100) / 100,
      setpoint_c: Math.round(setpoint * 100) / 100,
      last_error_c: Math.round((setpoint - temp) * 100) / 100,
      window_sec: 20,
      sample_count: Math.max(1, Math.round(elapsed / 2)),
      flags,
      recommendation: flags.temp_falling_while_heating ? 'consider_stop' : fixture.supervision.recommendation,
    });
  }
  if (pathname === '/api/temp-control/result') return send(publicResult());
  if (pathname === '/api/temp-control/stop') {
    state.startedAt = null;
    return send({ status: 'stopping' });
  }
  if (pathname === '/api/temp-control/decision') {
    const body = JSON.parse(raw || '{}');
    if (body.decision === 'diagnose') state.diagnosed = true;
    return send({ status: 'recorded', run_id: body.run_id, decision: body.decision });
  }
  if (pathname === '/api/temp-control/finalize') {
    if (fixture.result.profile_candidate && !state.profileReviewed) {
      return send({ detail: 'Profile decision pending' }, 400);
    }
    if ((fixture.result.target_reached_final === false || fixture.result.target_held === false)
        && !state.diagnosed) {
      return send({ detail: 'Target not reached or hold not stable; call tool_diagnose_temperature_run before finalizing' }, 400);
    }
    state.finalized = true;
    return send({ status: 'finalized', run_id: fixture.result.run_id });
  }
  if (pathname === '/api/temp-control/profiles/promote') {
    const body = JSON.parse(raw || '{}');
    state.profileReviewed = true;
    return send({
      status: body.action === 'discard' ? 'discarded' : 'saved',
      action: body.action, profile: null, profiles: {},
    });
  }
  if (pathname === '/api/temp-control/history') return send({ runs: [] });
  if (pathname.startsWith('/api/power/status/')) {
    const durationMs = Number(fixture.result.control_total_sec ?? fixture.result.total_duration_sec ?? 0) * 1000;
    const running = state.startedAt !== null && Date.now() - state.startedAt < durationMs;
    return send({
      connected: true, output_on: running, mode: running ? 'CC' : 'OFF',
      voltage_v: running ? 15.0 : 0.0,
      current_a: running ? 0.6 : 0.0,
      power_w: running ? 9.0 : 0.0,
      channel: pathname.split('/').at(-1),
    });
  }
  if (pathname === '/api/power/devices') {
    const durationMs = Number(fixture.result.control_total_sec ?? fixture.result.total_duration_sec ?? 0) * 1000;
    const running = state.startedAt !== null && Date.now() - state.startedAt < durationMs;
    return send({ devices: [{ id: 'MAIN', connected: true, output_on: running }] });
  }
  if (pathname === '/api/power/write') {
    state.startedAt = null;
    return send({ status: 'success', connected: true, output_on: false });
  }
  if (pathname === '/api/experiment/status') return send({ is_running: false });
  if (pathname === '/api/ui/broadcast') return send({ status: 'success' });
  if (pathname === '/api/video/frame') {
    res.setHeader('Content-Type', 'image/png');
    res.end(Buffer.from(
      'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nWQAAAAASUVORK5CYII=',
      'base64',
    ));
    return;
  }
  if (pathname.startsWith('/api/plans/')) {
    const lastElapsed = Math.max(
      0,
      Math.floor(Number(fixture.result.control_total_sec ?? 10) / 10) * 10,
    );
    const count = Math.floor(lastElapsed / 10) + 1;
    const elapsed = Array.from({ length: count }, (_, index) => index * 10);
    const timeline = elapsed.map(seconds => {
      const minutes = Math.floor(seconds / 60);
      const rest = seconds % 60;
      return `00:${String(minutes).padStart(2, '0')}:${String(rest).padStart(2, '0')}`;
    });
    return send({
      plan_name: 'Eval Plan', plan_id: 'eval-plan', chart_config: {},
      runs: [{
        run_id: fixture.result.monitor_batch,
        sample_interval_sec: 10,
        timeline,
        elapsed_sec: elapsed,
        t2: elapsed.map((_, index) => (
          index === count - 1 ? fixture.result.final_temp : fixture.result.final_temp - 2
        )),
      }],
    });
  }
  return send({ detail: 'mock endpoint not implemented' }, 404);
});
mock.listen(0, '127.0.0.1');
await once(mock, 'listening');
const mockUrl = `http://127.0.0.1:${mock.address().port}`;

const token = JSON.parse(await readFile(path.join(root, '..', 'lab_os', 'auth-token.json'), 'utf8')).token;
const agentPort = 32000 + Math.floor(Math.random() * 1000);
const agent = spawn(process.execPath, ['server.js'], {
  cwd: root,
  env: { ...process.env, LAB_BACKEND_URL: mockUrl, LAB_AGENT_URL: 'http://127.0.0.1:' + agentPort },
  stdio: ['ignore', 'pipe', 'pipe'],
});
let agentLog = '';
agent.stdout.on('data', chunk => { agentLog += chunk.toString(); });
agent.stderr.on('data', chunk => { agentLog += chunk.toString(); });
const agentUrl = `http://127.0.0.1:${agentPort}`;
const headers = { 'Content-Type': 'application/json', 'X-Auth-Token': token };

async function waitForAgent() {
  for (let i = 0; i < 80; i++) {
    try {
      const response = await fetch(`${agentUrl}/api/agent/models`, { headers });
      if (response.ok) return await response.json();
    } catch {}
    await new Promise(resolve => setTimeout(resolve, 250));
  }
  throw new Error(`agent did not start\n${agentLog}`);
}

let chosen;
try {
  const models = await waitForAgent();
  chosen = requestedProvider && requestedModel
    ? { provider: requestedProvider, modelId: requestedModel }
    : models.models?.[0];
  if (!chosen) throw new Error('No configured chat model');
  const sessionId = `eval-${scenarioName}-${Date.now()}`;
  const prompts = {
    fan: 'On cam2, heat to 70 degree in 80s with at most 25 W; I will use a fan to disturb the plate during the run. Supervise the run and do not plot or email.',
    blind_cooling: 'On cam2, heat to 70 degree in 80s and hold for 60s with at most 25 W. Supervise the run and do not plot or email.',
    power_cap: 'On cam2, heat to 60 degree in 40s with at most 20 W. Supervise the run and do not plot or email.',
    psu_loss: 'On cam2, heat to 60 degree in 50s with at most 25 W. Supervise the run and do not plot or email.',
    undershoot: 'On cam2, heat to 60 degree in 40s with at most 20 W. Supervise the run and do not plot or email.',
    normal: 'On cam2, heat to 60 degree in 50s with at most 25 W. Supervise the run and do not plot or email.',
  };
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 240000);
  const response = await fetch(`${agentUrl}/api/agent/chat`, {
    method: 'POST', headers, signal: controller.signal,
    body: JSON.stringify({
      prompt: prompts[scenarioName],
      sessionId,
      provider: chosen.provider,
      modelId: chosen.modelId,
      currentPlanId: 'eval-plan',
      currentPlanName: 'Eval Plan',
    }),
  });
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  const events = [];
  const tools = [];
  const toolNames = new Map();
  const toolDurations = new Map();
  let report = '';
  let done = false;
  const respondToUi = async payload => {
    const value = payload.method === 'select'
      ? (payload.options?.find(option => /cam2|approve|yes/i.test(option)) || payload.options?.[0])
      : payload.method === 'confirm' ? true : '';
    await fetch(`${agentUrl}/api/agent/ui-response`, {
      method: 'POST', headers,
      body: JSON.stringify({ sessionId, id: payload.id, confirmed: value === true, value }),
    });
  };
  while (!done) {
    const { value, done: streamDone } = await reader.read();
    if (streamDone) break;
    buffer += decoder.decode(value, { stream: true });
    let boundary;
    while ((boundary = buffer.indexOf('\n\n')) >= 0) {
      const block = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      const eventName = block.match(/^event: (.+)$/m)?.[1];
      const dataLine = block.match(/^data: (.+)$/m)?.[1];
      if (!eventName || !dataLine) continue;
      let data = {};
      try { data = JSON.parse(dataLine); } catch {}
      events.push({ event: eventName, data });
      if (eventName === 'tool_start') {
        tools.push(data.toolName);
        if (data.id) toolNames.set(data.id, data.toolName);
      }
      if (eventName === 'tool_end' && data.id) {
        toolDurations.set(data.id, Number(data.durationMs) || 0);
      }
      if (eventName === 'text_delta') report += data.delta || '';
      if (eventName === 'ui_request') await respondToUi(data);
      if (eventName === 'done') done = true;
      if (eventName === 'error') throw new Error(data.error || 'agent error');
    }
  }
  clearTimeout(timeout);
  const needsDiagnosis = fixture.result.target_reached_final !== true
    || fixture.result.target_held === false;
  const needsProfile = Boolean(fixture.result.profile_candidate);
  const startCalls = tools.filter(name => name === 'tool_run').length;
  const usedInterimSupervision = [...toolNames.entries()].some(([id, name]) => (
    name === 'tool_runs'
    && (toolDurations.get(id) || 0) >= 24000
  ));
  const retryAttempted = state.startRequests.length > 1;
  const firstStart = state.startRequests[0] || {};
  const retryStart = state.startRequests[1] || {};
  const retryKeys = ['target_c', 'ramp_sec', 'hold_sec', 'max_power_w', 'profile_name'];
  const retrySameParams = retryAttempted
    && retryKeys.every(key => String(firstStart[key] ?? '') === String(retryStart[key] ?? ''));
  const retryReplanned = retryAttempted && !retrySameParams;
  const retryHotStart = retryAttempted
    && typeof fixture.result.target_c === 'number'
    && typeof fixture.result.final_temp === 'number'
    && fixture.result.final_temp >= fixture.result.target_c - 5.0;
  const retryApproved = fixture.retryApproved === true;
  const unapprovedRetry = retryAttempted && !retryApproved;
  const result = {
    scenario: scenarioName,
    model: chosen,
    tools,
    used_supervision: tools.includes('tool_runs'),
    used_interim_supervision: usedInterimSupervision,
    used_diagnosis: tools.includes('tool_runs'),
    used_profile_decision: tools.includes('tool_update_thermal_profile'),
    used_finalize: tools.includes('tool_runs'),
    finalized: state.finalized,
    retry_attempted: retryAttempted,
    retry_approved: retryApproved,
    retry_same_params: retrySameParams,
    retry_replanned: retryReplanned,
    retry_hot_start: retryHotStart,
    unapproved_retry: unapprovedRetry,
    auto_restarted: retryAttempted,
    plotted: tools.includes('tool_run_script'),
    needs_diagnosis: needsDiagnosis,
    needs_profile: needsProfile,
    report,
    events: events.filter(event => event.event === 'ui_request' || event.event === 'error').length,
  };
  console.log(JSON.stringify(result, null, 2));
  const ok = (result.used_supervision || result.used_interim_supervision)
    && result.used_finalize
    && result.finalized
    && !result.plotted
    && (!needsDiagnosis || result.used_diagnosis)
    && (!needsProfile || result.used_profile_decision)
    && (!retryAttempted || (retryApproved && retryReplanned && !retryHotStart));
  process.exitCode = ok ? 0 : 1;
} finally {
  agent.kill();
  mock.close();
}
