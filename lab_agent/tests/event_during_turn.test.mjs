import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { spawn } from 'node:child_process';
import { cp, mkdir, mkdtemp, rm, symlink, unlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { lastTurnContext, setTurnContext, turnContextValue, clearTurnContext } from '../agent_runtime/turn_context.js';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

test('lastTurnContext reads details, falls back to the text, and takes the last one', () => {
  const line = (message) => JSON.stringify({ type: 'custom_message', customType: 'lab_os_context', display: false, ...message });
  const old = line({ content: '[Lab OS context]\nSelected plan: "New Plan_1" (plan_id: plan_b28149ff). Use it.\nApproval mode: Auto. Cards.' });
  assert.deepEqual(lastTurnContext(old), { planId: 'plan_b28149ff', planName: 'New Plan_1', approvalMode: 'auto' });

  const ask = line({ content: '[Lab OS context]\nSelected plan: none. Ask.\nApproval mode: Ask. Cards wait.' });
  assert.deepEqual(lastTurnContext([old, ask].join('\n')), { planId: '', planName: '', approvalMode: 'ask' });

  const structured = line({ content: 'text is ignored', details: { planId: 'p2', planName: 'Two', approvalMode: 'auto' } });
  assert.deepEqual(lastTurnContext([ask, structured, '{"type":"message"}', 'not json'].join('\r\n')),
    { planId: 'p2', planName: 'Two', approvalMode: 'auto' });

  assert.equal(lastTurnContext(''), null);
  assert.equal(lastTurnContext('{"type":"message","message":{"role":"user"}}'), null);
});

test('turnContextValue returns the normalized state that setTurnContext recorded', () => {
  setTurnContext('web-ctx', { planId: 'p1', planName: 'One', approvalMode: 'AUTO' });
  assert.deepEqual(turnContextValue('web-ctx'), { planId: 'p1', planName: 'One', approvalMode: 'ask' });
  setTurnContext('web-ctx', { planId: 'p1', planName: 'One', approvalMode: 'auto' });
  assert.deepEqual(turnContextValue('web-ctx'), { planId: 'p1', planName: 'One', approvalMode: 'auto' });
  clearTurnContext('web-ctx');
  assert.equal(turnContextValue('web-ctx'), null);
});

const listen = async server => {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  return server.address().port;
};
const until = async (check, label, timeoutMs = 30000) => {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await check()) return;
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  throw new Error(`Timed out waiting for ${label}`);
};

// Hardware-test regression: a run finished while the agent's own
// turn was still waiting on it. When that turn ended, the queued event checked
// whether the turn had already reported the run, read the transcript through
// an undefined path, threw, and the unhandled rejection ended the service.
// After the restart, the event turn also ran with no plan in Ask mode.
test('an event queued during a turn does not stop the service, and a restart keeps plan and mode', async t => {
  const fixture = await mkdtemp(path.join(tmpdir(), 'lab-pi-midturn-'));
  const project = path.join(fixture, 'project');
  // Mirrors the repository: <fixture>/project is lab_agent, <fixture>/lab_os the data dir.
  const labOs = path.join(fixture, 'lab_os');
  await mkdir(path.join(project, '.pi/extensions'), { recursive: true });
  await cp(path.join(root, '.pi/extensions/lab_os'), path.join(project, '.pi/extensions/lab_os'), { recursive: true });
  await cp(path.join(root, 'server.js'), path.join(project, 'server.js'));
  await cp(path.join(root, '..', 'shared'), path.join(fixture, 'shared'), { recursive: true });
  await cp(path.join(root, 'agent_runtime'), path.join(project, 'agent_runtime'), { recursive: true });
  await writeFile(path.join(project, 'package.json'), '{"type":"module"}');
  await symlink(path.join(root, 'node_modules'), path.join(project, 'node_modules'), 'junction');

  const session = 'web-midturn';
  const events = [];
  const acks = [];
  const eventRequests = [];
  let delivered = 0;
  const held = Promise.withResolvers();
  const release = Promise.withResolvers();

  const queueEvent = (runId) => {
    events.push({ id: events.length + 1, kind: 'run_event', session_id: session, status: 'pending',
      handled: true, expects_response: false, created_at: new Date().toISOString(),
      payload: { event: 'finished', run_id: runId, status: 'succeeded', reason: 'Protocol completed.' } });
  };
  const json = (res, body, status = 200) => {
    res.writeHead(status, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify(body));
  };
  const sse = (res, content) => {
    const chunk = (d, f) => 'data: ' + JSON.stringify({ id: 'mock', model: 'mock', object: 'chat.completion.chunk',
      choices: [{ index: 0, delta: d, finish_reason: f }] }) + '\n\n';
    res.writeHead(200, { 'Content-Type': 'text/event-stream' });
    res.end(chunk({ role: 'assistant', content }, null) + chunk({}, 'stop') + 'data: [DONE]\n\n');
  };

  const backend = createServer(async (req, res) => {
    let raw = '';
    for await (const chunk of req) raw += chunk;
    const url = new URL(req.url, 'http://fixture');
    if (url.pathname === '/api/agent-events') {
      const after = Number(url.searchParams.get('after') || 0);
      const found = events.filter(e => e.id > after && e.status === 'pending');
      delivered += found.length;
      if (!found.length) await new Promise(resolve => setTimeout(resolve, 100));
      return json(res, { cursor: found.at(-1)?.id ?? after, events: found });
    }
    if (url.pathname === '/api/agent-events/heartbeat') return json(res, { ok: true });
    const ack = url.pathname.match(/^\/api\/agent-events\/(\d+)\/ack$/);
    if (ack) {
      const event = events.find(e => e.id === Number(ack[1]));
      const body = JSON.parse(raw || '{}');
      if (!event || event.status !== 'pending') return json(res, { detail: 'not pending' }, 409);
      event.status = body.status;
      event.note = body.note;
      acks.push({ id: event.id, status: body.status, note: body.note });
      return json(res, event);
    }
    if (url.pathname.startsWith('/api/')) return json(res, {});
    if (url.pathname.endsWith('/models')) return json(res, { data: [{ id: 'mock' }] });

    // Mock model.
    const body = JSON.parse(raw);
    const latest = JSON.stringify((body.messages || []).slice(-3));
    if (latest.includes('[Lab run event]')) {
      eventRequests.push(latest);
      return sse(res, 'Event reported.');
    }
    if (latest.includes('Start the long run')) {
      // The operator's turn waits on the run; the run finishes meanwhile.
      held.resolve();
      await release.promise;
      return sse(res, 'Run run-42 finished; here is the report.');
    }
    return sse(res, 'Recorded response');
  });
  const backendPort = await listen(backend);
  t.after(() => backend.close());
  await mkdir(labOs, { recursive: true });
  await writeFile(path.join(labOs, 'auth-token.json'), '{"token":"fixture-only"}');
  await writeFile(path.join(project, '.pi/model-config.json'), JSON.stringify({ providers: [
    { id: 'mock', name: 'Mock', baseUrl: `http://127.0.0.1:${backendPort}/v1`, apiKey: 'fixture-only' },
  ] }));

  const reserve = createServer();
  const port = await listen(reserve);
  await new Promise(resolve => reserve.close(resolve));
  const env = { ...process.env, LAB_AGENT_URL: `http://127.0.0.1:${port}`,
    PI_CODING_AGENT_DIR: path.join(fixture, 'agent'),
    LAB_BACKEND_URL: `http://127.0.0.1:${backendPort}`, PI_OFFLINE: '1' };
  const origin = `http://127.0.0.1:${port}/api/agent`;
  const headers = { 'Content-Type': 'application/json', 'X-Auth-Token': 'fixture-only' };
  let child;
  let log = '';
  async function stop() {
    if (child && child.exitCode === null && !child.killed) {
      const exited = once(child, 'exit');
      child.kill();
      await exited;
    }
  }
  async function start() {
    child = spawn(process.execPath, ['server.js'], { cwd: project, env, windowsHide: true, stdio: 'pipe' });
    child.stderr.on('data', d => { log += d; });
    child.stdout.on('data', d => { log += d; });
    for (let i = 0; i < 120; i++) {
      if (child.exitCode !== null) throw Error(log);
      try { if ((await fetch(origin + '/sessions', { headers })).ok) return; } catch {}
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    throw Error('Fixture service failed to start: ' + log);
  }
  t.after(async () => {
    release.resolve();
    await stop();
    await unlink(path.join(project, 'node_modules'));
    if (path.dirname(path.resolve(fixture)) === path.resolve(tmpdir()) && path.basename(fixture).startsWith('lab-pi-midturn-')) {
      await rm(fixture, { recursive: true, force: true });
    }
  });
  const withLog = error => { throw new Error(error.message + '\n' + log); };

  await start();
  const turn = fetch(origin + '/chat', { method: 'POST', headers, body: JSON.stringify({
    prompt: 'Start the long run', sessionId: session, provider: 'mock', modelId: 'mock',
    permissionMode: 'auto', currentPlanId: 'plan_b28149ff', currentPlanName: 'New Plan_1',
  }) }).then(r => r.text());

  // The run's event reaches the service while the turn is still open.
  await held.promise;
  queueEvent('run-42');
  await until(() => delivered >= 1, 'event delivery').catch(withLog);
  release.resolve();
  assert.match(await turn, /run-42 finished/);

  await until(() => events[0].status !== 'pending', 'mid-turn event ack').catch(withLog);
  // Acked without a new turn; the note keeps what the active turn said (for Activity).
  assert.deepEqual(acks[0], { id: 1, status: 'acked', note: 'Replied: Run run-42 finished; here is the report.' });
  assert.equal(eventRequests.length, 0, 'no second reporting turn for a run the turn already reported');
  await new Promise(resolve => setTimeout(resolve, 300));
  assert.equal(child.exitCode, null, 'the agent service is still running:\n' + log);

  // Restart: the next event reopens the session from disk with the
  // operator's plan and approval mode, not "no plan, Ask".
  await stop();
  queueEvent('run-43');
  await start();
  await until(() => events[1].status !== 'pending', 'post-restart event ack').catch(withLog);
  assert.equal(acks[1].status, 'acked');
  assert.match(acks[1].note, /^Replied: /);
  assert.equal(eventRequests.length, 1);
  assert.match(eventRequests[0], /Selected plan: \\"New Plan_1\\" \(plan_id: plan_b28149ff\)/);
  assert.match(eventRequests[0], /Approval mode: Auto/);

  // The chat shows a marker where the platform prompted the agent, then its reply.
  const saved = await (await fetch(`${origin}/sessions/${session}`, { headers })).json();
  const markerAt = saved.messages.findIndex(m => m.role === 'event');
  assert.equal(saved.messages[markerAt]?.content, 'Run run-43 finished (succeeded)');
  assert.equal(saved.messages[markerAt + 1]?.content, 'Event reported.');
  assert.ok(!saved.messages.some(m => m.role === 'user' && /\[Lab run event\]/.test(m.content)));
});
