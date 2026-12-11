import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { once } from 'node:events';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { DefaultResourceLoader, getAgentDir } from '@earendil-works/pi-coding-agent';
import { policyAnswer, policyAnswers } from '../agent_runtime/approval.js';
import { clearTurnContext, requestTitle, setTurnRequest, turnRequest } from '../agent_runtime/turn_context.js';

// tool_run / tool_runs / tool_campaign(wait) against a fixture backend: every
// shape is one POST /api/protocols/run, and run control goes through the run
// and protocol routes.

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

// One fixture server for the file: utils/api.ts reads LAB_BACKEND_URL once
// when the extension module first loads.
const requests = [];
let handler = () => undefined;
const backend = createServer(async (req, res) => {
  let raw = '';
  for await (const chunk of req) raw += chunk;
  const url = new URL(req.url, 'http://fixture');
  const body = raw ? JSON.parse(raw) : null;
  requests.push({ method: req.method, path: url.pathname, body });
  res.setHeader('Content-Type', 'application/json');
  const custom = handler(url.pathname, body, req.method);
  if (custom !== undefined) return res.end(JSON.stringify(custom));
  if (url.pathname === '/api/protocols/run') {
    return res.end(JSON.stringify({ status: 'started', run_id: 'protocol_1' }));
  }
  if (url.pathname.startsWith('/api/skills/')) {
    return res.end(JSON.stringify({
      name: 'Sweep', slug: 'sweep', version: 2, source: 'lab.record("x", 1)',
      variables: { power_w: 2, repeats: 3 },
    }));
  }
  if (url.pathname.startsWith('/api/plans/')) return res.end(JSON.stringify({}));
  return res.end(JSON.stringify({ status: 'ok' }));
});
backend.listen(0, '127.0.0.1');
await once(backend, 'listening');
backend.unref();
process.env.LAB_BACKEND_URL = `http://127.0.0.1:${backend.address().port}`;
const loader = new DefaultResourceLoader({ cwd: root, agentDir: getAgentDir() });
await loader.reload();

async function fixture(_t, nextHandler = () => undefined) {
  requests.length = 0;
  handler = nextHandler;
  const tool = name => {
    const ext = loader.getExtensions().extensions.find(item => item.tools.has(name));
    assert.ok(ext, `tool ${name} not loaded`);
    return ext.tools.get(name).definition;
  };
  return { requests, tool };
}

function ctx(choice = 'Start') {
  const cards = [];
  return {
    cards,
    ui: {
      select: async title => { cards.push(title); return choice; },
      input: async () => 'lower the power',
      confirm: async () => true,
      notify: () => {},
    },
    sessionManager: { getSessionId: () => 'session-1' },
  };
}

const runs = list => list.filter(r => r.path === '/api/protocols/run');

test('every tool_run shape submits one protocol run', async t => {
  const { requests, tool } = await fixture(t);
  const run = tool('tool_run');
  const shapes = [
    [{ target_c: 50, cam_id: 'cam2', max_power_w: 6 }, 'target'],
    [{ steps: [{ type: 'wait', until: { max_sec: 10 } }], safety: { max_power_w: 6 }, plan_id: 'p' }, 'spec'],
    [{ rounds: [{ cam: 'cam2', heat_sec: 10 }], plan_id: 'p' }, 'loop'],
    [{ heat_duration_sec: 30, cool_duration_sec: 30, plan_id: 'p' }, 'timed'],
    [{ preset: 'steady_state' }, 'steady'],
    [{ preset: 'cool', cam_id: 'cam2', below_c: 35 }, 'cool'],
    [{ preset: 'calibrate', cam_id: 'cam3', power_w: 4, duration_sec: 90 }, 'calibrate'],
  ];
  for (const [params, shape] of shapes) {
    const result = await run.execute('id', params, undefined, undefined, ctx());
    assert.equal(result.details.shape, shape);
    assert.equal(result.details.run_id, 'protocol_1');
    assert.equal(runs(requests).at(-1).body.recipe.shape, shape);
  }
  const calibrate = runs(requests).at(-1).body.recipe.params;
  assert.deepEqual([calibrate.cam_id, calibrate.power_w, calibrate.duration_sec, calibrate.max_power_w],
                   ['cam3', 4, 90, 6]);
  assert.equal(runs(requests).length, shapes.length);
  // Removed bypass routes are never called.
  assert.ok(!requests.some(r => /temp-control\/start|experiment-runs\/(spec|steady-state)/.test(r.path)));
});

test('tool_run groups its runs under the user request the turn serves', async t => {
  const { requests, tool } = await fixture(t);
  const run = tool('tool_run');
  const target = { target_c: 50, cam_id: 'cam2', max_power_w: 6 };
  clearTurnContext('session-1');

  // No request recorded (e.g. MCP-like callers): nothing is invented.
  await run.execute('id', target, undefined, undefined, ctx());
  assert.equal(runs(requests).at(-1).body.task_id, undefined);
  assert.equal(runs(requests).at(-1).body.task_title, undefined);

  setTurnRequest('session-1', { id: 'turn-7', prompt: '\n  找出 60 秒内加热到 50 °C 的最小功率\n最多做 4 次实验' });
  await run.execute('id', target, undefined, undefined, ctx());
  await run.execute('id', { ...target, max_power_w: 7 }, undefined, undefined, ctx());
  const [first, second] = runs(requests).slice(-2).map(r => r.body);
  assert.equal(first.task_id, 'req-turn-7');
  assert.equal(second.task_id, 'req-turn-7');
  assert.equal(first.task_title, '找出 60 秒内加热到 50 °C 的最小功率');

  // An explicit task_id joins an earlier group; the title still names the request.
  await run.execute('id', { ...target, task_id: 'req-turn-3' }, undefined, undefined, ctx());
  assert.equal(runs(requests).at(-1).body.task_id, 'req-turn-3');
  clearTurnContext('session-1');
});

test('cool waits without a card; timed forwards the DC supply setting', async t => {
  const { requests, tool } = await fixture(t);
  const run = tool('tool_run');
  const card = ctx();
  await run.execute('id', { preset: 'cool', cam_id: 'cam2', below_c: 35, max_wait_sec: 600 },
                    undefined, undefined, card);
  assert.equal(card.cards.length, 0); // passive: outputs off and camera reads only
  assert.deepEqual(runs(requests).at(-1).body.recipe,
                   { shape: 'cool', params: { cam_id: 'cam2', below_c: 35, max_sec: 600, sample_sec: 15 } });
  await assert.rejects(run.execute('id', { preset: 'cool', cam_id: 'cam2' }, undefined, undefined, ctx()),
                       /below_c/);

  await run.execute('id', { heat_duration_sec: 30, cool_duration_sec: 30, plan_id: 'p',
                            start_mode: 'Start with DC', voltage: 14, current: 0.8 },
                    undefined, undefined, ctx());
  const timed = runs(requests).at(-1).body.recipe.params;
  assert.deepEqual([timed.voltage, timed.current], [14, 0.8]);
});

test('requestTitle keeps the first non-empty line, collapsed and capped', () => {
  assert.equal(requestTitle('  a   b \n c'), 'a b');
  assert.equal(requestTitle(''), '');
  assert.equal(requestTitle('x'.repeat(200)).length, 120);
  assert.equal(setTurnRequest('', { id: 't' }), null);
  assert.equal(turnRequest('nobody'), null);
});

test('tool_run rejects zero or several shapes', async t => {
  const { requests, tool } = await fixture(t);
  const run = tool('tool_run');
  await assert.rejects(run.execute('id', {}, undefined, undefined, ctx()), /exactly one/);
  await assert.rejects(
    run.execute('id', { target_c: 50, rounds: [{ cam: 'cam2' }] }, undefined, undefined, ctx()),
    /exactly one.*target/,
  );
  assert.equal(runs(requests).length, 0);
});

test('code: actuating protocols get a card, read-only ones do not', async t => {
  const { requests, tool } = await fixture(t);
  const run = tool('tool_run');
  const readOnly = ctx();
  await run.execute('id', { source: 'lab.record("t", lab.read("temperature", cam_id="cam2"))' },
                    undefined, undefined, readOnly);
  assert.equal(readOnly.cards.length, 0);
  const actuating = ctx();
  await run.execute('id', { name: 'Open loop', source: 'lab.set_output("CH1", 5, 0.2)', devices: ['dc:CH1'] },
                    undefined, undefined, actuating);
  assert.equal(actuating.cards.length, 1);
  const body = runs(requests).at(-1).body;
  assert.equal(body.source, 'lab.set_output("CH1", 5, 0.2)');
  assert.deepEqual(body.devices, ['dc:CH1']);
  assert.equal(body.session_id, 'session-1');
});

test('skill: defaults merge with overrides and the skill is recorded', async t => {
  const { requests, tool } = await fixture(t);
  await tool('tool_run').execute('id', { skill: 'sweep', variables: { repeats: 5 } },
                                 undefined, undefined, ctx());
  const body = runs(requests).at(-1).body;
  assert.equal(body.skill, 'sweep');
  assert.deepEqual(body.variables, { power_w: 2, repeats: 5 });
  assert.equal(body.source, 'lab.record("x", 1)');
});

test('cancel and modify never submit; auto_approve=false skips the card', async t => {
  const { requests, tool } = await fixture(t);
  const run = tool('tool_run');
  const params = { target_c: 50, cam_id: 'cam2', max_power_w: 6 };
  const cancelled = await run.execute('id', params, undefined, undefined, ctx('Cancel'));
  assert.equal(cancelled.details.status, 'cancelled');
  const modified = await run.execute('id', params, undefined, undefined, ctx('Modify'));
  assert.equal(modified.details.status, 'modified');
  assert.match(modified.content[0].text, /lower the power/);
  assert.equal(runs(requests).length, 0);

  const pending = ctx();
  const result = await run.execute('id', { ...params, auto_approve: false }, undefined, undefined, pending);
  assert.equal(pending.cards.length, 0);
  assert.equal(result.details.status, 'awaiting_approval');
  assert.equal(runs(requests).at(-1).body.auto_approve, false);
});

test('auto mode approves the start, plan and never answers a question', async t => {
  // Drive each card through the real auto policy: the answer comes only from
  // the structured choices, never from option wording.
  const { requests, tool } = await fixture(t);
  const cards = [];
  const autoCtx = {
    ui: {
      select: async (title, options, opts = {}) => {
        const fields = { title, options, choices: opts.choices, kind: opts.kind };
        cards.push(fields);
        return policyAnswers('select', fields) ? policyAnswer('select', fields) : 'cam2';
      },
      input: async () => '',
      confirm: async () => true,
      notify: () => {},
    },
    sessionManager: { getSessionId: () => 'session-1' },
  };
  const started = await tool('tool_run').execute(
    'id', { target_c: 50, cam_id: 'cam2', max_power_w: 6 }, undefined, undefined, autoCtx);
  assert.equal(cards[0].choices.find(choice => choice.value === 'approve').label, 'Start');
  assert.notEqual(started.details.status, 'cancelled');
  assert.equal(runs(requests).length, 1);

  const plan = await tool('tool_propose_plan').execute('id', {
    goal: 'Heat to 50 °C', steps: [{ title: 'Heat' }],
  }, undefined, undefined, autoCtx);
  assert.equal(plan.details.approved, true);

  const question = await tool('tool_ask_experiment_question').execute('id', {
    question: 'Which camera?',
    options: [
      { label: 'cam1', description: 'left plate' },
      { label: 'cam2', description: 'right plate' },
    ],
  }, undefined, undefined, autoCtx);
  assert.equal(cards.at(-1).kind, 'question');
  assert.equal(question.details.value, 'cam2');
});

test('tool_runs routes stop, steering and withdraw to the run APIs', async t => {
  const { requests, tool } = await fixture(t, (pathname) => {
    if (pathname === '/api/experiment-runs/latest') {
      return { run_id: 'protocol_9', status: 'running', phase: 'running' };
    }
    if (pathname.endsWith('/cancel')) return { status: 'running', phase: 'stopping' };
    return undefined;
  });
  const runsTool = tool('tool_runs');
  const stopped = await runsTool.execute('id', { action: 'stop' }, undefined, undefined, ctx());
  assert.equal(stopped.details.run_id, 'protocol_9');
  assert.ok(requests.some(r => r.path === '/api/experiment-runs/protocol_9/cancel'));

  await runsTool.execute('id', { action: 'modify', run_id: 'protocol_9', variables: { power_w: 3 } },
                         undefined, undefined, ctx());
  const command = requests.find(r => r.path === '/api/protocols/protocol_9/command');
  assert.deepEqual(command.body, { action: 'modify', variables: { power_w: 3 } });

  await runsTool.execute('id', { action: 'withdraw', run_id: 'protocol_9' }, undefined, undefined, ctx());
  assert.ok(requests.some(r => r.path === '/api/experiment-runs/protocol_9/withdraw'));
  await assert.rejects(runsTool.execute('id', { action: 'pause' }, undefined, undefined, ctx()), /requires run_id/);
});

test('tool_runs stop without an active run stops the controller', async t => {
  const { requests, tool } = await fixture(t, (pathname) => {
    if (pathname === '/api/experiment-runs/latest') return { run_id: 'old', status: 'succeeded' };
    if (pathname === '/api/temp-control/stop') return { status: 'stopped' };
    return undefined;
  });
  const result = await tool('tool_runs').execute('id', { action: 'stop' }, undefined, undefined, ctx());
  assert.match(result.content[0].text, /stopped/);
  assert.ok(requests.some(r => r.path === '/api/temp-control/stop'));
  assert.ok(!requests.some(r => r.path.endsWith('/cancel')));
});

test('tool_runs wait returns when the run becomes terminal', async t => {
  let polls = 0;
  const { tool } = await fixture(t, (pathname) => {
    if (pathname === '/api/experiment-runs/protocol_2') {
      polls += 1;
      return { run_id: 'protocol_2', status: polls > 1 ? 'succeeded' : 'running', phase: 'running' };
    }
    if (pathname === '/api/temp-control/status') return { running: false };
    return undefined;
  });
  const result = await tool('tool_runs').execute('id', { action: 'wait', run_id: 'protocol_2', max_wait_sec: 10 },
                                                 undefined, undefined, ctx());
  assert.equal(result.details.status, 'succeeded');
});

test('tool_campaign wait returns when a candidate changes', async t => {
  let polls = 0;
  const { tool } = await fixture(t, (pathname) => {
    if (pathname === '/api/campaigns/c1') {
      polls += 1;
      return { campaign_id: 'c1', status: 'running',
               candidates: [{ candidate_id: 'k1', status: polls > 1 ? 'running' : 'proposed' }] };
    }
    return undefined;
  });
  const result = await tool('tool_campaign').execute('id', { action: 'wait', campaign_id: 'c1', max_wait_sec: 10 },
                                                     undefined, undefined, ctx());
  assert.equal(result.details.changed, true);
});
