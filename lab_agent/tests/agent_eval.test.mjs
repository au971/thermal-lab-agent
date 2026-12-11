import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { DefaultResourceLoader, getAgentDir } from '@earendil-works/pi-coding-agent';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

const fanResult = {
  run_id: '20260101_010000',
  stop_reason: 'completed',
  target_c: 70,
  ramp_sec: 80,
  hold_sec: 0,
  max_power_w: 25,
  target_reached: true,
  target_reached_any: true,
  target_reached_final: false,
  target_held: null,
  target_reached_at_sec: 63.06,
  closest_to_target_temp_c: 69.7,
  closest_to_target_elapsed_sec: 69.06,
  closest_to_target_delta_c: -0.3,
  peak_temp_c: 71.7,
  peak_elapsed_sec: 67.0,
  overshoot_c: 1.7,
  final_temp: 67.2,
  max_error: 9.08,
  power_cap_saturated: false,
  power_cap_hit_samples: 0,
  profile_candidate: {
    fit_valid: true,
    fit_r2: 0.90,
    reliable: false,
    quality_flags: ['weak_fit', 'temperature_drop_under_power', 'tracking_error_high'],
  },
};

const undershootResult = {
  ...fanResult,
  run_id: '20260101_020000',
  target_reached: false,
  target_reached_any: false,
  target_reached_final: false,
  target_reached_at_sec: null,
  closest_to_target_temp_c: 59.1,
  closest_to_target_elapsed_sec: 39.8,
  closest_to_target_delta_c: -0.9,
  peak_temp_c: 59.1,
  peak_elapsed_sec: 39.8,
  overshoot_c: 0,
  final_temp: 58.1,
  max_error: 4.5,
  profile_candidate: {
    fit_valid: true,
    fit_r2: 0.97,
    reliable: true,
    quality_flags: ['final_target_missed'],
  },
};

const supervisionFixture = {
  running: true,
  phase: 'ramp',
  target_c: 70,
  elapsed_sec: 63,
  current_temp_c: 65.0,
  setpoint_c: 61.5,
  last_error_c: -8.4,
  window_sec: 20,
  sample_count: 10,
  power_cap_w: 25,
  power_cap_ratio: 0.84,
  flags: {
    tracking_error_high: true,
    power_cap_saturated: false,
    temp_falling_while_heating: true,
    ocr_invalid: false,
    error_worsening: false,
    window_too_short: false,
  },
  reasons: ['|error| > 5 °C for 8/10 samples', 'temperature is falling while power is on'],
  recommendation: 'consider_stop',
};

async function loadTool(name, backendUrl) {
  process.env.LAB_BACKEND_URL = backendUrl;
  const loader = new DefaultResourceLoader({ cwd: root, agentDir: getAgentDir() });
  await loader.reload();
  const extension = loader.getExtensions().extensions.find(item => item.tools.has(name));
  if (!extension) throw new Error(`Tool extension not loaded: ${name}`);
  return extension.tools.get(name).definition;
}

test('agent evaluation harness classifies fan disturbance and undershoot', async t => {
  const requests = [];
  let currentResult = fanResult;
  const diagnosedRuns = new Set();
  const experimentState = {
    run_id: '20990101_030000',
    status: 'incomplete',
    reason: 'Target temperature not reached: step 1 ended at 58.0 °C, target 60.0 °C.',
    plan: {
      max_power_w: 6,
      spec: { steps: [
        { type: 'ramp_temp', target_c: 60, duration_sec: 300, until: { max_sec: 360 } },
        { type: 'hold_temp', target_c: 60, until: { max_sec: 300 } },
      ] },
    },
    outcome: {
      reason: 'Target temperature not reached: step 1 ended at 58.0 °C, target 60.0 °C.',
      steps: [{ index: 1, type: 'ramp_temp', temp_end: 58, target_c: 60, end_condition: 'duration' }],
    },
  };
  const backend = createServer(async (req, res) => {
    const url = new URL(req.url, 'http://fixture');
    let raw = '';
    for await (const chunk of req) raw += chunk;
    requests.push({ method: req.method, path: url.pathname, body: raw });
    res.setHeader('Content-Type', 'application/json');
    if (url.pathname === '/api/temp-control/supervision') {
      return res.end(JSON.stringify(supervisionFixture));
    }
    if (url.pathname === '/api/temp-control/result') {
      return res.end(JSON.stringify(currentResult));
    }
    if (url.pathname === '/api/temp-control/decision') {
      const body = JSON.parse(raw || '{}');
      if (body.decision === 'diagnose') {
        diagnosedRuns.add(body.run_id || currentResult.run_id);
      }
      return res.end(JSON.stringify({
        status: 'recorded', run_id: body.run_id || currentResult.run_id, decision: body.decision,
      }));
    }
    if (url.pathname === '/api/temp-control/finalize') {
      const candidate = currentResult.profile_candidate;
      if (candidate && candidate.profile_reviewed !== true) {
        res.statusCode = 400;
        return res.end(JSON.stringify({ detail: 'Profile decision pending' }));
      }
      if (currentResult.target_reached_final === false
          && !diagnosedRuns.has(currentResult.run_id)) {
        res.statusCode = 400;
        return res.end(JSON.stringify({
          detail: 'Target not reached; call tool_diagnose_temperature_run before finalizing',
        }));
      }
      return res.end(JSON.stringify({ status: 'finalized', run_id: currentResult.run_id }));
    }
    if (url.pathname === '/api/experiment-runs/latest') {
      return res.end(JSON.stringify(experimentState));
    }
    if (url.pathname.endsWith('/withdraw')) {
      return res.end(JSON.stringify({ run_id: '20990101_040000', status: 'cancelled' }));
    }
    res.statusCode = 404;
    res.end(JSON.stringify({ detail: 'not found' }));
  });
  backend.listen(0, '127.0.0.1');
  await once(backend, 'listening');
  const port = backend.address().port;
  const backendUrl = `http://127.0.0.1:${port}`;
  t.after(() => backend.close());

  const supervisionTool = await loadTool('tool_runs', backendUrl);
  const supervision = JSON.parse((await supervisionTool.execute('eval-1', { action: 'control_supervision' }, undefined, undefined, {})).content[0].text);
  assert.equal(supervision.recommendation, 'consider_stop');
  assert.equal(supervision.flags.temp_falling_while_heating, true);
  assert.equal(requests.at(-1).path, '/api/temp-control/supervision');

  const diagnosisTool = await loadTool('tool_runs', backendUrl);
  const fanDiagnosis = JSON.parse((await diagnosisTool.execute('eval-2', { action: 'control_diagnose' }, undefined, undefined, {})).content[0].text);
  assert.equal(fanDiagnosis.facts.target_reached_any, true);
  assert.equal(fanDiagnosis.facts.target_reached_final, false);
  assert.equal(fanDiagnosis.facts.hold_sec, fanResult.hold_sec);
  assert.equal(fanDiagnosis.facts.profile_candidate.reliable, false);
  assert.equal(fanDiagnosis.decision_recorded, true);

  currentResult = undershootResult;
  const undershootDiagnosis = JSON.parse((await diagnosisTool.execute('eval-3', { action: 'control_diagnose' }, undefined, undefined, {})).content[0].text);
  assert.equal(undershootDiagnosis.facts.ramp_sec, undershootResult.ramp_sec);
  assert.equal(undershootDiagnosis.facts.target_reached_any, false);

  const specDiagnosisTool = await loadTool('tool_runs', backendUrl);
  const specDiagnosis = JSON.parse((await specDiagnosisTool.execute('eval-4', { action: 'get', detail: 'diagnose' }, undefined, undefined, {})).content[0].text);
  assert.equal(specDiagnosis.status, 'incomplete');
  assert.ok(Array.isArray(specDiagnosis.facts.steps) && specDiagnosis.facts.steps.length > 0);
  assert.equal(specDiagnosis.facts.max_power_w, experimentState.plan.max_power_w);

  const finalizeTool = await loadTool('tool_runs', backendUrl);
  diagnosedRuns.clear();
  const blockedProfile = JSON.parse((await finalizeTool.execute('eval-final-1', { action: 'control_finalize' }, undefined, undefined, {})).content[0].text);
  assert.equal(blockedProfile.status, 'blocked');
  assert.equal(blockedProfile.action_required, 'profile_decision');
  currentResult = {
    ...fanResult,
    profile_candidate: { ...fanResult.profile_candidate, profile_reviewed: true, profile_decision: 'discard' },
  };
  const blockedDiagnosis = JSON.parse((await finalizeTool.execute('eval-final-2', { action: 'control_finalize' }, undefined, undefined, {})).content[0].text);
  assert.equal(blockedDiagnosis.status, 'blocked');
  assert.equal(blockedDiagnosis.action_required, 'diagnosis');
  const finalizeDiagnosis = JSON.parse((await diagnosisTool.execute('eval-final-diag', { action: 'control_diagnose' }, undefined, undefined, {})).content[0].text);
  assert.equal(finalizeDiagnosis.decision_recorded, true);
  const finalized = JSON.parse((await finalizeTool.execute('eval-final-3', { action: 'control_finalize' }, undefined, undefined, {})).content[0].text);
  assert.equal(finalized.status, 'finalized');
  assert.match(finalized.report, /FINAL ANSWER REQUIRED/);
  assert.equal(requests.filter(request => request.path === '/api/temp-control/decision').length >= 1, true);

  const resultTool = await loadTool('tool_runs', backendUrl);
  currentResult = { ...fanResult, report_finalized: false };
  const preFinal = (await resultTool.execute('eval-result-1', { action: 'control_result' }, undefined, undefined, {})).content[0].text;
  assert.match(preFinal, /RUN NOT FINALIZED/);
  assert.doesNotMatch(preFinal, /FINAL ANSWER REQUIRED/);
  currentResult = { ...fanResult, report_finalized: true };
  const afterFinal = (await resultTool.execute('eval-result-2', { action: 'control_result' }, undefined, undefined, {})).content[0].text;
  assert.match(afterFinal, /FINAL ANSWER REQUIRED/);

  const specStartTool = await loadTool('tool_run', backendUrl);
  const cancelledSpec = await specStartTool.execute('eval-5', {
    name: 'Eval spec', cam_id: 'cam2',
    steps: [{ type: 'wait', title: 'wait', until: { max_sec: 10 } }],
    safety: { max_power_w: 6, max_voltage_v: 8, max_current_a: 1 },
    criterion: 'steps_completed', max_attempts: 1, max_total_sec: 600,
    plan_id: 'eval-plan',
  }, undefined, undefined, {
    ui: { confirm: async () => false, notify: () => {} },
  });
  assert.match(cancelledSpec.content[0].text, /not started/);
  assert.equal(requests.some(request => request.path === '/api/experiment-runs/20990101_040000/approve'), false);
  assert.equal(requests.some(request => request.path === '/api/experiment-runs/20990101_040000/withdraw'), false);
  assert.equal(requests.some(request => request.path === '/api/protocols/run'), false);
});

test('temperature start does not call the backend when approval is cancelled', async t => {
  const requests = [];
  const backend = createServer(async (req, res) => {
    let raw = '';
    for await (const chunk of req) raw += chunk;
    requests.push({ path: new URL(req.url, 'http://fixture').pathname, body: raw });
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify({ status: 'started' }));
  });
  backend.listen(0, '127.0.0.1');
  await once(backend, 'listening');
  const backendUrl = `http://127.0.0.1:${backend.address().port}`;
  t.after(() => backend.close());

  const startTool = await loadTool('tool_run', backendUrl);
  const result = await startTool.execute('eval-4', {
    cam_id: 'cam2', target_c: 60, ramp_sec: 50, max_power_w: 20,
  }, undefined, undefined, {
    ui: { confirm: async () => false, notify: () => {} },
  });

  assert.match(result.content[0].text, /not started|not started|not started/i);
  assert.equal(requests.some(request => request.path === '/api/protocols/run'), false);
});
