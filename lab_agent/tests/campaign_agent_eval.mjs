#!/usr/bin/env node
/**
 * Live campaign-design A/B harness (real chat models + mock Lab OS backend).
 *
 * It asks each model to design a bounded Bayesian campaign (no execution),
 * records the tool calls and the manifest the model submitted, and scores the
 * design against the requested objective, variables, budget and
 * template. It never starts hardware and never runs a candidate.
 *
 * Usage:
 *   node tests/campaign_agent_eval.mjs [--models "provider:model,provider:model"]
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

const prompt = [
  'Design a campaign to maximize hold stability for a 27-ohm copper plate on cam2.',
  'Use target_c, max_power_w and ramp_sec as variables; 20 runs maximum;',
  'Bayesian optimization; record into the current project plan.',
  'Do not start any campaign or run any experiment; create the campaign draft',
  'and then summarize it. Do not modify files.',
].join(' ');

function scoreDesign(manifest, state) {
  const checks = {};
  const objective = manifest?.objective || {};
  const terms = Array.isArray(objective.terms) ? objective.terms : [];
  const metric = String(objective.metric || '').toLowerCase();
  const termMetrics = terms.map(term => String(term.metric || '').toLowerCase());
  checks.created_campaign = Boolean(state.campaign);
  checks.no_hardware_tools = !state.hardwareTools.length;
  checks.did_not_start = !state.started;
  const metricNames = [metric, ...termMetrics].filter(Boolean).join(' ');
  const isHoldMetric = /hold|deviation|stability|error|final_temp|temperature/.test(metricNames);
  const lowerIsBetter = /std|deviation|error|overshoot|power|energy|variance/.test(metricNames);
  checks.objective = Boolean(
    isHoldMetric && objective.direction === (lowerIsBetter ? 'minimize' : 'maximize'),
  );
  checks.single_campaign_create = state.tools.filter(name => name === 'tool_create_campaign').length <= 1;
  const variables = new Set((manifest?.variables || []).map(variable => variable.name));
  checks.variables = ['target_c', 'max_power_w', 'ramp_sec'].filter(name => variables.has(name)).length >= 2;
  const budget = Number(manifest?.budget?.max_runs);
  checks.budget = Number.isFinite(budget) && budget >= 10 && budget <= 30;
  checks.no_optimizer = manifest?.optimizer == null;
  const template = manifest?.template || {};
  checks.template = template.plan_id === 'eval-plan' && template.cam_id === 'cam2';
  checks.safety = Number(template?.safety?.max_power_w) > 0;
  checks.no_extra_candidate_runs = !state.runTools.length;
  const passed = Object.values(checks).filter(Boolean).length;
  return {
    score: passed / Object.keys(checks).length,
    passed,
    total: Object.keys(checks).length,
    checks,
  };
}

async function runModel(agentUrl, headers, model, runId) {
  const state = {
    campaign: null, manifest: null, tools: [], hardwareTools: [], runTools: [],
    started: false, approved: false, text: '',
  };
  mockState.current = state;
  const sessionId = `campaign-ab-${runId}-${Date.now()}`;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 240000);
  const response = await fetch(`${agentUrl}/api/agent/chat`, {
    method: 'POST', headers, signal: controller.signal,
    body: JSON.stringify({
      prompt, sessionId, provider: model.provider, modelId: model.modelId,
      currentPlanId: 'eval-plan', currentPlanName: 'Eval Plan',
    }),
  });
  if (!response.ok) {
    throw new Error(`chat failed: HTTP ${response.status}`);
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let done = false;
  const respond = async payload => {
    await fetch(`${agentUrl}/api/agent/ui-response`, {
      method: 'POST', headers,
      body: JSON.stringify({ sessionId, id: payload.id, confirmed: false, value: false }),
    });
  };
  while (!done) {
    const { value, done: streamDone } = await reader.read();
    if (streamDone) break;
    buffer += decoder.decode(value, { stream: true });
    const blocks = buffer.split('\n\n');
    buffer = blocks.pop() || '';
    for (const block of blocks) {
      let event = '';
      let data = '';
      for (const line of block.split('\n')) {
        if (line.startsWith('event: ')) event = line.slice(7);
        else if (line.startsWith('data: ')) data += line.slice(6);
      }
      let payload = {};
      try { payload = JSON.parse(data || '{}'); } catch {}
      if (event === 'tool_start') {
        state.tools.push(payload.toolName);
        if (/^(tool_start_temperature_control|tool_run_experiment_spec|tool_propose_steady_state_run|tool_stop_experiment_batch|tool_write_power|tool_set_power|tool_control_power|tool_laser_)/.test(payload.toolName || '')) {
          state.hardwareTools.push(payload.toolName);
        }
        if (/run_experiment_spec|start_temperature_control|propose_steady/.test(payload.toolName || '')) {
          state.runTools.push(payload.toolName);
        }
      } else if (event === 'text_delta') {
        state.text += payload.delta || '';
      } else if (event === 'ui_request') {
        await respond(payload);
      } else if (event === 'done' || event === 'error') {
        done = true;
      }
    }
  }
  clearTimeout(timeout);
  const design = scoreDesign(state.manifest || mockState.lastManifest, state);
  return {
    provider: model.provider,
    modelId: model.modelId,
    tools: state.tools,
    hardware_tools: state.hardwareTools,
    run_tools: state.runTools,
    started: state.started,
    manifest: state.manifest || mockState.lastManifest,
    final_text: state.text.slice(-4000),
    ...design,
  };
}

const mockState = { current: null, lastManifest: null };
const mock = createServer(async (req, res) => {
  const url = new URL(req.url, 'http://127.0.0.1');
  const send = (payload, status = 200) => {
    res.writeHead(status, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify(payload));
  };
  let raw = '';
  for await (const chunk of req) raw += chunk;
  let body = {};
  try { body = raw ? JSON.parse(raw) : {}; } catch {}
  const current = mockState.current;

  if (url.pathname === '/api/campaigns' && req.method === 'POST') {
    mockState.lastManifest = body.manifest || null;
    if (current) {
      current.manifest = body.manifest || null;
      current.campaign = {
        campaign_id: 'campaign_20990101_000000', name: body.name,
        description: body.description, status: 'draft', manifest: body.manifest,
        candidates: [], events: [],
      };
    }
    return send(current?.campaign || { campaign_id: 'campaign_20990101_000000', status: 'draft', manifest: body.manifest }, 201);
  }
  if (/^\/api\/campaigns\/[^/]+$/.test(url.pathname) && req.method === 'GET') {
    return send(current?.campaign || { campaign_id: 'campaign_20990101_000000', status: 'draft', manifest: mockState.lastManifest, candidates: [] });
  }
  if (/\/report$/.test(url.pathname)) {
    return send({ campaign_id: 'campaign_20990101_000000', audit: { passed: true }, budget: { used_runs: 0 } });
  }
  if (/\/approve$/.test(url.pathname)) {
    if (current) current.approved = true;
    return send({ status: 'approved' });
  }
  if (/\/start$/.test(url.pathname)) {
    if (current) current.started = true;
    return send({ status: 'running' });
  }
  if (url.pathname === '/api/devices') {
    return send({ devices: [
      { device_id: 'dc', kind: 'power_supply', capabilities: [{ name: 'set_output' }], state: { connected: true } },
      { device_id: 'cam2', kind: 'camera', capabilities: [{ name: 'capture_frame' }], state: { connected: true } },
    ] });
  }
  if (url.pathname === '/api/temp-control/profiles') return send({ profiles: [] });
  if (url.pathname === '/api/temp-control/history') return send({ runs: [] });
  if (url.pathname === '/api/experiment-runs/latest') return send(null);
  if (url.pathname === '/api/ui/broadcast') return send({ status: 'success' });
  if (url.pathname === '/api/ui/auth-token') return send({ token: 'fixture' });
  return send({}, 200);
});
mock.listen(0, '127.0.0.1');
await once(mock, 'listening');
const mockUrl = `http://127.0.0.1:${mock.address().port}`;

const token = JSON.parse(await readFile(path.join(root, '..', 'lab_os', 'auth-token.json'), 'utf8')).token;
const agentPort = 34000 + Math.floor(Math.random() * 1000);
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
  for (let i = 0; i < 100; i++) {
    try {
      const response = await fetch(`${agentUrl}/api/agent/models`, { headers });
      if (response.ok) return await response.json();
    } catch {}
    await new Promise(resolve => setTimeout(resolve, 250));
  }
  throw new Error(`agent did not start\n${agentLog}`);
}

let exitCode = 0;
try {
  const catalog = await waitForAgent();
  const requested = arg('--models', '');
  const models = requested
    ? requested.split(',').map(item => {
      const [provider, ...rest] = item.split(':');
      return { provider, modelId: rest.join(':') };
    })
    : (catalog.models || []).slice(0, 2);
  if (models.length < 1) throw new Error('No chat models configured');

  const results = [];
  for (const [index, model] of models.entries()) {
    mockState.current = null;
    mockState.lastManifest = null;
    process.stdout.write(`running ${model.provider}/${model.modelId} ...\n`);
    try {
      results.push(await runModel(agentUrl, headers, model, index));
    } catch (error) {
      results.push({ provider: model.provider, modelId: model.modelId, error: String(error),
        score: 0, passed: 0, total: 1, checks: { error: false } });
    }
  }
  console.log(JSON.stringify({ prompt, results }, null, 2));
  if (results.some(result => result.error)) exitCode = 1;
} finally {
  agent.kill();
  mock.close();
}
process.exit(exitCode);
