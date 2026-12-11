import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  createApprovalGateway, normalizeApprovalMode, policyAnswer,
} from '../agent_runtime/approval.js';

function fixture() {
  const events = [];
  const audit = (sessionId, payload) => events.push({ sessionId, ...payload });
  const pendingUi = new Map();
  const writes = [];
  const stream = {
    pendingIds: new Set(),
    response: { write: (chunk) => writes.push(chunk) },
  };
  return {
    events, pendingUi, writes, stream,
    gateway: createApprovalGateway({ audit }),
  };
}

test('approval modes normalize and policy answers are deterministic', () => {
  assert.equal(normalizeApprovalMode('AUTO'), 'auto');
  assert.equal(normalizeApprovalMode('nonsense'), 'ask');
  assert.equal(policyAnswer('confirm', {}), true);
  assert.equal(policyAnswer('select', {
    options: ['Cancel', 'Approve and run'],
    choices: [{ label: 'Cancel', value: 'cancel' }, { label: 'Approve and run', value: 'approve' }],
  }), 'Approve and run');
  assert.equal(policyAnswer('input', {}), '');
});

test('auto policy never reads option wording: no approve choice means cancel', () => {
  // The old regex treated "Don't start" as consent and fell back to options[0].
  assert.equal(policyAnswer('select', { options: ["Don't start", 'Start later'] }), undefined);
  assert.equal(policyAnswer('select', { options: ['First', 'Second'] }), undefined);
  assert.equal(policyAnswer('select', {
    options: ["Don't start", 'Cancel'],
    choices: [{ label: "Don't start", value: 'cancel' }, { label: 'Cancel', value: 'cancel' }],
  }), undefined);
  // An approve choice whose label is not among the offered options is ignored.
  assert.equal(policyAnswer('select', {
    options: ['Cancel'], choices: [{ label: 'Start', value: 'approve' }],
  }), undefined);
  // Modify is never auto-selected.
  assert.equal(policyAnswer('select', {
    options: ['Modify', 'Cancel'],
    choices: [{ label: 'Modify', value: 'modify' }, { label: 'Cancel', value: 'cancel' }],
  }), undefined);
});

test('auto mode approves the structured approve choice of a start card', async () => {
  const f = fixture();
  const answer = await f.gateway.request({
    requestId: 'r-auto-select', sessionId: 's1', method: 'select',
    fields: {
      title: 'Start run',
      options: ['Start', 'Modify', 'Cancel'],
      choices: [
        { label: 'Start', value: 'approve' },
        { label: 'Modify', value: 'modify' },
        { label: 'Cancel', value: 'cancel' },
      ],
    },
    mode: 'auto', stream: f.stream, pendingUi: f.pendingUi,
  });
  assert.equal(answer, 'Start');
  assert.equal(f.pendingUi.size, 0);
  assert.equal(f.events.at(-1).channel, 'policy');
  assert.deepEqual(f.events[0].choices.map(choice => choice.value), ['approve', 'modify', 'cancel']);
});

test('auto mode cancels an unstructured select instead of guessing', async () => {
  const f = fixture();
  const answer = await f.gateway.request({
    requestId: 'r-auto-plain', sessionId: 's1', method: 'select',
    fields: { title: 'Proceed?', options: ["Don't start", 'Start anyway'] },
    mode: 'auto', stream: f.stream, pendingUi: f.pendingUi,
  });
  assert.equal(answer, undefined);
  assert.equal(f.pendingUi.size, 0);
  assert.equal(f.writes.length, 0);
});

test('auto mode still asks the user experiment questions', async () => {
  const f = fixture();
  const promise = f.gateway.request({
    requestId: 'r-question', sessionId: 's1', method: 'select',
    fields: { title: 'Which camera?', options: ['cam1', 'cam2', 'Other'], kind: 'question' },
    mode: 'auto', stream: f.stream, pendingUi: f.pendingUi, timeout: 1000,
  });
  assert.equal(f.pendingUi.size, 1);
  assert.match(f.writes[0], /event: ui_request/);
  f.pendingUi.get('r-question').finish('cam2');
  assert.equal(await promise, 'cam2');
  assert.equal(f.events.at(-1).channel, 'web');

  const other = f.gateway.request({
    requestId: 'r-question-other', sessionId: 's1', method: 'input',
    fields: { title: 'Other', kind: 'question' },
    mode: 'auto', stream: f.stream, pendingUi: f.pendingUi, timeout: 1000,
  });
  assert.equal(f.pendingUi.size, 1);
  f.pendingUi.get('r-question-other').finish('cam3');
  assert.equal(await other, 'cam3');
});

test('plan is no longer an approval mode', () => {
  assert.equal(normalizeApprovalMode('plan'), 'ask');
});

test('auto mode answers without a web stream and records channel policy', async () => {
  const f = fixture();
  const answer = await f.gateway.request({
    requestId: 'r-auto', sessionId: 's1', method: 'confirm',
    fields: { title: 'Start?', message: '60 °C' }, mode: 'auto',
    stream: null, pendingUi: f.pendingUi,
  });
  assert.equal(answer, true);
  assert.equal(f.events[0].event, 'approval_request');
  assert.equal(f.events[0].mode, 'auto');
  assert.equal(f.events[1].event, 'approval_response');
  assert.equal(f.events[1].channel, 'policy');
  assert.equal(f.events[1].value, true);
  assert.equal(f.writes.length, 0);
});

test('ask mode keeps a pending approval without a stream, then times out to cancel', async () => {
  const f = fixture();
  const promise = f.gateway.request({
    requestId: 'r-none', sessionId: 's1', method: 'confirm',
    fields: { title: 'Start?' }, mode: 'ask',
    stream: null, pendingUi: f.pendingUi, timeout: 20,
  });
  assert.equal(f.pendingUi.size, 1);
  assert.equal(f.writes.length, 0);
  assert.equal(await promise, false);
  assert.equal(f.pendingUi.size, 0);
  assert.equal(f.events.at(-1).channel, 'timeout');
  assert.equal(f.events.at(-1).value, false);
});

test('a CLI/headless approver can answer a pending request without a web stream', async () => {
  const f = fixture();
  const promise = f.gateway.request({
    requestId: 'r-cli', sessionId: 's1', method: 'confirm',
    fields: { title: 'Start?' }, mode: 'ask',
    stream: null, pendingUi: f.pendingUi, timeout: 1000,
  });
  const pending = f.pendingUi.get('r-cli');
  assert.ok(pending);
  assert.ok(pending.createdAt);
  pending.finish(true, 'cli');
  assert.equal(await promise, true);
  assert.equal(f.events.at(-1).channel, 'cli');
  assert.equal(f.events.at(-1).value, true);
});

test('web channel emits ui_request and resolves with the human answer', async () => {
  const f = fixture();
  const promise = f.gateway.request({
    requestId: 'r-web', sessionId: 's1', method: 'confirm',
    fields: { title: 'Start?', message: '60 °C' }, mode: 'ask',
    stream: f.stream, pendingUi: f.pendingUi,
  });
  assert.equal(f.pendingUi.size, 1);
  assert.match(f.writes[0], /event: ui_request/);
  assert.match(f.writes[0], /"id":"r-web"/);
  f.pendingUi.get('r-web').finish(true);
  assert.equal(await promise, true);
  assert.equal(f.pendingUi.size, 0);
  assert.equal(f.events.at(-1).channel, 'web');
  assert.equal(f.events.at(-1).value, true);
  assert.match(f.writes.at(-1), /event: ui_resolved/);
});

test('aborting a request cancels the web pending entry', async () => {
  const f = fixture();
  const controller = new AbortController();
  const promise = f.gateway.request({
    requestId: 'r-abort', sessionId: 's1', method: 'select',
    fields: { title: 'Choose', options: ['A', 'B'] }, mode: 'ask',
    stream: f.stream, pendingUi: f.pendingUi, signal: controller.signal,
  });
  controller.abort();
  assert.equal(await promise, undefined);
  assert.equal(f.pendingUi.size, 0);
  assert.equal(f.events.at(-1).channel, 'aborted');
});
