/**
 * Durable agent turn manager.
 *
 * A turn is the unit of one user prompt + the agent's reply. It is not tied to
 * a single HTTP response: clients attach to its event log, detach when they
 * close, and can reattach later. The agent turn keeps running while no client
 * is attached; only an explicit abort or a hard failure ends it.
 *
 * This is intentionally runtime-independent: the server feeds normalized
 * events from the AgentRuntime, and the manager fans them out to any client.
 */

const ACTIVE = new Set(['queued', 'running', 'waiting_approval', 'stopping']);
const FINAL = new Set(['completed', 'failed', 'aborted']);

function sse(event, data) {
  return `event: ${event}\ndata: ${JSON.stringify(data ?? {})}\n\n`;
}

export function createTurnManager({ maxEvents = 5000 } = {}) {
  const turns = new Map();
  let counter = 0;

  function create(sessionId, meta = {}) {
    const id = `turn_${Date.now().toString(36)}_${++counter}`;
    const turn = {
      id,
      sessionId,
      status: 'running',
      meta,
      events: [],
      seq: 0,
      subscribers: new Set(),
      createdAt: new Date().toISOString(),
      endedAt: null,
      error: null,
    };
    turns.set(id, turn);
    return turn;
  }

  function get(turnId) {
    return turns.get(turnId) || null;
  }

  function activeForSession(sessionId) {
    for (const turn of turns.values()) {
      if (turn.sessionId === sessionId && ACTIVE.has(turn.status)) return turn;
    }
    return null;
  }

  function broadcast(turn, chunk) {
    for (const response of [...turn.subscribers]) {
      try {
        response.write(chunk);
      } catch {
        turn.subscribers.delete(response);
      }
    }
  }

  function remember(turn, record) {
    turn.events.push(record);
    if (turn.events.length > maxEvents) turn.events.shift();
  }

  function emit(turn, event, data, { store = true } = {}) {
    const record = { seq: ++turn.seq, event, data: data ?? {} };
    if (store) remember(turn, record);
    broadcast(turn, sse(event, record.data));
    return record;
  }

  function emitRaw(turn, chunk, { store = true } = {}) {
    const text = String(chunk || '');
    const record = { seq: ++turn.seq, raw: text };
    if (store) remember(turn, record);
    broadcast(turn, text);
    return record;
  }

  function subscribe(turn, response, { fromSeq = 0 } = {}) {
    const start = Number.isFinite(Number(fromSeq)) ? Number(fromSeq) : 0;
    for (const record of turn.events) {
      if (record.seq <= start) continue;
      try {
        response.write(record.raw ?? sse(record.event, record.data));
      } catch {
        return;
      }
    }
    if (FINAL.has(turn.status)) {
      try { response.end(); } catch { /* already closed */ }
      return;
    }
    turn.subscribers.add(response);
    response.once('close', () => turn.subscribers.delete(response));
  }

  function finish(turn, status = 'completed', error = null) {
    turn.status = status;
    turn.error = error;
    turn.endedAt = new Date().toISOString();
    for (const response of [...turn.subscribers]) {
      try { response.end(); } catch { /* already closed */ }
    }
    turn.subscribers.clear();
  }

  function abort(turn, error = null) {
    if (FINAL.has(turn.status)) return turn;
    turn.status = 'aborted';
    finish(turn, 'aborted', error);
    return turn;
  }

  function snapshot(turn) {
    let text = '';
    let thinking = '';
    let model = turn.meta?.model || '';
    const tools = [];
    const toolsById = new Map();
    for (const record of turn.events) {
      if (record.raw) continue;
      if (record.event === 'text_delta' && typeof record.data?.delta === 'string') text += record.data.delta;
      else if (record.event === 'thinking_delta' && typeof record.data?.delta === 'string') thinking += record.data.delta;
      else if (record.event === 'model' && record.data?.model) model = record.data.model;
      else if (record.event === 'tool_start' && record.data?.id) {
        const tool = {
          id: record.data.id,
          name: record.data.toolName || 'tool',
          command: record.data.command || '',
          contentOffset: text.length,
          status: 'running',
        };
        tools.push(tool);
        toolsById.set(tool.id, tool);
      } else if (record.event === 'tool_end' && record.data?.id) {
        const tool = toolsById.get(record.data.id);
        if (!tool) continue;
        tool.status = record.data.error ? 'error' : (record.data.status ?? 'ok');
        if (typeof record.data.durationMs === 'number') tool.durationMs = record.data.durationMs;
        if (typeof record.data.result === 'string') tool.result = record.data.result;
        if (typeof record.data.error === 'string') tool.error = record.data.error;
        if (typeof record.data.imageUrl === 'string') tool.imageUrl = record.data.imageUrl;
      }
    }
    return {
      turn_id: turn.id, session_id: turn.sessionId, status: turn.status,
      seq: turn.seq, firstSeq: turn.events[0]?.seq, text, thinking, model, tools,
      marker: turn.meta?.marker || '',
      created_at: turn.createdAt, ended_at: turn.endedAt,
    };
  }

  function listActive() {
    return [...turns.values()].filter(turn => ACTIVE.has(turn.status));
  }

  return { create, get, activeForSession, emit, emitRaw, subscribe, finish, abort, snapshot, listActive };
}
