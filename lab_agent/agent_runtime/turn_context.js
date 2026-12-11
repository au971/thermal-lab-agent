/**
 * Per-turn Lab OS context (selected plan, approval mode), shared by the server
 * (ESM) and the extension (loaded by jiti) through a globalThis registry, like
 * approval_mode.js.
 *
 * The system prompt is static so the session and its prompt-cache prefix
 * survive plan and mode switches. The server records the frontend state before
 * each turn; the extension's before_agent_start hook turns it into one hidden
 * context message, and only when it changed since the last one this process
 * delivered for the session. The message lands after the user prompt, so the
 * cached prefix before it is untouched.
 */

export const CONTEXT_MESSAGE_TYPE = 'lab_os_context';

const REGISTRY_KEY = Symbol.for('lab_os.turn_context');

function registry() {
  if (!globalThis[REGISTRY_KEY]) globalThis[REGISTRY_KEY] = new Map();
  return globalThis[REGISTRY_KEY];
}

export function contextText({ planId = '', planName = '', approvalMode = 'ask' } = {}) {
  const plan = planName
    ? `Selected plan: "${planName}" (plan_id: ${planId}). Use it when the user does not name a plan.`
    : 'Selected plan: none. Ask which plan to use only when a task needs one and the user did not name it.';
  const mode = approvalMode === 'auto'
    ? 'Approval mode: Auto. Approval cards are answered automatically; questions (tool_ask_experiment_question) still go to the user. The hardware safety envelope applies either way.'
    : 'Approval mode: Ask. Approval cards wait for the user; treat a cancelled card as a refusal.';
  return `[Lab OS context]\n${plan}\n${mode}`;
}

function normalizeValue({ planId = '', planName = '', approvalMode = 'ask' } = {}) {
  return {
    planId: String(planId || ''),
    planName: String(planName || ''),
    approvalMode: approvalMode === 'auto' ? 'auto' : 'ask',
  };
}

/** Record the frontend state for the session's next turn. */
export function setTurnContext(sessionId, value = {}) {
  const id = String(sessionId || '');
  const state = registry().get(id) || { delivered: '' };
  state.value = normalizeValue(value);
  state.text = contextText(state.value);
  registry().set(id, state);
  return state.text;
}

/** The structured state last recorded for the session, or null. */
export function turnContextValue(sessionId) {
  const value = registry().get(String(sessionId || ''))?.value;
  return value ? { ...value } : null;
}

/**
 * Recover the last delivered context from a persisted session transcript
 * (JSONL text), so a restarted service keeps the operator's plan and approval
 * mode. Newer entries carry `details`; older ones are parsed from the text.
 * Returns null when the transcript holds no context message.
 */
export function lastTurnContext(jsonlText) {
  const lines = String(jsonlText || '').split(/\r?\n/);
  for (let index = lines.length - 1; index >= 0; index -= 1) {
    const line = lines[index];
    if (!line.includes(CONTEXT_MESSAGE_TYPE)) continue;
    let entry;
    try { entry = JSON.parse(line); } catch { continue; }
    const message = entry?.type === 'custom_message' ? entry : entry?.message;
    if (message?.customType !== CONTEXT_MESSAGE_TYPE) continue;
    if (message.details && typeof message.details === 'object') return normalizeValue(message.details);
    const text = typeof message.content === 'string' ? message.content : '';
    const plan = text.match(/Selected plan: "(.*)" \(plan_id: ([^)]*)\)/);
    return normalizeValue({
      planName: plan?.[1] || '',
      planId: plan?.[2] || '',
      approvalMode: /Approval mode: Auto\b/.test(text) ? 'auto' : 'ask',
    });
  }
  return null;
}

/**
 * Return the context text if it differs from the last delivered one, and mark
 * it delivered. Returns '' when nothing changed or nothing was recorded.
 */
export function takeTurnContext(sessionId) {
  const state = registry().get(String(sessionId || ''));
  if (!state?.text || state.text === state.delivered) return '';
  state.delivered = state.text;
  return state.text;
}

/** Forget what was delivered, e.g. when the runtime session is rebuilt. */
export function resetTurnContextDelivery(sessionId) {
  const state = registry().get(String(sessionId || ''));
  if (state) state.delivered = '';
}

export function clearTurnContext(sessionId) {
  registry().delete(String(sessionId || ''));
  requests().delete(String(sessionId || ''));
}

// The user request a session is working on, so every run it starts can be
// grouped under that request in Activity. Only operator turns set it; turns
// woken by run events keep the request they continue.
const REQUEST_KEY = Symbol.for('lab_os.turn_request');

function requests() {
  if (!globalThis[REQUEST_KEY]) globalThis[REQUEST_KEY] = new Map();
  return globalThis[REQUEST_KEY];
}

/** First line of the operator's message, whitespace-collapsed, at most 120 chars. */
export function requestTitle(prompt) {
  const line = String(prompt || '').split(/\r?\n/).map(part => part.trim()).find(Boolean) || '';
  const title = line.replace(/\s+/g, ' ');
  return title.length > 120 ? `${title.slice(0, 119)}…` : title;
}

export function setTurnRequest(sessionId, { id, prompt } = {}) {
  const sid = String(sessionId || '');
  if (!sid || !id) return null;
  const value = { id: `req-${String(id).slice(0, 100)}`, title: requestTitle(prompt) };
  requests().set(sid, value);
  return value;
}

/** { id, title } of the request the session is working on, or null. */
export function turnRequest(sessionId) {
  const value = requests().get(String(sessionId || ''));
  return value ? { ...value } : null;
}
