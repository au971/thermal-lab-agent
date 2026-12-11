import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createTurnManager } from '../agent_runtime/turn_manager.js';

function response() {
  return {
    chunks: [],
    ended: false,
    closed: false,
    write(chunk) { this.chunks.push(chunk); },
    end() { this.ended = true; },
    once(_event, handler) { this.onClose = handler; },
  };
}

test('a turn survives client detach and replays its event log on attach', () => {
  const manager = createTurnManager();
  const turn = manager.create('session-a', { model: 'mock' });
  manager.emit(turn, 'text_delta', { delta: 'hello ' });
  manager.emit(turn, 'text_delta', { delta: 'world' });

  const first = response();
  manager.subscribe(turn, first);
  assert.equal(first.chunks.join(''), 'event: text_delta\ndata: {"delta":"hello "}\n\nevent: text_delta\ndata: {"delta":"world"}\n\n');
  first.onClose();
  assert.equal(turn.subscribers.size, 0);

  manager.emit(turn, 'text_delta', { delta: ' after detach' });
  assert.equal(turn.events.length, 3);

  const resumed = response();
  manager.subscribe(turn, resumed, { fromSeq: 2 });
  assert.match(resumed.chunks.join(''), /after detach/);
  assert.doesNotMatch(resumed.chunks.join(''), /hello/);
});

test('finish closes subscribers and marks the turn final', () => {
  const manager = createTurnManager();
  const turn = manager.create('session-b');
  const responseA = response();
  const responseB = response();
  manager.subscribe(turn, responseA);
  manager.subscribe(turn, responseB);
  manager.emit(turn, 'done', {});
  manager.finish(turn, 'completed');
  assert.equal(turn.status, 'completed');
  assert.equal(responseA.ended, true);
  assert.equal(responseB.ended, true);
  assert.equal(turn.subscribers.size, 0);
  assert.equal(manager.activeForSession('session-b'), null);
});

test('active turn lookup and abort are explicit', () => {
  const manager = createTurnManager();
  const turn = manager.create('session-c');
  assert.equal(manager.activeForSession('session-c'), turn);
  manager.abort(turn, 'operator');
  assert.equal(turn.status, 'aborted');
  assert.equal(turn.error, 'operator');
  assert.equal(manager.activeForSession('session-c'), null);
});

test('raw events are replayed verbatim for approval prompts', () => {
  const manager = createTurnManager();
  const turn = manager.create('session-d');
  manager.emitRaw(turn, 'event: ui_request\ndata: {"id":"r1","method":"confirm"}\n\n');
  const responseA = response();
  manager.subscribe(turn, responseA);
  assert.match(responseA.chunks[0], /ui_request/);
});

test('snapshot carries tool calls and results for late attach', () => {
  const manager = createTurnManager();
  const turn = manager.create('session-e');
  manager.emit(turn, 'tool_start', { id: 't1', toolName: 'tool_read_temperature', command: 'cam2' });
  manager.emit(turn, 'tool_end', { id: 't1', durationMs: 12, result: '{"temp_c": 42}', error: null });
  manager.emit(turn, 'text_delta', { delta: 'Done' });
  const snapshot = manager.snapshot(turn);
  assert.equal(snapshot.tools.length, 1);
  assert.deepEqual(snapshot.tools[0], {
    id: 't1', name: 'tool_read_temperature', command: 'cam2',
    status: 'ok', contentOffset: 0, durationMs: 12, result: '{"temp_c": 42}',
  });
});
