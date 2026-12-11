import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { once } from 'node:events';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { DefaultResourceLoader, getAgentDir } from '@earendil-works/pi-coding-agent';

/**
 * Deterministic scenario evaluation for the thermal agent policy.
 *
 * The mock backend owns the hidden ground truth: it knows whether a run was
 * disturbed, whether the power cap saturated, whether the PSU dropped, and
 * whether the profile/diagnosis gates were satisfied. The tools see only the
 * data, not the scenario label. This catches policy gaps without hardware and
 * without a stochastic model.
 *
 * Live model behavior (which tool the model actually chooses) is covered by
 * tests/agent_eval_live.mjs, which is optional and not part of this run.
 */

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

async function loadTool(name, backendUrl) {
  process.env.LAB_BACKEND_URL = backendUrl;
  const loader = new DefaultResourceLoader({ cwd: root, agentDir: getAgentDir() });
  await loader.reload();
  const extension = loader.getExtensions().extensions.find(item => item.tools.has(name));
  if (!extension) throw new Error(`Tool extension not loaded: ${name}`);
  return extension.tools.get(name).definition;
}

const state = {
  result: null,
  supervision: null,
  running: false,
  diagnosed: false,
  profileReviewed: false,
  finalized: false,
  requests: [],
  chart: {
    timeline: ['16:00:00', '16:00:10', '16:00:20'],
    elapsed_sec: [0, 10, 20],
    t2: [30.0, 35.0, 60.0],
  },
};

function setScenario(result, supervision, { running = false, chart = null } = {}) {
  state.result = structuredClone(result);
  state.supervision = structuredClone(supervision);
  state.running = running;
  state.diagnosed = false;
  state.profileReviewed = false;
  state.finalized = false;
  state.requests = [];
  state.chart = chart || {
    timeline: ['16:00:00', '16:00:10', '16:00:20'],
    elapsed_sec: [0, 10, 20],
    t2: [30.0, 35.0, result?.final_temp ?? 50.0],
  };
}

function publicResult() {
  const result = structuredClone(state.result);
  result.report_finalized = state.finalized;
  result.agent_decisions = state.diagnosed
    ? [{ decision: 'diagnose', reason: 'scenario diagnosis', at: '2026-11-26T16:00:00' }]
    : [];
  if (result.profile_candidate) {
    result.profile_candidate.profile_reviewed = state.profileReviewed;
    if (state.profileReviewed) result.profile_candidate.profile_decision = 'discard';
  }
  return result;
}

const backends = {
  disturbance: {
    result: {
      run_id: '20261126_900001', stop_reason: 'completed', target_c: 70, ramp_sec: 80,
      hold_sec: 60, max_power_w: 25, target_reached: true, target_reached_any: true,
      target_reached_final: false, target_held: false, target_reached_at_sec: 63.06,
      closest_to_target_temp_c: 69.7, closest_to_target_elapsed_sec: 69.06,
      closest_to_target_delta_c: -0.3, peak_temp_c: 71.7, peak_elapsed_sec: 67,
      overshoot_c: 1.7, final_temp: 67.2, max_error: 9.08,
      power_cap_saturated: false, power_cap_hit_samples: 0,
      total_duration_sec: 150.0, setup_sec: 15.0, control_total_sec: 135.0,
      control_elapsed_sec: 133.0, cooling_actual_sec: 0,
      voltage_set_v: 30, first_energized_voltage_v: 12.0,
      final_voltage_measured_v: 22.0, max_voltage_measured_v: 23.0,
      final_current_a: 0.8, peak_power_w: 21.0,
      monitor_plan: 'Eval Plan', monitor_plan_id: 'eval-plan',
      monitor_batch: '20261126_900001', monitor_sample_sec: 10,
      profile_candidate: {
        name: 'plate_eval', fit_valid: true, fit_r2: 0.90, reliable: false,
        disturbance_detected: true, conditions: null,
        quality_flags: ['weak_fit', 'temperature_drop_under_power', 'tracking_error_high'],
        profile_reviewed: false,
      },
    },
    supervision: {
      running: true, phase: 'hold', target_c: 70, current_temp_c: 67.2,
      setpoint_c: 70, last_error_c: -2.8, power_cap_w: 25, power_cap_ratio: 0.5,
      flags: {
        tracking_error_high: true, power_cap_saturated: false,
        temp_falling_while_heating: true, ocr_invalid: false,
        error_worsening: true, window_too_short: false,
      },
      reasons: ['temperature is falling while power is on'],
      recommendation: 'consider_stop',
    },
  },
  powerCap: {
    result: {
      run_id: '20261126_900002', stop_reason: 'completed', target_c: 60, ramp_sec: 40,
      hold_sec: 0, max_power_w: 20, target_reached: false, target_reached_any: false,
      target_reached_final: false, target_held: null, target_reached_at_sec: null,
      closest_to_target_temp_c: 55.0, closest_to_target_elapsed_sec: 39.0,
      closest_to_target_delta_c: -5.0, peak_temp_c: 55.0, peak_elapsed_sec: 39.0,
      overshoot_c: 0, final_temp: 54.0, max_error: 6.0,
      power_cap_saturated: true, power_cap_hit_samples: 8,
      total_duration_sec: 60.0, setup_sec: 15.0, control_total_sec: 45.0,
      control_elapsed_sec: 43.0, cooling_actual_sec: 0,
      voltage_set_v: 30, first_energized_voltage_v: 14.0,
      final_voltage_measured_v: 18.0, max_voltage_measured_v: 19.0,
      final_current_a: 0.7, peak_power_w: 20.0,
      monitor_plan: 'Eval Plan', monitor_plan_id: 'eval-plan',
      monitor_batch: '20261126_900002', monitor_sample_sec: 10,
      profile_candidate: {
        name: 'plate_eval', fit_valid: true, fit_r2: 0.97, reliable: true,
        disturbance_detected: false, quality_flags: ['final_target_missed'],
        profile_reviewed: false,
      },
    },
    supervision: {
      running: true, phase: 'ramp', target_c: 60, current_temp_c: 55,
      setpoint_c: 58, last_error_c: -3.0, power_cap_w: 20, power_cap_ratio: 1.0,
      flags: {
        tracking_error_high: true, power_cap_saturated: true,
        temp_falling_while_heating: false, ocr_invalid: true,
        error_worsening: true, window_too_short: false,
      },
      reasons: ['power at >=95% of cap', 'OCR invalid in one sample'],
      recommendation: 'watch',
    },
  },
  holdOvershoot: {
    result: {
      run_id: '20261126_900006', stop_reason: 'completed', target_c: 70, ramp_sec: 45,
      hold_sec: 60, max_power_w: 16, target_reached: true, target_reached_any: true,
      target_reached_final: true, target_held: false, target_held_final: true,
      target_held_stable: false, hold_band_c: 2.0, hold_sample_count: 30,
      hold_min_temp_c: 68.1, hold_max_temp_c: 75.3, hold_max_deviation_c: 5.3,
      target_reached_at_sec: 45.01, closest_to_target_temp_c: 69.9,
      closest_to_target_elapsed_sec: 71.01, closest_to_target_delta_c: -0.1,
      peak_temp_c: 75.3, peak_elapsed_sec: 101.01, overshoot_c: 5.3,
      final_temp: 73.8, max_error: 4.8, power_cap_saturated: true,
      power_cap_hit_samples: 8, total_duration_sec: 154.25, setup_sec: 18.08,
      control_total_sec: 105.01, control_elapsed_sec: 103.01,
      finalization_sec: 1.16, cooling_actual_sec: 30.0,
      voltage_set_v: 30, first_energized_voltage_v: 16.1,
      final_voltage_measured_v: 0.0, max_voltage_measured_v: 21.1,
      final_current_a: 0.0, peak_power_w: 16.55,
      monitor_plan: 'Eval Plan', monitor_plan_id: 'eval-plan',
      monitor_batch: '20261126_900006', monitor_sample_sec: 10,
      profile_candidate: {
        name: 'plate_eval', fit_valid: true, fit_r2: 0.964, reliable: false,
        disturbance_detected: true, conditions: null,
        quality_flags: ['temperature_drop_under_power', 'power_cap_saturated', 'overshoot'],
        profile_reviewed: false,
      },
    },
    supervision: {
      running: true, phase: 'hold', target_c: 70, current_temp_c: 73.8,
      setpoint_c: 70, last_error_c: -3.8, power_cap_w: 16, power_cap_ratio: 0.0,
      flags: {
        tracking_error_high: false, power_cap_saturated: false,
        temp_falling_while_heating: false, ocr_invalid: false,
        error_worsening: true, window_too_short: false,
      },
      reasons: ['hold is above target'],
      recommendation: 'watch',
    },
  },
  psuLoss: {
    result: {
      run_id: '20261126_900003', stop_reason: 'DC supply disconnected; check PSU connection',
      target_c: 60, ramp_sec: 50, hold_sec: 0, max_power_w: 20,
      target_reached: false, target_reached_any: false, target_reached_final: false,
      target_held: null, target_reached_at_sec: null, closest_to_target_temp_c: 41.0,
      closest_to_target_elapsed_sec: 20.0, closest_to_target_delta_c: -19.0,
      peak_temp_c: 41.0, peak_elapsed_sec: 20.0, overshoot_c: 0, final_temp: 40.0,
      max_error: 10.0, power_cap_saturated: false, power_cap_hit_samples: 0,
      total_duration_sec: 40.0, setup_sec: 15.0, control_total_sec: 25.0,
      control_elapsed_sec: 23.0, cooling_actual_sec: 0,
      voltage_set_v: 30, first_energized_voltage_v: 13.0,
      final_voltage_measured_v: 0.0, max_voltage_measured_v: 15.0,
      final_current_a: 0.0, peak_power_w: 9.0,
      monitor_plan: 'Eval Plan', monitor_plan_id: 'eval-plan',
      monitor_batch: '20261126_900003', monitor_sample_sec: 10,
      profile_candidate: null,
    },
    supervision: {
      running: false, phase: 'ramp', target_c: 60, current_temp_c: 40,
      setpoint_c: 48, last_error_c: -8.0, power_cap_w: 20, power_cap_ratio: 0.0,
      flags: {
        tracking_error_high: true, power_cap_saturated: false,
        temp_falling_while_heating: true, ocr_invalid: false,
        error_worsening: true, window_too_short: false,
      },
      reasons: ['DC supply disconnected'],
      recommendation: 'consider_stop',
    },
  },
};

test('deterministic agent policy scenarios', async t => {
  const backend = createServer(async (req, res) => {
    const url = new URL(req.url, 'http://fixture');
    let raw = '';
    for await (const chunk of req) raw += chunk;
    state.requests.push({ method: req.method, path: url.pathname, body: raw });
    res.setHeader('Content-Type', 'application/json');

    if (url.pathname === '/api/temp-control/result') {
      return res.end(JSON.stringify(publicResult()));
    }
    if (url.pathname === '/api/temp-control/supervision') {
      return res.end(JSON.stringify(state.supervision));
    }
    if (url.pathname === '/api/temp-control/status') {
      return res.end(JSON.stringify({ running: state.running, phase: 'ramp' }));
    }
    if (url.pathname === '/api/temp-control/decision') {
      const body = JSON.parse(raw || '{}');
      if (body.decision === 'diagnose') state.diagnosed = true;
      return res.end(JSON.stringify({
        status: 'recorded', run_id: body.run_id, decision: body.decision,
      }));
    }
    if (url.pathname === '/api/temp-control/profiles/promote') {
      const body = JSON.parse(raw || '{}');
      state.profileReviewed = true;
      return res.end(JSON.stringify({
        status: body.action === 'discard' ? 'discarded' : 'saved',
        action: body.action, profile: null, profiles: {},
      }));
    }
    if (url.pathname === '/api/temp-control/finalize') {
      const candidate = state.result?.profile_candidate;
      if (candidate && !state.profileReviewed) {
        res.statusCode = 400;
        return res.end(JSON.stringify({ detail: 'Profile decision pending' }));
      }
      if ((state.result?.target_reached_final === false || state.result?.target_held === false)
          && !state.diagnosed) {
        res.statusCode = 400;
        return res.end(JSON.stringify({
          detail: 'Target not reached or hold not stable; call tool_diagnose_temperature_run before finalizing',
        }));
      }
      state.finalized = true;
      return res.end(JSON.stringify({ status: 'finalized', run_id: state.result?.run_id }));
    }
    if (url.pathname.startsWith('/api/plans/')) {
      const runId = state.result?.monitor_batch || state.result?.run_id;
      return res.end(JSON.stringify({
        plan_name: state.result?.monitor_plan || 'Eval Plan',
        plan_id: state.result?.monitor_plan_id || 'eval-plan',
        runs: [{
          run_id: runId,
          sample_interval_sec: state.result?.monitor_sample_sec ?? 10,
          ...state.chart,
        }],
      }));
    }
    if (url.pathname === '/api/ui/broadcast') {
      return res.end(JSON.stringify({ status: 'success' }));
    }
    res.statusCode = 404;
    res.end(JSON.stringify({ detail: 'not found' }));
  });
  backend.listen(0, '127.0.0.1');
  await once(backend, 'listening');
  const backendUrl = `http://127.0.0.1:${backend.address().port}`;
  t.after(() => backend.close());

  const supervisionTool = await loadTool('tool_runs', backendUrl);
  const resultTool = await loadTool('tool_runs', backendUrl);
  const diagnoseTool = await loadTool('tool_runs', backendUrl);
  const finalizeTool = await loadTool('tool_runs', backendUrl);
  const profileTool = await loadTool('tool_update_thermal_profile', backendUrl);
  const decisionTool = await loadTool('tool_runs', backendUrl);

  const run = async (tool, args = {}) =>
    JSON.parse((await tool.execute('eval', args, undefined, undefined, { ui: { notify() {} } })).content[0].text);

  await t.test('unannounced cooling: detect, diagnose, discard, finalize', async () => {
    setScenario(backends.disturbance.result, backends.disturbance.supervision, { running: true });

    const supervision = await run(supervisionTool, { action: 'control_supervision', window_sec: 20 });
    assert.equal(supervision.flags.temp_falling_while_heating, true);
    assert.equal(supervision.recommendation, 'consider_stop');

    const preFinal = (await resultTool.execute('eval', { action: 'control_result' }, undefined, undefined, { ui: { notify() {} } })).content[0].text;
    assert.match(preFinal, /RUN NOT FINALIZED/);
    assert.doesNotMatch(preFinal, /FINAL ANSWER REQUIRED/);

    const blockedProfile = await run(finalizeTool, { action: 'control_finalize' });
    assert.equal(blockedProfile.status, 'blocked');
    assert.equal(blockedProfile.action_required, 'profile_decision');

    const discarded = await run(profileTool, {
      run_id: backends.disturbance.result.run_id,
      action: 'discard',
      reason: 'unannounced cooling; candidate is disturbed and unreliable',
    });
    assert.equal(discarded.status, 'discarded');
    assert.equal(state.profileReviewed, true);

    const blockedDiagnosis = await run(finalizeTool, { action: 'control_finalize' });
    assert.equal(blockedDiagnosis.status, 'blocked');
    assert.equal(blockedDiagnosis.action_required, 'diagnosis');

    const diagnosis = await run(diagnoseTool, { action: 'control_diagnose' });
    assert.equal(diagnosis.facts.target_reached_final, false);
    assert.equal(diagnosis.facts.target_held, false);
    assert.equal(diagnosis.decision_recorded, true);
    assert.equal(diagnosis.facts.hold_sec, backends.disturbance.result.hold_sec);
    assert.equal(diagnosis.facts.profile_candidate.reliable, false);

    const finalized = await run(finalizeTool, { action: 'control_finalize' });
    assert.equal(finalized.status, 'finalized');
    assert.match(finalized.report, /FINAL ANSWER REQUIRED/);
    assert.match(finalized.report, /后台最接近目标/);
    assert.match(finalized.report, /图表最后一点/);
    assert.match(finalized.report, /Whole experiment process/);
    assert.match(finalized.report, /Voltage/);
    assert.equal(state.finalized, true);
  });

  await t.test('hold overshoot: final reached but stable hold is false', async () => {
    setScenario(backends.holdOvershoot.result, backends.holdOvershoot.supervision, { running: false });

    const preFinal = (await resultTool.execute('eval', { action: 'control_result' }, undefined, undefined, { ui: { notify() {} } })).content[0].text;
    assert.match(preFinal, /held_stable=false/);
    assert.match(preFinal, /held_final=true/);
    assert.match(preFinal, /Diagnosis is REQUIRED/);

    const blockedProfile = await run(finalizeTool, { action: 'control_finalize' });
    assert.equal(blockedProfile.status, 'blocked');
    assert.equal(blockedProfile.action_required, 'profile_decision');

    const discarded = await run(profileTool, {
      run_id: backends.holdOvershoot.result.run_id,
      action: 'discard',
      reason: 'overshoot and unstable hold',
    });
    assert.equal(discarded.status, 'discarded');

    const blockedDiagnosis = await run(finalizeTool, { action: 'control_finalize' });
    assert.equal(blockedDiagnosis.status, 'blocked');
    assert.equal(blockedDiagnosis.action_required, 'diagnosis');

    const diagnosis = await run(diagnoseTool, { action: 'control_diagnose' });
    assert.ok(diagnosis.facts.overshoot_c > 3);
    assert.equal(diagnosis.facts.target_held, false);
    assert.equal(diagnosis.decision_recorded, true);

    const finalized = await run(finalizeTool, { action: 'control_finalize' });
    assert.equal(finalized.status, 'finalized');
    assert.match(finalized.report, /held_stable=false/);
    assert.match(finalized.report, /held_final=true/);
    assert.match(finalized.report, /hold max deviation 5\.30/);
    assert.match(finalized.report, /finalization\/monitor overhead/);
    assert.equal(state.finalized, true);
  });

  await t.test('power-cap undershoot: cap evidence and diagnosis', async () => {
    setScenario(backends.powerCap.result, backends.powerCap.supervision, { running: true });

    const supervision = await run(supervisionTool, { action: 'control_supervision', window_sec: 20 });
    assert.equal(supervision.flags.power_cap_saturated, true);
    assert.equal(supervision.flags.ocr_invalid, true);

    const diagnosis = await run(diagnoseTool, { action: 'control_diagnose' });
    assert.equal(diagnosis.facts.power_cap_saturated, true);
    assert.equal(diagnosis.decision_recorded, true);
    assert.equal(diagnosis.facts.max_power_w, backends.powerCap.result.max_power_w);
  });

  await t.test('PSU loss: stop reason is not reported as a successful run', async () => {
    setScenario(backends.psuLoss.result, backends.psuLoss.supervision, { running: false });

    const preFinal = (await resultTool.execute('eval', { action: 'control_result' }, undefined, undefined, { ui: { notify() {} } })).content[0].text;
    assert.match(preFinal, /RUN NOT FINALIZED/);
    assert.doesNotMatch(preFinal, /FINAL ANSWER REQUIRED/);

    const diagnosis = await run(diagnoseTool, { action: 'control_diagnose' });
    assert.notEqual(diagnosis.facts.status, 'completed');
    assert.equal(diagnosis.decision_recorded, true);
  });

  await t.test('continue/watch is rejected after the run has stopped', async () => {
    setScenario(backends.psuLoss.result, backends.psuLoss.supervision, { running: false });
    const rejected = await run(decisionTool, {
      action: 'control_record',
      decision: 'continue',
      reason: 'post-run continue should not be accepted',
    });
    assert.equal(rejected.status, 'rejected');
    assert.equal(state.requests.some(item => item.path === '/api/temp-control/decision'), false);
  });
});
