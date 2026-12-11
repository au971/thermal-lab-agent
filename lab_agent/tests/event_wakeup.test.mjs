import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { spawn } from 'node:child_process';
import { cp, mkdir, mkdtemp, rm, symlink, unlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const listen = async server => {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  return server.address().port;
};
const until = async (check, label, timeoutMs = 60000) => {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await check()) return;
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  throw new Error(`Timed out waiting for ${label}`);
};

// A campaign in agent mode runs to completion on events alone: every finished
// candidate wakes the session, the agent submits the next one, and nobody sends
// a chat message. The agent service is killed in the middle of a turn; the
// event it was handling is not lost, and no candidate is submitted twice.
test('events drive a campaign to completion across an agent restart', async t => {
  const fixture = await mkdtemp(path.join(tmpdir(), 'lab-pi-wakeup-'));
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

  const session = 'web-camp';
  const campaign = { id: 'c1', status: 'running', candidates: [] };
  const events = [];
  const acks = [];
  const submits = [];
  let campaignPrompts = 0;
  const held = Promise.withResolvers();
  const release = Promise.withResolvers();

  const queueEvent = (payload, sessionId = session) => {
    events.push({ id: events.length + 1, kind: 'run_event', session_id: sessionId, status: 'pending',
      handled: true, expects_response: false, created_at: new Date().toISOString(), payload });
  };
  const decision = (runId, reason) => queueEvent({
    event: 'campaign_decision', campaign_id: campaign.id, campaign_name: 'Wakeup',
    reason, run_id: runId, run_status: runId ? 'succeeded' : undefined,
    remaining_runs: 3 - submits.length, needs_agent: true,
  });
  const json = (res, body, status = 200) => {
    res.writeHead(status, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify(body));
  };
  const sse = (res, delta, finish) => {
    const event = (d, f) => 'data: ' + JSON.stringify({ id: 'mock', model: 'mock', object: 'chat.completion.chunk',
      choices: [{ index: 0, delta: d, finish_reason: f }] }) + '\n\n';
    res.writeHead(200, { 'Content-Type': 'text/event-stream' });
    res.end(event(delta, null) + event({}, finish) + 'data: [DONE]\n\n');
  };

  const backend = createServer(async (req, res) => {
    let raw = '';
    for await (const chunk of req) raw += chunk;
    const url = new URL(req.url, 'http://fixture');
    if (url.pathname === '/api/agent-events') {
      const after = Number(url.searchParams.get('after') || 0);
      const found = events.filter(e => e.id > after && e.status === 'pending');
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
    if (url.pathname === `/api/campaigns/${campaign.id}`) {
      return json(res, { campaign_id: campaign.id, status: campaign.status, candidates: campaign.candidates });
    }
    if (url.pathname === `/api/campaigns/${campaign.id}/candidates` && req.method === 'POST') {
      const body = JSON.parse(raw);
      submits.push(body.parameters);
      const candidate = { candidate_id: `cand-${submits.length}`, status: 'completed' };
      campaign.candidates.push(candidate);
      if (submits.length < 3) decision(`run-${submits.length}`, 'candidate_finished');
      else campaign.status = 'completed';
      return json(res, { candidate, campaign: { status: campaign.status } });
    }
    if (url.pathname.startsWith('/api/')) return json(res, {});
    if (url.pathname.endsWith('/models')) return json(res, { data: [{ id: 'mock' }] });

    // Mock model.
    const body = JSON.parse(raw);
    const messages = body.messages || [];
    const last = messages.at(-1);
    const latest = last?.role === 'user' ? JSON.stringify(messages.slice(-2)) : '';
    if (latest.includes('[Lab campaign]')) {
      campaignPrompts += 1;
      if (campaignPrompts === 2) {
        // Second decision: the agent service dies while this turn runs.
        held.resolve();
        await release.promise;
        return res.destroy();
      }
      const id = latest.match(/campaign_id=\\"([^\\"]+)\\"/)?.[1];
      const tool_calls = [{ index: 0, id: `submit-${campaignPrompts}`, type: 'function', function: {
        name: 'tool_campaign',
        arguments: JSON.stringify({ action: 'submit', campaign_id: id, parameters: { power_w: 2 + submits.length } }),
      } }];
      return sse(res, { role: 'assistant', tool_calls }, 'tool_calls');
    }
    if (last?.role === 'tool') return sse(res, { role: 'assistant', content: 'Submitted the next candidate.' }, 'stop');
    return sse(res, { role: 'assistant', content: 'Recorded response' }, 'stop');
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
    if (path.dirname(path.resolve(fixture)) === path.resolve(tmpdir()) && path.basename(fixture).startsWith('lab-pi-wakeup-')) {
      await rm(fixture, { recursive: true, force: true });
    }
  });

  await start();
  // The operator's only message: it creates the conversation the campaign wakes.
  const opened = await (await fetch(origin + '/chat', { method: 'POST', headers,
    body: JSON.stringify({ prompt: 'Run the wakeup campaign', sessionId: session, provider: 'mock', modelId: 'mock' }) })).text();
  assert.match(opened, /Recorded response/);

  decision(null, 'waiting_for_first_candidate');
  await until(() => submits.length === 1 && acks.some(a => a.id === 1), 'first candidate', 30000)
    .catch(error => { throw new Error(error.message + '\n' + log); });
  // The ack note carries the start of the agent's reply for the Activity timeline.
  assert.deepEqual(acks.find(a => a.id === 1), { id: 1, status: 'acked', note: 'Replied: Submitted the next candidate.' });

  // The second decision's turn is in flight when the agent service dies.
  await held.promise;
  assert.equal(events[1].status, 'pending', 'an event is not acked before its turn ran');
  await stop();
  release.resolve();
  assert.equal(events[1].status, 'pending');

  // After the restart the session is not loaded; the event reopens it from disk.
  await start();
  await until(() => campaign.status === 'completed' && events.every(e => e.status !== 'pending'),
    'campaign completion', 60000).catch(error => { throw new Error(error.message + '\n' + log); });

  assert.deepEqual(submits, [{ power_w: 2 }, { power_w: 3 }, { power_w: 4 }]);
  assert.deepEqual(acks.map(a => [a.id, a.status]), [[1, 'acked'], [2, 'acked'], [3, 'acked']]);
  assert.equal(campaignPrompts, 4, 'the interrupted decision ran once more, the others once');

  // An event for a conversation that does not exist is dropped with a reason.
  queueEvent({ event: 'finished', run_id: 'run-x', status: 'succeeded' }, 'web-missing');
  await until(() => events[3].status !== 'pending', 'missing-session event');
  assert.equal(events[3].status, 'dropped');
  assert.match(events[3].note, /cannot take the event/);
});
