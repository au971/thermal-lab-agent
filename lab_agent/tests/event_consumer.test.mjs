import { test } from 'node:test';
import assert from 'node:assert/strict';

import { createEventConsumer } from '../agent_runtime/event_consumer.js';

const json = (body, status = 200) => ({ ok: status < 400, status, json: async () => body });

function fakeBackend(batches) {
  const calls = [];
  const queue = [...batches];
  const fetchImpl = async (url, init = {}) => {
    const path = url.replace('http://backend/api/agent-events', '');
    const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ method: init.method || 'GET', path, body, headers: init.headers });
    if (path === '/heartbeat') return json({ ok: true });
    if (path.endsWith('/ack') || path.endsWith('/respond')) return json({ status: 'ok' });
    const next = queue.shift();
    if (next instanceof Error) throw next;
    return json({ events: next || [], cursor: 0 });
  };
  return { calls, fetchImpl };
}

const quiet = { warn() {} };

test('ordinary events go to onEvent and are acked; the cursor advances', async () => {
  const backend = fakeBackend([[
    { id: 3, kind: 'run_event', session_id: 'web-1', payload: { run_id: 'a' } },
    { id: 4, kind: 'run_event', session_id: 'web-2', payload: { run_id: 'b' } },
  ]]);
  const seen = [];
  const consumer = createEventConsumer({
    backendUrl: 'http://backend/', authToken: 'tok', fetchImpl: backend.fetchImpl, logger: quiet,
    minPollMs: 0,
    onEvent: async (event) => {
      seen.push(event.payload.run_id);
      return event.session_id === 'web-1' ? 'acked' : { status: 'dropped', note: 'no session' };
    },
  });
  assert.equal(await consumer.pollOnce(), 2);
  assert.deepEqual(seen, ['a', 'b']);
  const acks = backend.calls.filter(c => c.path.endsWith('/ack'));
  assert.deepEqual(acks.map(c => [c.path, c.body.status]), [['/3/ack', 'acked'], ['/4/ack', 'dropped']]);
  assert.equal(acks[1].body.note, 'no session');
  assert.equal(consumer.state().cursor, 4);
  await consumer.pollOnce();
  const polls = backend.calls.filter(c => c.method === 'GET');
  assert.match(polls[0].path, /after=0&wait=25&status=pending/);
  assert.match(polls[1].path, /after=4&/);
  assert.equal(polls[0].headers['X-Auth-Token'], 'tok');
});

test('requests are answered through respond, including handler failures', async () => {
  const backend = fakeBackend([[
    { id: 7, kind: 'attempt_review', expects_response: true, payload: { plan: {} } },
    { id: 8, kind: 'attempt_review', expects_response: true, payload: { boom: true } },
  ]]);
  const consumer = createEventConsumer({
    backendUrl: 'http://backend', fetchImpl: backend.fetchImpl, logger: quiet, minPollMs: 0,
    onRequest: async (event) => {
      if (event.payload.boom) throw new Error('model unavailable');
      return { extend_hold_sec: 60, reason: 'settle' };
    },
  });
  await consumer.pollOnce();
  await consumer.stop();
  const responds = backend.calls.filter(c => c.path.endsWith('/respond'));
  assert.deepEqual(responds.map(c => [c.path, c.body.response]), [
    ['/7/respond', { extend_hold_sec: 60, reason: 'settle' }],
    ['/8/respond', { error: 'model unavailable' }],
  ]);
  assert.equal(backend.calls.filter(c => c.path.endsWith('/ack')).length, 0);
});

test('a slow request does not block later events', async () => {
  const gate = Promise.withResolvers();
  const backend = fakeBackend([[
    { id: 1, kind: 'attempt_review', expects_response: true, payload: {} },
    { id: 2, kind: 'run_event', session_id: 's', payload: {} },
  ]]);
  const order = [];
  const consumer = createEventConsumer({
    backendUrl: 'http://backend', fetchImpl: backend.fetchImpl, logger: quiet, minPollMs: 0,
    onRequest: async () => { await gate.promise; order.push('review'); return { extend_hold_sec: 0, reason: 'stop' }; },
    onEvent: async () => { order.push('event'); return 'acked'; },
  });
  await consumer.pollOnce();
  assert.deepEqual(order, ['event']);
  gate.resolve();
  await consumer.stop();
  assert.deepEqual(order, ['event', 'review']);
});

test('heartbeats report the live sessions; poll errors back off and recover', async () => {
  const backend = fakeBackend([new Error('ECONNREFUSED'), [{ id: 5, kind: 'run_event', payload: {} }]]);
  const delivered = Promise.withResolvers();
  const consumer = createEventConsumer({
    backendUrl: 'http://backend', fetchImpl: backend.fetchImpl, logger: quiet,
    liveSessions: () => ['web-1', 'web-2'], backoffMs: [10], minPollMs: 5, heartbeatMs: 60000,
    onEvent: async () => { delivered.resolve(); return 'acked'; },
  });
  consumer.start();
  await delivered.promise;
  await consumer.stop();
  const heartbeat = backend.calls.find(c => c.path === '/heartbeat');
  assert.deepEqual(heartbeat.body.sessions, ['web-1', 'web-2']);
  assert.match(heartbeat.body.consumer, /^agent-/);
  assert.ok(consumer.state().errors >= 1);
  assert.equal(consumer.state().failures, 0);
  assert.equal(consumer.state().running, false);
});

test('replyNote keeps the start of the agent reply for the Activity timeline', async () => {
  const { replyNote } = await import('../agent_runtime/event_consumer.js');
  assert.equal(replyNote('  Reached 50 °C\n after 3m.  '), 'Replied: Reached 50 °C after 3m.');
  assert.equal(replyNote(''), 'Turn ran.');
  assert.equal(replyNote('', 'Already reported.'), 'Already reported.');
  const long = replyNote('x'.repeat(900));
  assert.equal(long.length, 500); // routes_agent_events caps notes at 500
  assert.ok(long.startsWith('Replied: ') && long.endsWith('…'));
});

test('a turn that followed a run counts as its report; one that only started it does not', async () => {
  const { reportedByLastTurn } = await import('../agent_runtime/event_consumer.js');
  const id = 'protocol_20261210_101758_334';
  const start = { role: 'ai', content: 'Started.', tools: [{ name: 'tool_run', command: '{"preset":"target"}', result: `{"run_id":"${id}"}` }] };
  const watch = { role: 'ai', content: '', tools: [{ name: 'tool_runs', command: `{"action":"get","run_id":"${id}"}` }] };
  const report = { role: 'ai', content: '## Report: 45 °C reached at 62 s, peak 47.8 °C.' };
  const user = { role: 'user', content: 'Heat the plate to 45 °C' };
  // The report never quoted the run id, but the turn polled it.
  assert.equal(reportedByLastTurn([user, start, watch, report], id), report.content);
  assert.equal(reportedByLastTurn([user, start, { role: 'ai', content: 'I will report when it ends.' }], id), '');
  // Only the last turn counts.
  assert.equal(reportedByLastTurn([user, start, watch, report, { role: 'user', content: 'next' }, { role: 'ai', content: 'ok' }], id), '');
  assert.equal(reportedByLastTurn([user, { role: 'ai', content: `Run ${id} finished.` }], id), `Run ${id} finished.`);
  assert.equal(reportedByLastTurn([user, report], ''), '');
});

test('an internal event prompt becomes a one-line chat marker', async () => {
  const { eventMarkerText, INTERNAL_EVENT_PROMPT } = await import('../agent_runtime/event_consumer.js');
  const finished = '[Lab run event] Run protocol_20261210_122703_294 finished with status succeeded: Protocol completed.. Read it with tool_runs';
  assert.equal(eventMarkerText(finished), 'Run protocol_20261210_122703_294 finished (succeeded)');
  assert.equal(eventMarkerText('[Lab run event] Run r1 is awaiting a decision: drift'), 'Run r1 needs a decision');
  assert.equal(eventMarkerText('[Lab campaign] Run r2 finished with status succeeded. Campaign campaign_9 "Hold" needs your decision.'),
    'Campaign campaign_9 needs a decision');
  assert.equal(eventMarkerText('[Lab event] safety_trip: {"cam_id":"cam2"}'), 'Hardware event: safety trip');
  for (const prompt of [finished, '[Lab campaign] x', '[Lab event] lease_expired: {}']) assert.ok(INTERNAL_EVENT_PROMPT.test(prompt));
  assert.ok(!INTERNAL_EVENT_PROMPT.test('Heat to 45 °C'));
});
