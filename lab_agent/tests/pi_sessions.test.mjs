import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { spawn } from 'node:child_process';
import { access, cp, mkdir, mkdtemp, readdir, readFile, rm, symlink, unlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { DefaultResourceLoader, SessionManager, VERSION } from '@earendil-works/pi-coding-agent';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const listen = async server => {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  return server.address().port;
};

test('native web sessions resume after process restart; terminal history is observable; reviewer has no tools', async t => {
  const fixture = await mkdtemp(path.join(tmpdir(), 'lab-pi-session-'));
  const project = path.join(fixture, 'project');
  // Mirrors the repository: <fixture>/project is lab_agent, <fixture>/lab_os the data dir.
  const labOs = path.join(fixture, 'lab_os');
  await mkdir(path.join(project, '.pi/extensions'), {recursive: true});
  await cp(path.join(root, '.pi/extensions/lab_os'), path.join(project, '.pi/extensions/lab_os'), {recursive: true});
  await cp(path.join(root, 'server.js'), path.join(project, 'server.js'));
  await cp(path.join(root, '..', 'shared'), path.join(fixture, 'shared'), {recursive: true});
  await cp(path.join(root, 'agent_runtime'), path.join(project, 'agent_runtime'), {recursive: true});
  await writeFile(path.join(project, 'package.json'), '{"type":"module"}');
  await symlink(path.join(root, 'node_modules'), path.join(project, 'node_modules'), 'junction');

  const headers = {'Content-Type': 'application/json', 'X-Auth-Token': 'fixture-only'};
  const calls = [];
  const hardwarePaths = [];
  const busy = Promise.withResolvers();
  const release = Promise.withResolvers();
  const batch = '20260101_010000';
  // Backend agent-event queue fixture: one attempt_review request, released on demand.
  const agentEvents = {release: false, delivered: false, heartbeats: [], respond: Promise.withResolvers()};
  const provider = createServer(async (req, res) => {
    if (req.url.startsWith('/api/agent-events')) {
      let raw = '';
      for await (const chunk of req) raw += chunk;
      res.writeHead(200, {'Content-Type': 'application/json'});
      if (req.url === '/api/agent-events/heartbeat') {
        agentEvents.heartbeats.push(JSON.parse(raw));
        return res.end('{"ok":true}');
      }
      if (req.url === '/api/agent-events/1/respond') {
        agentEvents.respond.resolve(JSON.parse(raw).response);
        return res.end('{"status":"responded"}');
      }
      if (agentEvents.release && !agentEvents.delivered) {
        agentEvents.delivered = true;
        return res.end(JSON.stringify({cursor: 1, events: [{id: 1, kind: 'attempt_review',
          status: 'pending', expects_response: true,
          payload: {plan: {reviewer_provider: 'mock', reviewer_model: 'mock'}, evidence: {}, remaining_sec: 600}}]}));
      }
      await new Promise(resolve => setTimeout(resolve, 50));
      return res.end(JSON.stringify({cursor: 0, events: []}));
    }
    if (req.url.startsWith('/api/')) {
      hardwarePaths.push(req.url);
      if (req.url === '/api/temp-control/profiles') await new Promise(resolve => setTimeout(resolve, 220));
      let raw = '';
      for await (const chunk of req) raw += chunk;
      const data = JSON.parse(raw || '{}');
      res.writeHead(200, {'Content-Type': 'application/json'});
      return res.end(JSON.stringify({run_id:batch, batch_id:batch,
        status:req.url.endsWith('/approve') ? 'queued' : 'awaiting_approval',
        plan:{...data, device_id:'mp711057', expected_resistance_ohm:[23,32], spec:data, ...data.safety}}));
    }
    if (req.url.endsWith('/models')) {
      res.writeHead(200, {'Content-Type': 'application/json'});
      return res.end(JSON.stringify({data: [{id: 'mock'}]}));
    }
    let raw = '';
    for await (const chunk of req) raw += chunk;
    const body = JSON.parse(raw);
    calls.push(body);
    // The prompt is the last user message, or the one before it when the hidden
    // [Lab OS context] message (appended after the prompt) is re-sent.
    const latest = body.messages.at(-1)?.role === 'user' ? JSON.stringify(body.messages.slice(-2)) : '';
    if (latest.includes('Hold for deletion test')) {
      busy.resolve();
      await release.promise;
    }
    const review = JSON.stringify(body.messages).includes('extend_hold_sec');
    const content = review ? JSON.stringify({reason: 'Allow more settling time', extend_hold_sec: 60}) : 'Recorded response';
    res.writeHead(200, {'Content-Type': 'text/event-stream'});
    const event = (delta, finish_reason) => 'data: ' + JSON.stringify({id:'mock', model:'mock', object:'chat.completion.chunk',
      choices:[{index:0, delta, finish_reason}]}) + '\n\n';
    if (latest.includes('Time two fixture calls')) {
      const names = ['tool_list_thermal_profiles', 'tool_get_temperature_history'];
      const tool_calls = names.map((name, index) => ({index, id:'timed-' + index, type:'function', function:{name, arguments:'{}'}}));
      return res.end(event({role:'assistant', tool_calls}, null) + event({}, 'tool_calls') + 'data: [DONE]\n\n');
    }
    res.end(event({role:'assistant', reasoning_content:'Checking temporary data'}, null)
      + event({content}, null) + event({}, 'stop') + 'data: [DONE]\n\n');
  });
  const providerPort = await listen(provider);
  t.after(() => provider.close());
  await mkdir(labOs, { recursive: true });
  await writeFile(path.join(labOs, 'auth-token.json'), '{"token":"fixture-only"}');
  await writeFile(path.join(project, '.pi/model-config.json'), JSON.stringify({providers:[
    {id:'mock', name:'Mock', baseUrl:'http://127.0.0.1:' + providerPort + '/v1', apiKey:'fixture-only'}
  ]}));

  const reserve = createServer();
  const port = await listen(reserve);
  await new Promise(resolve => reserve.close(resolve));
  const agentDir = path.join(fixture, 'agent');
  const env = {...process.env, LAB_AGENT_URL:'http://127.0.0.1:' + port, PI_CODING_AGENT_DIR:agentDir,
    LAB_BACKEND_URL:'http://127.0.0.1:' + providerPort, PI_OFFLINE:'1'};
  const origin = 'http://127.0.0.1:' + port + '/api/agent';
  let child;
  let fixtureLog = '';
  async function stop() {
    if (child && child.exitCode === null && !child.killed) {
      const exited = once(child, 'exit');
      child.kill();
      await exited;
    }
  }
  t.after(async () => {
    await stop();
    await unlink(path.join(project, 'node_modules'));
    if (path.dirname(path.resolve(fixture)) === path.resolve(tmpdir()) && path.basename(fixture).startsWith('lab-pi-session-')) {
      await rm(fixture, {recursive:true, force:true});
    }
  });
  async function start() {
    child = spawn(process.execPath, ['server.js'], {cwd:project, env, windowsHide:true, stdio:'pipe'});
    let log = '';
    child.stderr.on('data', d => {log += d; fixtureLog += d});
    for (let i=0; i<120; i++) {
      if (child.exitCode !== null) throw Error(log);
      try { if ((await fetch(origin + '/sessions', {headers})).ok) return; } catch {}
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    throw Error('Fixture service failed to start: ' + log);
  }
  const post = (route, body) => fetch(origin + route, {method:'POST', headers, body:JSON.stringify(body)});
  const session = 'web-integration';
  const remove = id => fetch(origin + '/sessions/' + id, {method:'DELETE', headers});
  const turn = prompt => post('/chat', {prompt, sessionId:session, provider:'mock', modelId:'mock'}).then(r=>r.text());
  const turnIn = (prompt, id) => post('/chat', {prompt, sessionId:id, provider:'mock', modelId:'mock'}).then(r=>r.text());

  await start();
  const initialMode = await (await fetch(origin + '/approval-mode?sessionId=mode-test', {headers})).json();
  assert.equal(initialMode.mode, 'ask');
  assert.equal((await post('/approval-mode', {sessionId:'mode-test', mode:'auto'})).status, 200);
  const autoMode = await (await fetch(origin + '/approval-mode?sessionId=mode-test', {headers})).json();
  assert.equal(autoMode.mode, 'auto');
  assert.equal((await post('/approval-mode', {sessionId:'mode-test', mode:'bogus'})).status, 400);
  const modelCatalog = await (await fetch(origin + '/models', {headers})).json();
  assert.equal(modelCatalog.piVersion, VERSION);
  assert.ok(Array.isArray(modelCatalog.models));
  const firstTurn = await turn('First measurement question');
  assert.match(firstTurn, /Recorded response/);
  assert.match(firstTurn, /event: model\ndata: \{"model":"mock"\}/);
  assert.match(firstTurn, /event: thinking_start[\s\S]+event: thinking_delta[\s\S]+event: thinking_end[\s\S]+event: text_delta/);
  assert.ok(calls.at(-1).tools.some(tool => tool.function.name === 'tool_run'));
  await stop();
  await start();
  const history = await (await fetch(origin + '/sessions/' + session, {headers})).json();
  assert.deepEqual(history.messages.map(m=>m.content), ['First measurement question', 'Recorded response']);
  const context = await (await fetch(origin + '/context-usage?sessionId=' + session, {headers})).json();
  assert.equal(context.loaded, true);
  assert.equal(history.messages[1].modelLabel, 'mock');
  assert.match(await turn('Continue the previous discussion'), /Recorded response/);
  assert.ok(JSON.stringify(calls.at(-1).messages).includes('First measurement question'));

  // Switching the selected plan or the approval mode keeps the session: same
  // id, same history, same static system prompt. The new state arrives as one
  // hidden context message that never shows up in the chat history.
  const switchSession = 'web-switch';
  const switchTurn = (prompt, extra) => post('/chat', {prompt, sessionId:switchSession,
    provider:'mock', modelId:'mock', ...extra}).then(r => r.text());
  await switchTurn('Before the switch', {currentPlanId:'1', currentPlanName:'alpha', permissionMode:'ask'});
  const systemBefore = calls.at(-1).messages[0];
  assert.equal(systemBefore.role, 'system');
  assert.ok(!JSON.stringify(systemBefore).includes('alpha'));
  assert.ok(JSON.stringify(calls.at(-1).messages).includes('Selected plan: \\"alpha\\"'));
  await switchTurn('Same context again', {currentPlanId:'1', currentPlanName:'alpha', permissionMode:'ask'});
  const unchanged = JSON.stringify(calls.at(-1).messages);
  assert.equal(unchanged.split('Selected plan:').length - 1, 1, 'unchanged context is not repeated');
  await switchTurn('After the switch', {currentPlanId:'2', currentPlanName:'beta', permissionMode:'auto'});
  const switched = calls.at(-1).messages;
  assert.deepEqual(switched[0], systemBefore);
  const switchedText = JSON.stringify(switched);
  assert.ok(switchedText.includes('Before the switch'));
  assert.ok(switchedText.includes('Same context again'));
  assert.ok(switchedText.includes('Selected plan: \\"beta\\"'));
  assert.ok(switchedText.includes('Approval mode: Auto'));
  const switchedSessions = (await (await fetch(origin + '/sessions', {headers})).json())
    .filter(item => item.id === switchSession);
  assert.equal(switchedSessions.length, 1);
  const switchHistory = await (await fetch(origin + '/sessions/' + switchSession, {headers})).json();
  assert.deepEqual(switchHistory.messages.map(m => m.content), [
    'Before the switch', 'Recorded response', 'Same context again', 'Recorded response',
    'After the switch', 'Recorded response',
  ]);

  // Rename and rewind are exposed by the runtime adapter.
  const historySession = 'web-history';
  await turnIn('Warm up', historySession);
  await turnIn('Original question', historySession);
  const renamed = await fetch(origin + '/sessions/' + historySession, {
    method:'PATCH', headers, body:JSON.stringify({name:'Renamed run'}),
  });
  assert.equal(renamed.status, 200);
  const listed = await (await fetch(origin + '/sessions', {headers})).json();
  assert.equal(listed.find(item => item.id === historySession)?.title, 'Renamed run');
  const rewound = await (await fetch(origin + '/sessions/' + historySession + '/rewind', {
    method:'POST', headers, body:'{}',
  })).json();
  assert.equal(rewound.text, 'Original question');
  await turnIn('Replacement question', historySession);
  const historyView = await (await fetch(origin + '/sessions/' + historySession, {headers})).json();
  assert.deepEqual(historyView.messages.slice(-2).map(message => message.content),
    ['Replacement question', 'Recorded response']);

  const timedTurn = await turn('Time two fixture calls');
  const ends = new Map([...timedTurn.matchAll(/event: tool_end\ndata: ([^\n]+)/g)].map(match => {
    const info = JSON.parse(match[1]);
    return [info.id, info];
  }));
  assert.equal(ends.size, 2, timedTurn);
  assert.ok(ends.get('timed-0').durationMs >= 200);
  assert.ok(Number.isFinite(ends.get('timed-1').durationMs));
  assert.equal(ends.get('timed-0').error, null);
  assert.equal(ends.get('timed-0').status, 'ok');
  assert.equal(typeof ends.get('timed-0').result, 'string');

  // The Pi session file is the only transcript: no second trace copy.
  assert.ok(!(await readdir(labOs)).includes('traces'), 'no traces/ folder is written');

  await stop();
  await start();
  const restored = await (await fetch(origin + '/sessions/' + session, {headers})).json();
  const restoredTools = restored.messages.flatMap(m => m.tools || []);
  for (const [index, name] of ['tool_list_thermal_profiles', 'tool_get_temperature_history'].entries()) {
    const info = ends.get('timed-' + index);
    assert.equal(restoredTools.find(tool => tool.name === name)?.durationMs, info.durationMs);
  }

  const previous = process.env.PI_CODING_AGENT_DIR;
  process.env.PI_CODING_AGENT_DIR = agentDir;
  try {
    const cli = SessionManager.create(labOs);
    cli.appendMessage({role:'user', content:'CLI experiment', timestamp:Date.now()});
    cli.appendMessage({role:'assistant', content:[{type:'text', text:'Terminal response'}], timestamp:Date.now()});
    cli.appendModelChange('test-provider', 'first-model');
    cli.appendMessage({role:'assistant', content:[{type:'toolCall', id:'c1', name:'read', arguments:{path:'notes.md'}}], timestamp:Date.now()});
    cli.appendMessage({role:'assistant', model:'second-model', content:[
      {type:'text', text:'Before'},
      {type:'toolCall', id:'c2', name:'bash', arguments:{command:'pwd'}},
      {type:'text', text:'After'},
    ], timestamp:Date.now()});
    cli.appendMessage({role:'assistant', model:'second-model', content:[
      {type:'toolCall', id:'c3', name:'tool_propose_plan', arguments:{goal:'Review'}},
    ], timestamp:Date.now()});
    cli.appendMessage({role:'toolResult', toolCallId:'c3', toolName:'tool_propose_plan',
      details:{approved:false}, isError:false, content:[{type:'text', text:'Plan returned'}], timestamp:Date.now()});
    const id = cli.getSessionId();
    const view = await (await fetch(origin + '/sessions/' + id, {headers})).json();
    assert.equal(view.source, 'terminal');
    assert.equal((await remove(id)).status, 403);
    await access(cli.getSessionFile());
    assert.equal(view.messages[1].content, 'Terminal response');
    assert.equal(view.messages[2].modelLabel, 'first-model');
    assert.equal(view.messages[2].content, '');
    assert.equal(view.messages[2].tools[0].name, 'read');
    assert.equal(view.messages[2].tools[0].command, 'notes.md');
    assert.equal(view.messages[2].tools[0].durationMs, undefined);
    assert.equal(view.messages[3].modelLabel, 'second-model');
    assert.equal(view.messages[3].tools[0].name, 'bash');
    assert.equal(view.messages[3].tools[0].command, 'pwd');
    assert.equal(view.messages[3].tools[0].contentOffset, 'Before'.length);
    assert.equal(view.messages[3].content, 'Before\nAfter');
    assert.equal(view.messages[4].tools[0].status, 'cancelled');
    assert.match(await (await post('/chat', {sessionId:id, prompt:'Do not overwrite'})).text(), /read-only/);

    const imageSession = SessionManager.create(labOs);
    const imageBytes = Buffer.from('fake-jpeg-bytes');
    imageSession.appendMessage({
      role: 'user', timestamp: Date.now(),
      content: [
        { type: 'text', text: 'Inspect this frame' },
        { type: 'image', mimeType: 'image/jpeg', data: imageBytes.toString('base64') },
      ],
    });
    imageSession.appendMessage({
      role: 'assistant', timestamp: Date.now(),
      content: [{ type: 'text', text: 'Seen' }],
    });
    const imageId = imageSession.getSessionId();
    const imageView = await (await fetch(origin + '/sessions/' + imageId, {headers})).json();
    assert.equal(imageView.messages[0].images.length, 1);
    assert.equal(imageView.messages[0].images[0].dataUrl, undefined);
    assert.equal(imageView.messages[0].images[0].messageIndex, 0);
    assert.equal(imageView.messages[0].images[0].imageIndex, 0);
    const imageReply = await fetch(origin + '/sessions/' + imageId + '/images/0/0', {headers});
    assert.equal(imageReply.status, 200);
    assert.equal(imageReply.headers.get('content-type'), 'image/jpeg');
    assert.deepEqual(Buffer.from(await imageReply.arrayBuffer()), imageBytes);
  } finally {
    if (previous === undefined) delete process.env.PI_CODING_AGENT_DIR;
    else process.env.PI_CODING_AGENT_DIR = previous;
  }

  const oldUrl = process.env.LAB_BACKEND_URL;
  const oldCwd = process.cwd();
  try {
    process.env.LAB_BACKEND_URL = env.LAB_BACKEND_URL;
    process.chdir(project);
    const loader = new DefaultResourceLoader({cwd:project, agentDir});
    await loader.reload();
    const registered = loader.getExtensions().extensions.find(ext => ext.tools.has('tool_run'));
    const spec = {name:'Check 35 °C heat loss', cam_id:'cam2', max_attempts:1, max_total_sec:600,
      sample_sec:4, criterion:'steady_holds', plan_id:'plan_1',
      steps:[{type:'hold_temp', title:'Hold', target_c:35, until:{max_sec:300}}],
      safety:{max_voltage_v:8,max_current_a:0.3,max_power_w:6,max_temp_c:60}, auto_approve:false};
    const tool = registered.tools.get('tool_run').definition;
    const web = await tool.execute('web-call', spec, undefined, undefined, {mode:'rpc', model:{id:'mock', provider:'mock'}});
    assert.equal(web.details.status, 'awaiting_approval');
    assert.ok(!hardwarePaths.some(p => p.endsWith('/approve')));
    const cli = await tool.execute('cli-call', spec, undefined, undefined,
      {mode:'tui', ui:{select: async title => { assert.match(title, /35 °C/); return 'Approve and run'; }},
        model:{id:'mock', provider:'mock'}});
    assert.equal(cli.details.status, 'awaiting_approval');
    assert.equal(hardwarePaths.filter(p => p === '/api/protocols/run').length, 2);
    assert.ok(!hardwarePaths.some(p => p.endsWith('/approve') || p.endsWith('/spec')));
  } finally {
    process.chdir(oldCwd);
    if (oldUrl === undefined) delete process.env.LAB_BACKEND_URL;
    else process.env.LAB_BACKEND_URL = oldUrl;
  }

  // The attempt review arrives as a backend agent event and is answered through
  // the queue; the agent service exposes no review endpoint.
  assert.equal((await post('/review-attempt', {})).status, 404);
  assert.ok(agentEvents.heartbeats.length > 0, fixtureLog);
  agentEvents.release = true;
  let reviewTimer;
  const reviewAnswer = await Promise.race([agentEvents.respond.promise,
    new Promise((_, reject) => { reviewTimer = setTimeout(() => reject(Error('no review response: ' + fixtureLog)), 20000); })])
    .finally(() => clearTimeout(reviewTimer));
  assert.deepEqual(reviewAnswer, {reason:'Allow more settling time', extend_hold_sec:60});
  const reviewCall = calls.findLast(call => JSON.stringify(call.messages).includes('extend_hold_sec'));
  assert.equal(reviewCall.tools?.length || 0, 0);

  const pendingTurn = turn('Hold for deletion test');
  try {
    await busy.promise;
    assert.equal((await remove(session)).status, 409);
    const list = await (await fetch(origin + '/sessions', {headers})).json();
    assert.equal(list.find(s => s.id === session).busy, true);
  } finally {
    release.resolve();
    await pendingTurn;
  }
  const files = await readdir(path.join(agentDir, 'lab-os-web'), {recursive:true});
  const file = files.find(f => f.endsWith('.jsonl') && f.includes(session));
  assert.ok(file);
  assert.equal((await remove(session)).status, 204);
  await assert.rejects(access(path.join(agentDir, 'lab-os-web', file)), {code:'ENOENT'});
  assert.equal((await remove(session)).status, 404);
  assert.match(await (await post('/chat', {sessionId:session, prompt:'Stale tab', resume:true})).text(), /no longer exists/);
  await stop();
  await start();
  const remaining = await (await fetch(origin + '/sessions', {headers})).json();
  assert.equal(remaining.some(s => s.id === session), false);
  assert.ok(remaining.some(s => s.source === 'terminal'));
  assert.equal((await fetch(origin + '/sessions/' + session, {headers})).status, 404);
});
