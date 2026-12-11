/**
 * Agent-event consumer: the agent service's side of the backend event queue.
 *
 * The backend never calls the agent service. It appends events to its durable
 * queue (see services/agent_events.py); this consumer long-polls
 *   GET  /api/agent-events?after=<cursor>&wait=<sec>&status=pending
 * reports a heartbeat with the live chat sessions
 *   POST /api/agent-events/heartbeat {consumer, sessions}
 * and settles each event:
 *   - ordinary events go to onEvent(event) and are acked with its result
 *     (POST /{id}/ack {status: 'acked'|'dropped', note}). onEvent may take as
 *     long as the agent turn it starts; the poll loop does not wait for it, and
 *     the event stays pending until it settles;
 *   - events with expects_response go to onRequest(event) and the answer is
 *     posted to POST /{id}/respond {response}. A thrown handler answers
 *     {error}, which the backend treats as "stop".
 *
 * Delivery is at-least-once: the cursor starts at 0 on every process start, so
 * events that were never acked are seen again after a restart.
 */

const DEFAULT_BACKOFF_MS = [1000, 2000, 5000, 10000, 30000];

// The ack note keeps the start of the agent's reply for the raw event record
// (routes_agent_events caps notes at 500 characters). The Activity panel does
// not show it: the reply is in the chat.
const REPLY_PREFIX = 'Replied: ';
export function replyNote(text, fallback = 'Turn ran.') {
  const reply = String(text || '').replace(/\s+/g, ' ').trim();
  if (!reply) return fallback;
  const room = 500 - REPLY_PREFIX.length;
  return REPLY_PREFIX + (reply.length > room ? reply.slice(0, room - 1) + '…' : reply);
}

// The report a turn already gave on a run that finished while it ran. The turn
// counts as having followed the run when it read it (a tool call or result
// names the id) and not merely started it: it must have checked the run with
// tool_runs / tool_campaign or quoted its id in a reply. Returns that turn's last reply, or ''.
// `messages` is the web transcript (role 'user' | 'ai', content, tools).
export function reportedByLastTurn(messages, runId) {
  const id = String(runId || '');
  if (!id || !Array.isArray(messages)) return '';
  let reply = '';
  let followed = false;
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message?.role === 'user') break;
    const text = String(message?.content || '');
    if (!reply && text.trim()) reply = text;
    if (text.includes(id)) followed = true;
    for (const tool of message?.tools || []) {
      if (['tool_runs', 'tool_campaign'].includes(tool?.name) && String(tool.command || '').includes(id)) followed = true;
    }
  }
  return followed ? reply : '';
}

// Why the platform prompted the agent, in one line. The chat shows an
// "Automatic follow-up" marker in place of the internal prompt (this text is
// its tooltip), so a reply the platform triggered is not read as part of the
// previous answer. `prompt` is the text server.js internalRunPrompt() built.
export const INTERNAL_EVENT_PROMPT = /^\[Lab (?:run event|campaign|event)\]/;
export function eventMarkerText(prompt) {
  const text = String(prompt || '').trim();
  let match = /^\[Lab run event\] Run (\S+) finished with status ([^:\s]+)/.exec(text);
  if (match) return `Run ${match[1]} finished (${match[2]})`;
  match = /^\[Lab run event\] Run (\S+) is awaiting a decision/.exec(text);
  if (match) return `Run ${match[1]} needs a decision`;
  match = /^\[Lab campaign\].*?Campaign (\S+)/.exec(text);
  if (match) return `Campaign ${match[1]} needs a decision`;
  match = /^\[Lab event\] ([\w-]+)/.exec(text);
  if (match) return `Hardware event: ${match[1].replace(/_/g, ' ')}`;
  return 'Lab event';
}

export function createEventConsumer({
  backendUrl,
  authToken = '',
  consumerName = `agent-${process.pid}`,
  liveSessions = () => [],
  onEvent = async () => 'acked',
  onRequest = async () => ({ error: 'No handler for this request.' }),
  fetchImpl = globalThis.fetch,
  heartbeatMs = 5000,
  waitSec = 25,
  minPollMs = 500,
  backoffMs = DEFAULT_BACKOFF_MS,
  logger = console,
} = {}) {
  if (!backendUrl) throw new Error('backendUrl is required');
  const base = String(backendUrl).replace(/\/+$/, '') + '/api/agent-events';
  const headers = { 'Content-Type': 'application/json', 'X-Auth-Token': authToken };

  let running = false;
  let cursor = 0;
  let failures = 0;
  let heartbeatTimer = null;
  let pollController = null;
  let loopPromise = null;
  const inFlight = new Set();
  const background = new Set();
  const stats = { polls: 0, delivered: 0, acked: 0, dropped: 0, responded: 0, errors: 0 };

  const sleep = ms => new Promise(resolve => {
    const timer = setTimeout(resolve, ms);
    timer.unref?.();
  });

  async function call(pathname, { method = 'GET', body, signal } = {}) {
    const response = await fetchImpl(base + pathname, {
      method, headers, signal,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!response.ok) {
      const error = new Error(`${method} ${pathname} -> HTTP ${response.status}`);
      error.status = response.status;
      throw error;
    }
    return response.json();
  }

  async function sendHeartbeat() {
    try {
      await call('/heartbeat', {
        method: 'POST',
        body: { consumer: consumerName, sessions: [...(liveSessions() || [])] },
      });
    } catch (error) {
      if (failures === 0) logger.warn?.('[Agent events] heartbeat failed:', error.message);
    }
  }

  function normalizeAck(result) {
    if (result === 'dropped') return { status: 'dropped' };
    if (result && typeof result === 'object' && result.status === 'dropped') {
      return { status: 'dropped', note: result.note };
    }
    return { status: 'acked', note: result && typeof result === 'object' ? result.note : undefined };
  }

  async function settle(event) {
    stats.delivered += 1;
    if (event.expects_response) {
      let response;
      try {
        response = await onRequest(event);
        if (!response || typeof response !== 'object') {
          response = { error: 'The request handler returned no answer.' };
        }
      } catch (error) {
        response = { error: String(error?.message || error) };
      }
      try {
        await call(`/${event.id}/respond`, { method: 'POST', body: { response } });
        stats.responded += 1;
      } catch (error) {
        // 409: the backend stopped waiting (timeout/restart); nothing to do.
        if (error.status !== 409) logger.warn?.('[Agent events] respond failed:', error.message);
      }
      return;
    }
    let ack;
    try {
      ack = normalizeAck(await onEvent(event));
    } catch (error) {
      ack = { status: 'dropped', note: String(error?.message || error) };
    }
    try {
      await call(`/${event.id}/ack`, { method: 'POST', body: ack });
      stats[ack.status === 'dropped' ? 'dropped' : 'acked'] += 1;
    } catch (error) {
      if (error.status !== 409) logger.warn?.('[Agent events] ack failed:', error.message);
    }
  }

  function track(promise) {
    inFlight.add(promise);
    promise.finally(() => inFlight.delete(promise));
  }

  async function pollOnce() {
    pollController = new AbortController();
    const started = Date.now();
    stats.polls += 1;
    const data = await call(
      `?after=${cursor}&wait=${waitSec}&status=pending&limit=50`,
      { signal: pollController.signal },
    );
    const events = Array.isArray(data?.events) ? data.events : [];
    for (const event of events) {
      if (!Number.isInteger(event?.id)) continue;
      cursor = Math.max(cursor, event.id);
      // Requests (reviews) can take a minute and events wait for an agent
      // turn: never block the poll loop on either.
      if (event.expects_response) track(settle(event));
      else {
        const promise = settle(event);
        background.add(promise);
        promise.finally(() => background.delete(promise));
      }
    }
    if (!events.length && Date.now() - started < minPollMs) await sleep(minPollMs);
    return events.length;
  }

  async function loop() {
    while (running) {
      try {
        await pollOnce();
        failures = 0;
      } catch (error) {
        if (!running) break;
        stats.errors += 1;
        const delay = backoffMs[Math.min(failures, backoffMs.length - 1)];
        if (failures === 0) logger.warn?.('[Agent events] poll failed, backing off:', error.message);
        failures += 1;
        await sleep(delay);
      }
    }
  }

  function start() {
    if (running) return loopPromise;
    running = true;
    void sendHeartbeat();
    heartbeatTimer = setInterval(() => { void sendHeartbeat(); }, heartbeatMs);
    heartbeatTimer.unref?.();
    loopPromise = loop();
    return loopPromise;
  }

  async function stop() {
    running = false;
    if (heartbeatTimer) clearInterval(heartbeatTimer);
    heartbeatTimer = null;
    pollController?.abort();
    await loopPromise?.catch(() => {});
    await Promise.allSettled([...inFlight]);
  }

  return {
    start,
    stop,
    pollOnce,
    sendHeartbeat,
    state: () => ({ running, cursor, failures, consumer: consumerName, settling: background.size, ...stats }),
    // Tests: wait until every delivered event has been acked or dropped.
    idle: () => Promise.allSettled([...background, ...inFlight]),
  };
}
