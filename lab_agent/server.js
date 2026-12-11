import express from 'express';
import cors from 'cors';
import JSZip from 'jszip';
import path from 'path';
import fs from 'fs';
import crypto from 'crypto';
import { MAX_OTHER_ANSWER_LENGTH, OTHER_ANSWER_PREFIX } from "./.pi/extensions/lab_os/utils/experiment_question.js";
import { createAgentRuntime } from './agent_runtime/index.js';
import { createTurnManager } from './agent_runtime/turn_manager.js';
import { toolCommand, toolDisplayStatus } from './agent_runtime/display.js';
import { createApprovalGateway } from './agent_runtime/approval.js';
import {
  clearApprovalMode, getApprovalMode, normalizeApprovalMode, setApprovalMode,
} from './agent_runtime/approval_mode.js';
import { createModelGateway } from './agent_runtime/model_gateway.js';
import {
  clearTurnContext, lastTurnContext, resetTurnContextDelivery, setTurnContext, setTurnRequest,
} from './agent_runtime/turn_context.js';
import {
  INTERNAL_EVENT_PROMPT, createEventConsumer, eventMarkerText, replyNote, reportedByLastTurn,
} from './agent_runtime/event_consumer.js';
import { bindAddress, corsOrigins, resolveEndpoints } from '../shared/endpoints.mjs';
import { AGENT_DIR, AUTH_TOKEN_PATH, LAB_OS_DIR, PI_DIR } from './agent_runtime/paths.js';
import { deleteSessionFiles } from './agent_runtime/workspace_files.js';

// Pi sessions run inside lab_os/ (data, agent_workspace); the agent code and
// its .pi resources live in lab_agent/ (agent_runtime/paths.js).
const projectRoot = LAB_OS_DIR;
// One static system prompt for every web session. Per-turn state (selected
// plan, approval mode) arrives as a context message (agent_runtime/
// turn_context.js), so switching it never rebuilds the session.
const SYSTEM_PROMPT = fs.readFileSync(
  path.join(AGENT_DIR, 'agent_runtime', 'system_prompt.md'), 'utf-8',
).trim();

// Agent runtime behind the harness contract (agent_runtime/contract.js).
// Pi Coding Agent is the first implementation; the harness never imports the
// runtime package directly.
const runtime = createAgentRuntime();

// Approval audit: who asked and who answered each card (web, auto policy,
// CLI/MCP, timeout). One JSON line per record, next to permissions.log.
const APPROVAL_LOG = path.join(projectRoot, 'agent_workspace', 'logs', 'approvals.log');
function auditApproval(sessionId, record) {
  try {
    fs.mkdirSync(path.dirname(APPROVAL_LOG), { recursive: true });
    fs.appendFileSync(APPROVAL_LOG, JSON.stringify({
      ts: new Date().toISOString(), session_id: String(sessionId || ''), ...record,
    }) + String.fromCharCode(10), 'utf-8');
  } catch { /* audit is best effort */ }
}

// Single endpoint source: shared/endpoints.json, config.local.json, LAB_*_URL env.
const ENDPOINTS = resolveEndpoints();
const app = express();
app.use(cors({ origin: corsOrigins(ENDPOINTS) }));

function readAuthToken() {
  try {
    return JSON.parse(fs.readFileSync(AUTH_TOKEN_PATH, 'utf-8')).token || '';
  } catch (e) {
    const token = crypto.randomBytes(16).toString('hex');
    fs.mkdirSync(path.dirname(AUTH_TOKEN_PATH), { recursive: true });
    fs.writeFileSync(AUTH_TOKEN_PATH, JSON.stringify({ token }), 'utf-8');
    return token;
  }
}
const AUTH_TOKEN = readAuthToken();
const LAB_BACKEND_URL = ENDPOINTS.backend_url;

app.use((req, res, next) => {
  if (req.method === 'OPTIONS') return next();
  if (req.path.startsWith('/api/agent/')) {
    const provided = req.headers['x-auth-token'];
    if (provided !== AUTH_TOKEN) {
      return res.status(401).json({ error: 'Unauthorized' });
    }
  }
  next();
});
app.use(express.json({ limit: '40mb' }));

const sessions = new Map();

// Approval gateway: tools call ctx.ui.select/confirm/input. The gateway applies
// the session's permission mode and routes to the registered approver (web SSE
// today; CLI/headless channels plug into the same interface). The UI is one
// approver, not the mechanism.
const pendingUi = new Map();
const uiStreams = new Map();
const DEFAULT_APPROVAL_MODE = normalizeApprovalMode(process.env.LAB_APPROVAL_MODE, 'ask');
const APPROVAL_TIMEOUT_MS = Math.max(
  1000,
  Number(process.env.LAB_APPROVAL_TIMEOUT_SEC || 300) * 1000,
);
const approvalGateway = createApprovalGateway({ audit: auditApproval });
const inlineTools = new Set([
  'tool_ask_experiment_question',
  'tool_run',
]);

function approvalModeFor(sessionId) {
  return getApprovalMode(sessionId, DEFAULT_APPROVAL_MODE);
}

function makeUIContext(sessionId) {
  const emit = (payload) => {
    const stream = uiStreams.get(sessionId);
    if (!stream) return;
    stream.response.write(`event: ui_request\ndata: ${JSON.stringify(payload)}\n\n`);
  };
  const ask = (method, fields, opts) => approvalGateway.request({
    requestId: crypto.randomUUID(),
    sessionId,
    turnId: turnManager.activeForSession(sessionId)?.id || null,
    method,
    fields: fields || {},
    mode: approvalModeFor(sessionId),
    stream: uiStreams.get(sessionId),
    pendingUi,
    signal: opts?.signal,
    timeout: opts?.timeout ?? APPROVAL_TIMEOUT_MS,
  });
  return {
    // Structured fields from the tool (`choices`, `kind`) travel with the
    // card; the approval policy reads them, never the option wording.
    select: (title, options, opts) => ask('select', {
      ...(opts?.labOsQuestion
        ? { title: title.split('\n', 1)[0], ...opts.labOsQuestion }
        : { title }),
      options,
      ...(Array.isArray(opts?.choices) ? { choices: opts.choices } : {}),
      ...(opts?.kind ? { kind: String(opts.kind) } : {}),
    }, opts),
    confirm: (title, message, opts) => ask('confirm', { title, message }, opts),
    input: (title, placeholder, opts) => ask('input', {
      title, placeholder, ...(opts?.kind ? { kind: String(opts.kind) } : {}),
    }, opts),
    notify: (message, type) => emit({ method: 'notify', message, notifyType: type }),
    // remaining ExtensionUIContext methods: safe no-ops (tools only use the four above)
    onTerminalInput: () => () => {},
    setStatus: () => {}, setWorkingMessage: () => {}, setWorkingVisible: () => {}, setWorkingIndicator: () => {},
    setHiddenThinkingLabel: () => {}, setWidget: () => {}, setFooter: () => {}, setHeader: () => {}, setTitle: () => {},
    custom: async () => undefined,
  };
}

const SESSION_TTL_MS = 2 * 60 * 60 * 1000;
setInterval(() => {
  const cutoff = Date.now() - SESSION_TTL_MS;
  for (const [sid, e] of sessions) {
    if (!activeTurns.has(sid) && e.lastUsed < cutoff) {
      try { e.session?.dispose(); } catch (err) {}
      clearApprovalMode(sid);
      clearTurnContext(sid);
      sessions.delete(sid);
    }
  }
}, 30 * 60 * 1000);

function textValue(value) {
  if (typeof value === 'string') return value;
  if (Array.isArray(value)) return value.map(textValue).join('');
  if (value && typeof value === 'object') {
    if (typeof value.text === 'string') return value.text;
    if (typeof value.thinking === 'string') return value.thinking;
    if (typeof value.delta === 'string') return value.delta;
    if (Array.isArray(value.content)) return textValue(value.content);
  }
  return '';
}

// Platform events are injected as internal user prompts so the agent can act
// on them. They are operating context, not conversation: the chat shows a
// one-line marker in their place (role 'event'), so the reply they triggered
// does not read as part of the previous answer. Replacing rather than
// dropping them also keeps message indices (the image route) aligned.
function isInternalEventMessage(message) {
  if (message?.role !== 'user') return false;
  return INTERNAL_EVENT_PROMPT.test(textValue(message.content).trim());
}
function visibleMessages(sessionPath, options) {
  return runtime.transcript(sessionPath, options).map(message => (isInternalEventMessage(message)
    ? { role: 'event', content: eventMarkerText(textValue(message.content)) }
    : message));
}

const modelConfigPath = path.join(PI_DIR, 'model-config.json');
const piModelsPath = path.join(PI_DIR, 'pi-models.json');
// Single model gateway: provider config, discovery, health and fallback.
const modelGateway = createModelGateway({ configPath: modelConfigPath, modelsPath: piModelsPath });

async function buildPiModelsFile() {
  return modelGateway.writeRuntimeModels(piModelsPath);
}

app.get('/api/agent/models', async (req, res) => {
  try {
    const catalog = await modelGateway.catalog();
    res.json({
      models: catalog.models,
      providers: catalog.providers,
      refreshedAt: catalog.at,
      piVersion: runtime.version,
    });
  } catch (error) {
    res.status(502).json({ error: `Model catalog unavailable: ${error?.message || error}` });
  }
});

app.get('/api/agent/approval-mode', (req, res) => {
  const sid = String(req.query.sessionId || 'default');
  res.json({ mode: approvalModeFor(sid), modes: ['auto', 'ask'], default: DEFAULT_APPROVAL_MODE });
});

app.post('/api/agent/approval-mode', (req, res) => {
  const sid = String(req.body?.sessionId || 'default');
  const mode = String(req.body?.mode || '').toLowerCase();
  if (!['auto', 'ask'].includes(mode)) {
    return res.status(400).json({ error: 'mode must be auto or ask' });
  }
  setApprovalMode(sid, mode);
  res.json({ status: 'success', mode });
});

app.get('/api/agent/providers', (req, res) => {
  res.json({ providers: modelGateway.sanitizedProviders() });
});

app.post('/api/agent/providers', (req, res) => {
  const { providers } = req.body || {};
  if (!Array.isArray(providers)) {
    res.status(400).json({ error: 'providers must be an array' });
    return;
  }

  const existing = modelGateway.providers();
  const existingById = new Map(existing.map((p) => [p.id, p]));
  const merged = providers.map((p) => {
    const { hasApiKey, ...rest } = p;
    const old = existingById.get(p.id);
    if ((!rest.apiKey || String(rest.apiKey).trim() === '') && old && old.apiKey) {
      return { ...rest, apiKey: old.apiKey };
    }
    return rest;
  });
  modelGateway.writeProviders(merged);
  res.json({ status: 'success' });
});

// The VLM is a Lab OS capability. Its provider/model/API key are owned by the
// lab backend (/api/experiment/settings/vlm); the agent only manages chat
// providers here.

// Keep web sessions in their own runtime directory. Project TUI sessions are observable, never co-written.
const webSessionDir = runtime.webSessionDir(projectRoot);
const activeTurns = new Set();
const turnManager = createTurnManager();

async function projectSessions() {
  return runtime.listSessions(projectRoot);
}

const EXCLUDED_TOOLS = ["powershell", "find", "ls", "grep"];
const warmingSessions = new Map();

// The provider/model a session file last switched to, so a reopened session
// keeps its model (the gateway falls back to a healthy one when it is gone).
function lastSessionModel(sessionPath) {
  let last = { provider: '', modelId: '' };
  try {
    for (const line of fs.readFileSync(sessionPath, 'utf-8').split('\n')) {
      if (!line.includes('"model_change"')) continue;
      try {
        const entry = JSON.parse(line);
        if (entry.type === 'model_change') {
          last = { provider: entry.provider || '', modelId: entry.modelId || '' };
        }
      } catch {}
    }
  } catch {}
  return last;
}

async function warmSessionEntry(id) {
  const item = (await projectSessions()).find(s => s.id === id);
  if (!item) throw new Error('Session not found');
  if (item.source !== 'web') throw new Error('Terminal sessions are read-only in the web UI.');
  const modelsFile = await buildPiModelsFile();
  const modelRuntime = await runtime.createModelRuntime({ modelsPath: modelsFile });
  const previous = lastSessionModel(item.path);
  const resolved = await modelGateway.resolve(previous.provider, previous.modelId);
  const model = resolved.modelId
    ? modelRuntime.getModel(resolved.provider, resolved.modelId)
    : null;
  if (!model) throw new Error('No healthy model is available to open this conversation.');
  const resourceLoader = await runtime.createLoader({
    cwd: projectRoot,
    systemPromptOverride: () => SYSTEM_PROMPT,
  });
  const session = await runtime.createSession({
    cwd: projectRoot,
    sessionId: id,
    existingPath: item.path,
    dir: webSessionDir,
    modelRuntime,
    model,
    excludeTools: EXCLUDED_TOOLS,
    resourceLoader,
    uiContext: makeUIContext(id),
    mode: 'rpc',
  });
  const existing = sessions.get(id);
  if (existing) {
    try { session.dispose(); } catch (e) {}
    return existing;
  }
  if (activeTurns.has(id)) {
    try { session.dispose(); } catch (e) {}
    throw new Error('This conversation already has an active response.');
  }
  const entry = {
    session,
    path: item.path,
    modelKey: `${resolved.provider}:${resolved.modelId}`,
    lastUsed: Date.now(),
  };
  restoreTurnState(id, entry);
  resetTurnContextDelivery(id);
  sessions.set(id, entry);
  return entry;
}

// A conversation reopened by a fresh process (an event delivered after a
// restart) gets the operator's last plan and approval mode back from its
// transcript; otherwise its event turns would run with no plan in Ask mode.
// A mode this process already holds for the session always wins.
function restoreTurnState(sid, entry) {
  if (getApprovalMode(sid, '')) return;
  const sessionPath = sessionPathFor(entry);
  if (!sessionPath) return;
  let saved = null;
  try {
    saved = lastTurnContext(fs.readFileSync(sessionPath, 'utf8'));
  } catch (error) {
    console.warn('[Session] Cannot restore the turn context:', error.message);
  }
  if (!saved) return;
  setApprovalMode(sid, saved.approvalMode);
  entry.currentPlanId = saved.planId;
  entry.currentPlanName = saved.planName;
}

async function ensureSessionEntry(id) {
  const existing = sessions.get(id);
  if (existing) return existing;
  if (warmingSessions.has(id)) return warmingSessions.get(id);
  const promise = warmSessionEntry(id).finally(() => warmingSessions.delete(id));
  warmingSessions.set(id, promise);
  return promise;
}

const TEMP_CONTROL_DIR = path.join(projectRoot, 'collected_data', 'temp_control');
const BATCH_ID_RE = /^[0-9]{8}_[0-9]{6}(?:_[0-9]+)?$/;

function sessionBatchIds(sessionPath) {
  const ids = new Set();
  const add = (value) => {
    if (typeof value === 'string' && BATCH_ID_RE.test(value)) ids.add(value);
  };
  let raw;
  try { raw = fs.readFileSync(sessionPath, 'utf-8'); } catch { return []; }
  let startedTargetRun = false;
  for (const line of raw.split(/\r?\n/)) {
    if (!line.trim()) continue;
    let entry;
    try { entry = JSON.parse(line); } catch { continue; }
    if (entry?.type !== 'message' || !entry.message) continue;
    const message = entry.message;
    if (message.role === 'toolResult') {
      const details = message.details || {};
      if (message.toolName === 'tool_runs' && details.controller) {
        // Only associate a target result with this conversation if the
        // conversation actually started a target controller. A history-only
        // question must not make an old run deletable.
        if (startedTargetRun) {
          add(details.run_id);
          add(details.batch_id);
          const text = Array.isArray(message.content)
            ? message.content.map(part => part?.text || '').join('\n')
            : String(message.content || '');
          for (const match of text.matchAll(/"run_id"\s*:\s*"([0-9]{8}_[0-9]{6}(?:_[0-9]+)?)"/g)) {
            add(match[1]);
          }
        }
      } else if (message.toolName === 'tool_run' && details.mode === 'protocol') {
        add(details.run_id);
        add(details.batch_id);
      }
    } else if (message.role === 'assistant' && Array.isArray(message.content)) {
      for (const block of message.content) {
        if (block?.type !== 'toolCall') continue;
        if (block.name === 'tool_run'
            && (block.arguments?.target_c != null || block.arguments?.preset === 'calibrate')) startedTargetRun = true;
        if (startedTargetRun && block.name === 'tool_update_thermal_profile') {
          add(block.arguments?.run_id);
        }
      }
    }
  }
  return [...ids];
}

function batchFolder(batchId) {
  if (!BATCH_ID_RE.test(String(batchId || ''))) return null;
  const folder = path.join(TEMP_CONTROL_DIR, batchId);
  return fs.existsSync(folder) && fs.statSync(folder).isDirectory() ? folder : null;
}

function addFolderToZip(zip, folder, zipPath) {
  for (const entry of fs.readdirSync(folder, { withFileTypes: true })) {
    const full = path.join(folder, entry.name);
    const childPath = `${zipPath}/${entry.name}`;
    if (entry.isDirectory()) {
      addFolderToZip(zip, full, childPath);
    } else if (entry.isFile()) {
      zip.file(childPath, fs.readFileSync(full));
    }
  }
}

async function backendRunActive() {
  const headers = { 'X-Auth-Token': AUTH_TOKEN };
  try {
    const [control, experiment] = await Promise.all([
      fetch(`${LAB_BACKEND_URL}/api/temp-control/status`, { headers, signal: AbortSignal.timeout(3000) }),
      fetch(`${LAB_BACKEND_URL}/api/experiment/status`, { headers, signal: AbortSignal.timeout(3000) }),
    ]);
    const controlState = control.ok ? await control.json() : {};
    const experimentState = experiment.ok ? await experiment.json() : {};
    return Boolean(controlState.running || experimentState.is_running);
  } catch {
    return false;
  }
}

function sessionMarkdown(item) {
  const title = item.name || item.firstMessage || item.id;
  const lines = [
    `# ${title}`,
    '',
    `- Session: ${item.id}`,
    `- Source: ${item.source}`,
    `- Modified: ${item.modified || 'unknown'}`,
    '',
  ];
  try {
    const messages = visibleMessages(item.path);
    const model = messages.find(message => message.modelLabel)?.modelLabel;
    if (model) lines.push(`- Model: ${model}`, '');
    for (const message of messages) {
      if (message.role === 'event') {
        lines.push(`_Automatic follow-up: ${message.content}_`, '');
        continue;
      }
      if (!message.content && !message.thinking && !message.tools?.length && !message.images?.length) continue;
      lines.push(`## ${message.role === 'user' ? 'User' : 'Assistant'}`, '');
      if (message.thinking) {
        lines.push('### Thinking', '', message.thinking.trim(), '');
      }
      if (message.content) {
        const content = message.content.replace(/\[\[[^\]]*\]\]/g, '').trim();
        if (content) lines.push(content, '');
      }
      if (message.images?.length) {
        lines.push(`_${message.images.length} image attachment(s)_`, '');
      }
      for (const tool of message.tools || []) {
        const detail = tool.error || tool.result;
        const suffix = tool.durationMs != null ? ` (${(tool.durationMs / 1000).toFixed(1)}s)` : '';
        lines.push(`- Tool \`${tool.name}\`${tool.command ? `: ${tool.command}` : ''}${suffix}`
          + `${detail ? `\n\n  \`\`\`\n  ${String(detail).trim()}\n  \`\`\`` : ''}`);
      }
      if (message.tools?.length) lines.push('');
    }
  } catch {
    lines.push('_Could not render the transcript._', '');
  }
  return lines.join('\n');
}

function pendingUiForSession(sessionId) {
  return pendingUiRequestsForSession(sessionId)[0] || null;
}

function pendingUiRequestsForSession(sessionId) {
  const requests = [];
  for (const [id, pending] of pendingUi) {
    if (pending.sessionId === sessionId) {
      requests.push(describePending(id, pending));
    }
  }
  return requests;
}

function describePending(id, pending) {
  const createdAt = pending.createdAt || null;
  const age = createdAt ? Math.max(0, Math.round((Date.now() - Date.parse(createdAt)) / 1000)) : null;
  return {
    id,
    session_id: pending.sessionId,
    turn_id: pending.turnId || null,
    method: pending.method,
    ...pending.fields,
    created_at: createdAt,
    age_sec: age,
  };
}

function pendingApprovalList(sessionId) {
  const requests = [];
  for (const [id, pending] of pendingUi) {
    if (!sessionId || pending.sessionId === sessionId) {
      requests.push(describePending(id, pending));
    }
  }
  return requests;
}

function answerPendingUi(id, body = {}) {
  const { sessionId, value, other_value, confirmed, cancelled, channel } = body;
  const pending = pendingUi.get(id);
  if (!pending || (sessionId && pending.sessionId !== sessionId)) {
    return { status: 404, body: { status: 'not_found', error: 'This question is no longer waiting for a reply.' } };
  }
  const answerChannel = ['web', 'cli', 'mcp', 'headless', 'api'].includes(channel)
    ? channel : 'api';
  if (cancelled) {
    pending.finish(undefined, answerChannel);
  } else if (other_value !== undefined) {
    const answer = typeof other_value === 'string' ? other_value.trim() : '';
    if (pending.method !== 'select' || !pending.fields.other_label || !answer || answer.length > MAX_OTHER_ANSWER_LENGTH) {
      return { status: 400, body: { status: 'invalid', error: 'Enter a valid custom answer before submitting.' } };
    }
    pending.finish(OTHER_ANSWER_PREFIX + answer, answerChannel);
  } else if (pending.method === 'confirm') {
    pending.finish(confirmed === true, answerChannel);
  } else {
    if (pending.method === 'select' && (!pending.fields.options.includes(value) || value === pending.fields.other_label)) {
      return { status: 400, body: { status: 'invalid', error: 'Select one of the available options.' } };
    }
    pending.finish(value, answerChannel);
  }
  return { status: 200, body: { status: 'ok' } };
}

app.get('/api/agent/approvals', (req, res) => {
  const sessionId = req.query.sessionId ? String(req.query.sessionId) : null;
  const approvals = pendingApprovalList(sessionId);
  res.json({ approvals, count: approvals.length });
});

app.post('/api/agent/approvals/:id/respond', (req, res) => {
  const result = answerPendingUi(req.params.id, req.body || {});
  res.status(result.status).json(result.body);
});

app.get('/api/agent/sessions', async (req, res) => {
  const list = await projectSessions();
  const requestedLimit = Number(req.query.limit);
  const limit = Number.isFinite(requestedLimit) && requestedLimit > 0
    ? Math.min(Math.floor(requestedLimit), 200) : 0;
  const offset = Math.max(0, Math.floor(Number(req.query.offset) || 0));
  const page = limit ? list.slice(offset, offset + limit) : list.slice(offset);
  res.setHeader('X-Total-Count', String(list.length));
  res.json(page.map(s => ({ id: s.id, title: (s.name || s.firstMessage || s.id).slice(0, 80),
    source: s.source, modified: s.modified, busy: s.source === 'web' && (activeTurns.has(s.id) || !!pendingUiForSession(s.id)) })));
});

app.patch('/api/agent/sessions/:id', async (req, res) => {
  const id = req.params.id;
  const name = String(req.body?.name || '').trim();
  if (!name || name.length > 80) return res.status(400).json({ error: 'Name must be 1-80 characters.' });
  const item = (await projectSessions()).find(s => s.id === id);
  if (!item) return res.status(404).json({ error: 'Session not found' });
  if (item.source !== 'web') return res.status(403).json({ error: 'Terminal sessions are read-only in the web UI.' });
  if (activeTurns.has(id) || pendingUiForSession(id) || await backendRunActive()) {
    return res.status(409).json({ error: 'A run is active. Try again when it finishes.' });
  }
  try {
    runtime.renameSession(item.path, name);
    sessions.get(id)?.session?.setSessionName?.(name);
    return res.json({ id, name });
  } catch (error) {
    return res.status(500).json({ error: 'Could not rename the conversation.' });
  }
});

app.post('/api/agent/sessions/:id/rewind', async (req, res) => {
  const id = req.params.id;
  if (activeTurns.has(id) || pendingUiForSession(id)) {
    return res.status(409).json({ error: 'A run is active. Wait for it to finish first.' });
  }
  let entry;
  try {
    entry = await ensureSessionEntry(id);
  } catch (error) {
    return res.status(409).json({ error: error.message || 'Could not open the conversation.' });
  }
  try {
    const result = await entry.session.rewindLastUserMessage?.();
    if (!result) return res.status(409).json({ error: 'No user message can be retried.' });
    if (!result.rewound) {
      return res.status(409).json({ error: 'The first message cannot be edited in place. Start a new chat.' });
    }
    return res.json(result);
  } catch (error) {
    return res.status(500).json({ error: error.message || 'Could not rewind the conversation.' });
  }
});

app.get('/api/agent/context-usage', async (req, res) => {
  const sessionId = String(req.query.sessionId || '');
  let usage = null;
  let entry = sessions.get(sessionId);
  if (!entry && sessionId) {
    try { entry = await ensureSessionEntry(sessionId); } catch (e) { entry = null; }
  }
  try { usage = entry?.session?.getContextUsage?.() || null; } catch (e) { usage = null; }
  res.json({ usage, loaded: Boolean(entry) });
});

app.post('/api/agent/compact', async (req, res) => {
  const sessionId = String(req.body?.sessionId || '');
  if (activeTurns.has(sessionId) || pendingUiForSession(sessionId)) {
    return res.status(409).json({ error: 'A run is active. Wait for it to finish first.' });
  }
  let entry;
  try {
    entry = await ensureSessionEntry(sessionId);
  } catch (error) {
    return res.status(409).json({ error: error.message || 'Could not open the conversation.' });
  }
  try {
    await entry.session.compact?.();
    let usage = null;
    try { usage = entry.session.getContextUsage?.() || null; } catch (e) { usage = null; }
    return res.json({ status: 'compacted', usage });
  } catch (error) {
    return res.status(500).json({ error: error.message || 'Could not compact the conversation.' });
  }
});

app.get('/api/agent/sessions/:id/export', async (req, res) => {
  const id = req.params.id;
  const item = (await projectSessions()).find(s => s.id === id);
  if (!item) return res.status(404).json({ error: 'Session not found' });
  if (activeTurns.has(id) || pendingUiForSession(id) || await backendRunActive()) {
    return res.status(409).json({ error: 'A run is active. Try again when it finishes.' });
  }
  try {
    const zip = new JSZip();
    zip.file('session.jsonl', fs.readFileSync(item.path));
    zip.file('session.md', sessionMarkdown(item));
    for (const batchId of sessionBatchIds(item.path)) {
      const folder = batchFolder(batchId);
      if (folder) addFolderToZip(zip, folder, batchId);
    }
    const archive = await zip.generateAsync({ type: 'nodebuffer', compression: 'DEFLATE' });
    res.setHeader('Content-Type', 'application/zip');
    res.setHeader('Content-Disposition', `attachment; filename="lab-agent-${id}.zip"`);
    res.send(archive);
  } catch (error) {
    return res.status(500).json({ error: 'Could not export the conversation data.' });
  }
});

app.delete('/api/agent/sessions/:id', async (req, res) => {
  const id = req.params.id;
  const item = (await projectSessions()).find(s => s.id === id);
  if (!item) return res.status(404).json({ error: 'Session not found' });
  if (item.source !== 'web' || path.dirname(path.resolve(item.path)) !== webSessionDir || path.extname(item.path) !== '.jsonl') {
    return res.status(403).json({ error: 'Terminal sessions are read-only in the web UI.' });
  }
  // Keep the busy check, cache eviction and single-file unlink in one event-loop turn.
  if (activeTurns.has(id) || pendingUiForSession(id) || await backendRunActive()) {
    return res.status(409).json({ error: 'A run is active. Try again when it finishes.' });
  }
  try {
    const batchIds = sessionBatchIds(item.path);
    sessions.get(id)?.session.dispose();
    sessions.delete(id);
    fs.unlinkSync(item.path);
    clearApprovalMode(id);
    clearTurnContext(id);
    for (const batchId of batchIds) {
      const folder = batchFolder(batchId);
      if (folder) fs.rmSync(folder, { recursive: true, force: true });
    }
    // Scripts, plots and exports this conversation created in agent_workspace.
    try {
      deleteSessionFiles(path.join(projectRoot, 'agent_workspace'), id);
    } catch (error) {
      console.warn(`[Workspace] could not delete the files of session ${id}: ${error.message}`);
    }
    return res.status(204).end();
  } catch (error) {
    if (error.code === 'ENOENT') return res.status(404).json({ error: 'Session not found' });
    return res.status(500).json({ error: 'Could not delete the conversation or its run data.' });
  }
});

app.get('/api/agent/sessions/:id/images/:messageIndex/:imageIndex', async (req, res) => {
  const item = (await projectSessions()).find(s => s.id === req.params.id);
  if (!item) return res.status(404).json({ error: 'Session not found' });
  const messages = visibleMessages(item.path, { includeImages: true });
  const message = messages[Number(req.params.messageIndex)];
  const image = message?.images?.[Number(req.params.imageIndex)];
  const match = /^data:([^;]+);base64,([\s\S]+)$/.exec(image?.dataUrl || '');
  if (!match) return res.status(404).json({ error: 'Image not found' });
  const buffer = Buffer.from(match[2], 'base64');
  res.setHeader('Content-Type', match[1]);
  res.setHeader('Cache-Control', 'private, max-age=60');
  res.send(buffer);
});

app.get('/api/agent/sessions/:id', async (req, res) => {
  const item = (await projectSessions()).find(s => s.id === req.params.id);
  if (!item) return res.status(404).json({ error: 'Session not found' });
  const partial = sessions.get(item.id)?.liveThinking;
  res.json({
    source: item.source,
    active: activeTurns.has(item.id),
    liveThinking: partial && {
      modelLabel: partial.model,
      thinking: (Array.isArray(partial.content) ? partial.content : [])
        .filter(b => b.type === 'thinking' || b.type === 'reasoning')
        .map(b => textValue(b.thinking ?? b.text ?? b))
        .join(String.fromCharCode(10)),
    },
    pending_ui: pendingUiForSession(item.id),
    context_usage: (() => {
      try { return sessions.get(item.id)?.session?.getContextUsage?.() || null; } catch (e) { return null; }
    })(),
    messages: visibleMessages(item.path, { includeImages: false }),
  });
});

// Reviews a failed spec attempt. Requested by the backend as an
// `attempt_review` agent event; the answer goes back through the event queue.
async function reviewAttempt({ plan = {}, evidence, remaining_sec } = {}) {
  let reviewer;
  try {
    const modelRuntime = await runtime.createModelRuntime({ modelsPath: await buildPiModelsFile() });
    const resolved = await modelGateway.resolve(plan.reviewer_provider, plan.reviewer_model);
    const model = modelRuntime.getModel(resolved.provider, resolved.modelId);
    if (!model) return { error: 'Review model unavailable' };
    const loader = await runtime.createLoader({
      cwd: projectRoot, noExtensions: true, noSkills: true,
      systemPromptOverride: () => 'Review thermal evidence. Return one JSON object with reason and extend_hold_sec (integer). Zero stops. Only recommend a longer hold for failed steady-state checks when the remaining budget supports repeating the experiment and fresh evidence is likely.',
    });
    reviewer = await runtime.createSession({
      cwd: projectRoot, modelRuntime, model,
      noTools: 'all', resourceLoader: loader, ephemeral: true,
    });
    const timer = setTimeout(() => reviewer.abort(), 75000);
    try {
      await reviewer.prompt(JSON.stringify({ plan, evidence, remaining_sec }));
      return JSON.parse(reviewer.getLastAssistantText());
    } finally { clearTimeout(timer); }
  } catch (error) {
    console.warn('[Thermal review]', error.name);
    return { error: 'Planner could not return a verified adjustment' };
  }
  finally { reviewer?.dispose(); }
}

const internalRunQueues = new Map();
const internalRunActive = new Set();

function hardwareEventPrompt(payload) {
  const runId = String(payload.links?.run_id || payload.run_id || '');
  const runPart = runId ? ` It affects run ${runId}; read it with tool_runs(action="get", run_id="${runId}").` : '';
  if (payload.event === 'safety_trip') {
    return `[Lab safety] The thermal guard tripped: ${payload.cam_id || 'a camera'} read ${payload.temp_c} °C (limit ${payload.limit_c} °C). ` +
      `All outputs were switched off and leases ${JSON.stringify(payload.revoked || [])} were revoked.${runPart} ` +
      `Report what happened and what the evidence shows. Do not re-energize anything without the user's explicit request.`;
  }
  if (payload.event === 'lease_expired') {
    return `[Lab device] The lease on ${payload.resource || 'a device'} held by ${payload.owner || 'an owner'} ended (${payload.reason || 'expired'}); ` +
      `its safe action ${payload.safe_action_ok ? 'succeeded' : 'FAILED - the device may still be energized'}.${runPart} ` +
      `Check the run and report. If this run was already reported in this conversation, reply with one short line.`;
  }
  if (payload.event === 'device_offline' || payload.event === 'device_online') {
    const state = payload.event === 'device_offline' ? 'disconnected' : 'reconnected';
    return `[Lab device] Device ${payload.device_id || 'unknown'} ${state}.${runPart} ` +
      (payload.event === 'device_offline'
        ? 'Its driver applies its own safety shutdown. Check whether any run depends on it and report; do not restart runs on your own.'
        : 'Its driver forces outputs off on reconnect. Report it in one short line; resume work only if the user asked for it.');
  }
  return `[Lab event] ${payload.event || 'event'}: ${JSON.stringify(payload).slice(0, 800)}`;
}

const HARDWARE_EVENTS = new Set(['safety_trip', 'lease_expired', 'device_offline', 'device_online']);

function internalRunPrompt(payload) {
  if (HARDWARE_EVENTS.has(payload.event)) return hardwareEventPrompt(payload);
  const runId = String(payload.run_id || '');
  if (payload.event === 'awaiting_operator') {
    return `[Lab run event] Run ${runId} is awaiting a decision: ${payload.message || 'an anomaly was reported'}. ` +
      `Read it with tool_runs(action="get") and decide: continue with tool_runs(action="continue") on the parent run, or tool_runs(action="stop"). ` +
      `Do not ask the user; use the recorded evidence.`;
  }
  if (payload.event === 'campaign_decision') {
    const cid = String(payload.campaign_id || '');
    const name = payload.campaign_name ? ` "${payload.campaign_name}"` : '';
    const progress = payload.run_id
      ? `Run ${payload.run_id} finished with status ${payload.run_status || 'unknown'}. `
      : 'The campaign is waiting for its first candidate. ';
    const remaining = payload.remaining_runs != null
      ? `${payload.remaining_runs} run(s) left in the approved budget. ` : '';
    return `[Lab campaign] ${progress}Campaign ${cid}${name} needs your decision. ${remaining}` +
      `Read the evidence with tool_campaign(action="get", campaign_id="${cid}", include_report=true), then submit the next candidate with tool_campaign(action="submit", campaign_id="${cid}", parameters={...}) or stop it with tool_campaign(action="control", campaign_id="${cid}", control_action="stop"). ` +
      `First verify the campaign's current state with tool_campaign(action="get", campaign_id="${cid}"); if it is no longer waiting, reply with one short line and do nothing. Stay inside the approved manifest budget, constraints and safety limits; do not ask the user unless the evidence falls outside that envelope.`;
  }
  const conclusion = payload.conclusion && typeof payload.conclusion === 'object'
    ? ` Conclusion: ${payload.conclusion.action || 'recorded'}${payload.conclusion.reason ? ' — ' + payload.conclusion.reason : ''}.` : '';
  return `[Lab run event] Run ${runId} finished with status ${payload.status || 'unknown'}: ${payload.reason || 'no reason recorded'}.${conclusion} ` +
    `Read it with tool_runs(action="get") and report the outcome. If it failed, diagnose from the recorded evidence; do not start a new run without user intent. ` +
    `If this run was already reported in this conversation, reply with one short line and take no further action.`;
}

function sessionPathFor(entry) {
  return entry?.path || entry?.session?.sessionFile?.() || null;
}

// Last non-user text of a conversation, or '' when it cannot be read. Used
// only to skip a duplicate report, so a read failure must never throw.
function lastAssistantText(entry) {
  const sessionPath = sessionPathFor(entry);
  if (!sessionPath) return '';
  let messages;
  try {
    messages = runtime.transcript(sessionPath);
  } catch (error) {
    console.warn('[Run event] Cannot read the transcript:', error.message);
    return '';
  }
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    if (messages[index]?.role === 'user') continue;
    const text = textValue(messages[index]?.content);
    if (text.trim()) return text;
  }
  return '';
}

function lastTurnReport(entry, runId) {
  const sessionPath = sessionPathFor(entry);
  if (!sessionPath) return '';
  try {
    return reportedByLastTurn(runtime.transcript(sessionPath, { includeImages: false }), runId);
  } catch (error) {
    console.warn('[Run event] Cannot read the transcript:', error.message);
    return '';
  }
}

async function runEventStillRelevant(payload) {
  if (payload.event !== 'campaign_decision') return true;
  const campaignId = String(payload.campaign_id || '');
  if (!campaignId) return true;
  try {
    const res = await fetch(
      `${LAB_BACKEND_URL}/api/campaigns/${encodeURIComponent(campaignId)}`,
      { headers: { 'X-Auth-Token': AUTH_TOKEN }, signal: AbortSignal.timeout(3000) },
    );
    if (!res.ok) return true;
    const state = await res.json();
    if (!['running', 'paused'].includes(String(state.status || ''))) return false;
    if (payload.reason === 'waiting_for_first_candidate') {
      const active = (state.candidates || []).some(candidate =>
        ['proposed', 'queued', 'running'].includes(candidate.status));
      if (active) return false;
    }
    return true;
  } catch {
    return true;
  }
}

async function drainInternalRunQueue(sid) {
  if (internalRunActive.has(sid)) return;
  internalRunActive.add(sid);
  try {
    const queue = internalRunQueues.get(sid) || [];
    while (queue.length) {
      let waitTicks = 0;
      while (activeTurns.has(sid) || pendingUiForSession(sid)) {
        if (waitTicks++ > 200) break;
        await new Promise(resolve => setTimeout(resolve, 3000));
      }
      const item = queue.shift();
      if (activeTurns.has(sid) || pendingUiForSession(sid)) {
        item.settle({ status: 'dropped', note: 'The session stayed busy for 10 minutes.' });
        continue;
      }
      // One event must never take the service down: whatever goes wrong while
      // handling it settles that event and the queue moves on.
      try {
        item.settle(await runQueuedEvent(sid, item.payload));
      } catch (error) {
        console.warn('[Run event] Event handling failed:', error?.stack || error);
        item.settle({ status: 'dropped', note: `Event handling failed: ${error?.message || error}` });
      }
    }
  } finally {
    internalRunActive.delete(sid);
    if ((internalRunQueues.get(sid) || []).length) void drainInternalRunQueue(sid);
  }
}

// Handles one queued event and returns its ack ({status, note}).
async function runQueuedEvent(sid, payload) {
  const entry = sessions.get(sid);
  if (!entry?.session) {
    return { status: 'dropped', note: 'The session was closed before the event ran.' };
  }
  if (!(await runEventStillRelevant(payload))) {
    return { status: 'acked', note: 'No longer relevant.' };
  }
  // If the event arrived while a turn was already running, that turn very
  // likely produced the conclusion (it was following the run). Only start a
  // separate reporting turn when it did not follow it: a wake-up turn after a
  // full report only says "already reported", and that line would then stand
  // in Activity as the agent's reply.
  if (payload.queued_during_turn) {
    const reportedId = payload.event === 'campaign_decision'
      ? payload.campaign_id : payload.run_id;
    const report = reportedId ? lastTurnReport(entry, reportedId) : '';
    if (report) {
      console.log(`[Run event] ${payload.event} ${reportedId} already reported by the active turn`);
      return { status: 'acked', note: replyNote(report, 'Already reported by the active turn.') };
    }
  }
  // Every mode gets a real chat reply. The approval mode still gates what
  // the turn can do (Ask surfaces approval cards), so the operator never
  // has to leave the chat to learn what happened.
  const [provider, modelId] = String(entry.modelKey || '').split(':');
  const body = {
    prompt: internalRunPrompt(payload),
    sessionId: sid,
    provider: provider || undefined,
    modelId: modelId || undefined,
    currentPlanId: entry.currentPlanId || '',
    currentPlanName: entry.currentPlanName || '',
    permissionMode: approvalModeFor(sid),
  };
  try {
    const result = await startTurn(body, null);
    if (!result.started) {
      console.warn('[Run event] Internal turn was not started:', result.error);
      return { status: 'dropped', note: `Turn not started: ${result.error || 'unknown'}` };
    }
    return { status: 'acked', note: result.failed ? `Turn failed: ${result.error || ''}` : replyNote(lastAssistantText(entry)) };
  } catch (error) {
    console.warn('[Run event] Internal turn failed:', error.message);
    return { status: 'dropped', note: `Turn failed: ${error.message}` };
  }
}

function liveSessionIds() {
  return [...sessions].filter(([, entry]) => entry?.session && entry.modelKey).map(([sid]) => sid);
}

// An event from the backend queue: run a same-session turn for it. A session
// that is not loaded (for example after this service restarted) is reopened
// from disk. The returned promise settles when the turn has run, and only then
// is the event acked, so a restart in between delivers it again.
const deliveredEvents = new Set();

async function handleRunEvent(event) {
  const sid = String(event?.session_id || '');
  if (!/^[a-zA-Z0-9_-]{1,100}$/.test(sid)) {
    return { status: 'dropped', note: 'The event names no valid chat session.' };
  }
  if (Number.isInteger(event?.id)) {
    if (deliveredEvents.has(event.id)) return { status: 'acked', note: 'Already delivered.' };
    deliveredEvents.add(event.id);
    if (deliveredEvents.size > 5000) deliveredEvents.delete(deliveredEvents.values().next().value);
  }
  let entry = sessions.get(sid);
  if (!entry?.session || !entry.modelKey) {
    try {
      entry = await ensureSessionEntry(sid);
    } catch (error) {
      return { status: 'dropped', note: `Session ${sid} cannot take the event: ${error.message}` };
    }
  }
  const kind = String(event?.kind || 'run_event');
  const payload = { ...(event.payload || {}) };
  if (kind !== 'run_event') payload.event = kind;
  return new Promise(settle => {
    const queue = internalRunQueues.get(sid) || [];
    queue.push({
      payload: { ...payload, queued_during_turn: activeTurns.has(sid) || pendingUiForSession(sid) },
      settle,
    });
    internalRunQueues.set(sid, queue);
    void drainInternalRunQueue(sid);
  });
}

const eventConsumer = createEventConsumer({
  backendUrl: LAB_BACKEND_URL,
  authToken: AUTH_TOKEN,
  consumerName: `agent-${process.pid}`,
  liveSessions: liveSessionIds,
  onEvent: async (event) => (event.kind === 'run_event' || HARDWARE_EVENTS.has(event.kind)
    ? handleRunEvent(event)
    : { status: 'dropped', note: `Unknown event kind: ${event.kind}` }),
  onRequest: async (event) => (event.kind === 'attempt_review'
    ? reviewAttempt(event.payload || {})
    : { error: `Unknown request kind: ${event.kind}` }),
});

// Runs one agent turn. `res` is the HTTP SSE response for /api/agent/chat,
// or null for an internal (event-triggered) turn, which is awaited directly.
// Resolves to { started, turnId?, failed?, error? } when the turn has ended.
async function startTurn(params, res = null) {
  const {
    prompt, sessionId, provider, modelId, images, currentPlanId, currentPlanName,
    permissionMode, resume,
  } = params || {};
  const refuse = (error) => {
    res?.end(`event: error\ndata: ${JSON.stringify({ error })}\n\n`);
    return { started: false, error };
  };

  if (res) {
    res.setHeader('Content-Type', 'text/event-stream');
    res.setHeader('Cache-Control', 'no-cache');
    res.setHeader('Connection', 'keep-alive');
  }

  const sid = sessionId || 'default';
  if (!/^[a-zA-Z0-9_-]{1,100}$/.test(sid)) {
    res?.status(400).end();
    return { started: false, error: 'Invalid session id.' };
  }
  if (permissionMode !== undefined) {
    const mode = String(permissionMode || '').toLowerCase();
    if (!['auto', 'ask'].includes(mode)) {
      return refuse('permissionMode must be auto or ask.');
    }
    setApprovalMode(sid, mode);
  }
  const approvalMode = approvalModeFor(sid);
  if (activeTurns.has(sid)) {
    return refuse('This conversation already has an active response.');
  }
  activeTurns.add(sid);
  const turn = turnManager.create(sid, {
    provider: provider || '', model_id: modelId || '',
    plan_id: currentPlanId || '', plan_name: currentPlanName || '',
    // A turn the platform started for an event carries the chat marker.
    marker: !res && INTERNAL_EVENT_PROMPT.test(String(prompt || '').trim()) ? eventMarkerText(prompt) : '',
  });
  // An operator message opens a new request: the runs this turn starts are
  // grouped under it in Activity. Event-woken turns (res === null) and
  // resumed turns keep the request they continue.
  if (res && !resume) setTurnRequest(sid, { id: turn.id, prompt });
  if (res) {
    res.setHeader('X-Turn-Id', turn.id);
    turnManager.subscribe(turn, res);
  }
  const send = (event, data) => turnManager.emit(turn, event, data);
  const sendRaw = (chunk, store = true) => turnManager.emitRaw(turn, chunk, { store });
  const uiStream = { pendingIds: new Set(), response: { write: chunk => sendRaw(chunk) } };
  uiStreams.set(sid, uiStream);
  let failed = false;
  let heartbeat = null;
  try {

    const modelsFile = await buildPiModelsFile();
    const modelRuntime = await runtime.createModelRuntime({ modelsPath: modelsFile });
    let model;
    let effectiveProvider = provider;
    let effectiveModelId = modelId;
    if (provider && modelId) {
      model = modelRuntime.getModel(provider, modelId);
      if (!model) {
        const resolved = await modelGateway.resolve(provider, modelId);
        model = modelRuntime.getModel(resolved.provider, resolved.modelId);
        if (model) {
          effectiveProvider = resolved.provider;
          effectiveModelId = resolved.modelId;
          console.warn(`[ModelGateway] ${resolved.reason}`);
        }
      }
      if (!model) {
        const error = 'No healthy model is available for this request.';
        if (res) res.end(`event: error\ndata: ${JSON.stringify({ error })}\n\n`);
        else send('error', { error });
        failed = true;
        return;
      }
    }

    const modelKey = effectiveProvider && effectiveModelId ? `${effectiveProvider}:${effectiveModelId}` : '';
    let entry = sessions.get(sid);
    const modelChanged = modelKey && entry && entry.modelKey !== modelKey;
    // Only a model change rebuilds the runtime session. Plan and approval
    // mode travel as per-turn context, keeping the session id, history and the
    // prompt-cache prefix.
    if (!entry || modelChanged) {

      if (entry?.session) {
        try { entry.session.dispose(); } catch (e) {}
      }

      const resourceLoader = await runtime.createLoader({
        cwd: projectRoot,
        systemPromptOverride: () => SYSTEM_PROMPT,
      });

      const known = (await projectSessions()).find(info => info.id === sid);
      if (known?.source === 'terminal') throw new Error('Terminal sessions are read-only in the web UI.');
      if (!known && resume === true) throw new Error('This conversation no longer exists. Start a new chat.');
      const session = await runtime.createSession({
        cwd: projectRoot,
        sessionId: sid,
        existingPath: known?.path || null,
        dir: webSessionDir,
        modelRuntime,
        model,
        excludeTools: EXCLUDED_TOOLS,
        resourceLoader,
        uiContext: makeUIContext(sid),
        mode: "rpc",
      });
      entry = { session, path: known?.path || null, modelKey, lastUsed: Date.now() };
      resetTurnContextDelivery(sid);
      sessions.set(sid, entry);
    }
    setTurnContext(sid, {
      planId: currentPlanId || '', planName: currentPlanName || '', approvalMode,
    });
    entry.lastUsed = Date.now();
    entry.currentPlanId = currentPlanId || '';
    entry.currentPlanName = currentPlanName || '';

    const { session } = entry;

    // The runtime adapter delivers normalized contract events (see
    // agent_runtime/contract.js): model / thinking_start / thinking_delta /
    // thinking_end / text_delta / tool_call / tool_result / turn_end.
    const unsubscribe = session.subscribe((event) => {
      if (event.type === 'thinking_start' || event.type === 'thinking_delta') {
        if (!entry.liveThinking) send('thinking_start', {});
        entry.liveThinking = true;
        if (event.type === 'thinking_delta') {
          send('thinking_delta', { delta: event.delta });
        }
        return;
      }
      if (event.type === 'thinking_end') {
        if (entry.liveThinking) {
          delete entry.liveThinking;
          send('thinking_end', {});
        }
        return;
      }
      if (event.type === 'model') {
        send('model', { model: event.model });
        return;
      }
      if (event.type === 'text_delta') {
        send('text_delta', { delta: event.delta });
        return;
      }
      if (event.type === 'tool_call') {
        if (inlineTools.has(event.name)) return;
        send('tool_start', {
          id: event.id || 'default_id',
          toolName: event.name,
          command: toolCommand(event.args ?? {}),
        });
        return;
      }
      if (event.type === 'tool_result') {
        const resultText = event.result?.content?.[0]?.text
          ?? event.result?.text ?? event.result?.output ?? null;
        if (inlineTools.has(event.name)) {
          const runId = event.result?.details?.run_id;
          if (event.name === 'tool_run' && event.result?.details?.mode === 'spec' && typeof runId === 'string') {
            send('experiment_run', { run_id: runId });
          }
          return;
        }
        const toolImageUrl = event.result?.details?.imageUrl || null;
        const durationMs = event.durationMs;
        send('tool_end', {
          id: event.id || 'default_id',
          status: toolDisplayStatus(event.name, event.result?.details, event.error),
          durationMs,
          duration: durationMs === undefined ? undefined : `took ${(durationMs / 1000).toFixed(1)}s`,
          imageUrl: toolImageUrl,
          result: typeof resultText === 'string'
            ? resultText.slice(0, 4000)
            : (resultText == null ? null : JSON.stringify(resultText).slice(0, 4000)),
          error: event.error ? String(event.error).slice(0, 2000) : null,
        });
        return;
      }
      if (event.type === 'compaction_start') {
        send('compaction_start', { reason: event.reason || 'threshold' });
        return;
      }
      if (event.type === 'compaction_end') {
        send('compaction_end', {
          reason: event.reason || 'threshold',
          aborted: Boolean(event.aborted),
          errorMessage: event.errorMessage || null,
        });
        const usage = session.getContextUsage?.();
        if (usage) send('context_usage', usage);
        return;
      }
      if (event.type === 'turn_end') {
        try {
          const msgs = Array.isArray(event.messages) ? event.messages : [];
          const last = [...msgs].reverse().find((m) => m?.role === 'assistant');
          const hasText = Array.isArray(last?.content)
            && last.content.some((block) => block?.type === 'text' && String(block.text || '').trim());
          if (last && last.stopReason === 'length' && !hasText) {
            send('error', {
              error: 'The model hit its context/output limit and returned no answer. Start a new chat or choose a model with a larger context window.',
            });
          }
        } catch (e) { /* never block the done event */ }
      }
    });

    heartbeat = setInterval(() => {
      sendRaw(': ping' + String.fromCharCode(10, 10), false);
    }, 15000);

    try {
      const promptOptions = images?.length
        ? { images: images.map((i) => ({ type: 'image', data: i.data, mimeType: i.mimeType })) }
        : undefined;
      await session.prompt(prompt, promptOptions);
    } finally {
      if (heartbeat) clearInterval(heartbeat);
      delete entry.liveThinking;
      unsubscribe();
    }

  } catch (error) {
    failed = true;
    console.error("Agent runtime error:", error);
    send('error', { error: error.message });
  } finally {
    if (heartbeat) clearInterval(heartbeat);
    if (uiStreams.get(sid) === uiStream) uiStreams.delete(sid);
    try {
      const usage = sessions.get(sid)?.session?.getContextUsage?.();
      if (usage) send('context_usage', usage);
    } catch (e) { /* usage is advisory */ }
    for (const [id, pending] of [...pendingUi]) {
      if (pending.sessionId === sid) pending.finish(undefined, 'aborted');
      uiStream.pendingIds.delete(id);
    }
    activeTurns.delete(sid);
    send('done', {});
    turnManager.finish(turn, turn.status === 'aborted' ? 'aborted' : (failed ? 'failed' : 'completed'));
  }
  return { started: true, turnId: turn.id, failed };
}

app.post('/api/agent/chat', (req, res) => { void startTurn(req.body, res); });

app.get('/api/agent/turns/active', (req, res) => {
  const sid = String(req.query.sessionId || 'default');
  const turn = turnManager.activeForSession(sid);
  res.json(turn ? turnManager.snapshot(turn) : null);
});

app.get('/api/agent/turns/:turnId', (req, res) => {
  const turn = turnManager.get(req.params.turnId);
  if (!turn) return res.status(404).json({ error: 'Turn not found' });
  res.json({
    ...turnManager.snapshot(turn),
    events: turn.events.length, error: turn.error,
  });
});

app.get('/api/agent/turns/:turnId/events', (req, res) => {
  const turn = turnManager.get(req.params.turnId);
  if (!turn) return res.status(404).json({ error: 'Turn not found' });
  res.setHeader('Content-Type', 'text/event-stream');
  res.setHeader('Cache-Control', 'no-cache');
  res.setHeader('Connection', 'keep-alive');
  const fromSeq = Number(req.query.from_seq || req.headers['last-event-id'] || 0);
  turnManager.subscribe(turn, res, { fromSeq });
  if (turnManager.get(turn.id)?.status !== 'completed'
      && turnManager.get(turn.id)?.status !== 'failed'
      && turnManager.get(turn.id)?.status !== 'aborted') {
    for (const request of pendingUiRequestsForSession(turn.sessionId)) {
      try {
        res.write(`event: ui_request
data: ${JSON.stringify(request)}

`);
      } catch {
        break;
      }
    }
  }
});

app.post('/api/agent/turns/:turnId/abort', async (req, res) => {
  const turn = turnManager.get(req.params.turnId);
  if (!turn) return res.status(404).json({ error: 'Turn not found' });
  const entry = sessions.get(turn.sessionId);
  try {
    if (entry?.session) await entry.session.abort();
  } finally {
    turnManager.abort(turn, 'operator abort');
  }
  res.json({ status: 'aborted', turn_id: turn.id });
});

app.post('/api/agent/ui-response', (req, res) => {
  const body = { ...(req.body || {}) };
  if (!body.sessionId) body.sessionId = 'default';
  if (!body.channel) body.channel = 'web';
  const result = answerPendingUi(body.id, body);
  res.status(result.status).json(result.body);
});

app.post('/api/agent/stop-active', async (req, res) => {
  const sid = req.body?.sessionId || 'default';
  const turn = turnManager.activeForSession(sid);
  const entry = sessions.get(sid);
  if (turn && entry?.session) {
    try { await entry.session.abort(); } catch (e) { /* turn may already be ending */ }
    turnManager.abort(turn, 'operator stop');
  }
  let backend = null;
  let backendError = null;
  try {
    const response = await fetch(`${LAB_BACKEND_URL}/api/control/stop-active`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Auth-Token': AUTH_TOKEN },
      body: JSON.stringify({
        campaign_id: req.body?.campaignId || null,
        run_id: req.body?.runId || null,
        session_id: sid,
      }),
      signal: AbortSignal.timeout(15000),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) backendError = payload.detail || payload.error || `HTTP ${response.status}`;
    else backend = payload;
  } catch (error) {
    backendError = error?.message || String(error);
  }
  res.json({
    status: backendError ? 'partial' : 'stopped',
    turn_id: turn?.id || null,
    backend,
    error: backendError,
  });
});

app.post('/api/agent/abort', async (req, res) => {
  const { sessionId } = req.body || {};
  const sid = sessionId || 'default';
  const entry = sessions.get(sid);
  if (!entry?.session) return res.json({ status: 'no_session' });
  try {
    await entry.session.abort();
    const turn = turnManager.activeForSession(sid);
    if (turn) turnManager.abort(turn, 'operator abort');
    res.json({ status: 'aborted' });
  } catch (e) {
    res.json({ status: 'error', error: e?.message || String(e) });
  }
});

// A stray rejected promise (a background drain, a fire-and-forget fetch) is
// logged instead of ending the process: Node's default would stop the agent
// service between turns. Hardware safety lives in the backend, not here.
process.on('unhandledRejection', (reason) => {
  console.error('[Agent] Unhandled rejection (service keeps running):', reason?.stack || reason);
});

const { host: HOST, port } = bindAddress(ENDPOINTS.agent_url);
app.listen(port, HOST, () => {
  console.log(`Lab OS Agent SSE server started: http://${HOST}:${port}`);
  void eventConsumer.start();
});
