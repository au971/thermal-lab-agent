/**
 * Pi Coding Agent adapter: the first implementation of the AgentRuntime
 * contract (see contract.js). Everything Pi-specific lives here.
 */
import crypto from 'crypto';
import path from 'path';
import {
  createAgentSession, ModelRuntime, SessionManager, DefaultResourceLoader,
  getAgentDir, VERSION,
} from "@earendil-works/pi-coding-agent";
import { TOOL_TIMING } from '../.pi/extensions/lab_os/utils/tool_timing.js';
import { toolCommand, toolDisplayStatus } from './display.js';
import { PI_EXTENSION_DIR, PI_SKILLS_DIR } from './paths.js';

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

function transcriptFromBranch(branch, { includeImages = true } = {}) {
  const messages = [];
  let selectedModel;
  const callModels = new Map();
  // Bind each timing to its call block; providers may reuse IDs in later messages.
  const calls = new Map();
  const durations = new Map();
  const toolResults = new Map();
  for (const entry of branch) {
    if (entry.type === 'message' && entry.message.role === 'assistant') {
      calls.clear();
      if (Array.isArray(entry.message.content)) {
        for (const block of entry.message.content) {
          if (block.type === 'toolCall') calls.set(block.id, block);
        }
      }
    } else if (entry.type === 'message' && entry.message.role === 'toolResult') {
      const block = calls.get(entry.message.toolCallId);
      if (block) toolResults.set(block, entry.message);
    } else if (entry.type === 'custom' && entry.customType === TOOL_TIMING && calls.has(entry.data?.toolCallId)) {
      durations.set(calls.get(entry.data.toolCallId), entry.data.durationMs);
    }
  }
  for (const entry of branch) {
    if (entry.type === 'model_change') selectedModel = entry.modelId;
    if (entry.type !== 'message') continue;
    const m = entry.message;
    if (m.role === 'toolResult' && m.details?.run_id
        && !['tool_runs', 'tool_campaign', 'tool_skill'].includes(m.toolName)) {
      messages.push({ role: 'ai', content: '', experimentRunId: m.details.run_id, modelLabel: callModels.get(m.toolCallId) });
    }
    if (!['user', 'assistant'].includes(m.role)) continue;
    const blocks = Array.isArray(m.content) ? m.content : [{ type: 'text', text: m.content }];
    const thinking = blocks.map(b => {
      if (b.type === 'thinking' || b.type === 'reasoning') return textValue(b.thinking ?? b.text ?? b);
      return '';
    }).filter(Boolean).join('\n');
    const images = m.role === 'user'
      ? blocks.filter(b => b.type === 'image' && b.data).map((b, imageIndex) => {
          const mimeType = b.mimeType || 'image/jpeg';
          const image = {
            mimeType,
            messageIndex: messages.length,
            imageIndex,
          };
          if (includeImages) image.dataUrl = `data:${mimeType};base64,${b.data}`;
          return image;
        })
      : [];
    const tools = [];
    let content = '';
    for (const b of blocks) {
      const text = b.type === 'text' ? textValue(b.text)
        : b.type === 'image' && m.role !== 'user' ? '[Image]' : '';
      if (text) content += (content ? '\n' : '') + text;
      if (b.type === 'toolCall') {
        const command = toolCommand(b.arguments ?? b.input ?? b.args);
        if (b.id) callModels.set(b.id, m.model || selectedModel);
        const result = toolResults.get(b);
        const resultText = result ? textValue(result.content).slice(0, 4000) : '';
        tools.push({
          id: b.id || `tool_${tools.length}`,
          name: b.name,
          command,
          contentOffset: content.length,
          status: result ? toolDisplayStatus(b.name, result.details, result.isError) : 'unknown',
          durationMs: durations.get(b),
          result: resultText || undefined,
          error: result?.isError ? resultText || 'Tool failed' : undefined,
          imageUrl: result?.details?.imageUrl || undefined,
        });
      }
    }
    if (content || thinking || tools.length || images.length) {
      const message = { role: m.role === 'assistant' ? 'ai' : 'user', content };
      if (m.role === 'assistant') message.modelLabel = m.model || selectedModel;
      if (thinking && m.role === 'assistant') message.thinking = thinking;
      if (images.length) message.images = images;
      if (tools.length) message.tools = tools;
      messages.push(message);
    }
  }
  return messages;
}

function makeSessionHandle(session) {
  // Normalize the runtime's native event stream into the contract vocabulary
  // (contract.js). Tool durations arrive as a separate custom timing entry
  // shortly before the tool end; they are folded into `tool_result`.
  function subscribe(handler) {
    const durations = new Map();
    let thinking = false;
    const closeThinking = () => {
      if (!thinking) return;
      thinking = false;
      handler({ type: 'thinking_end' });
    };
    return session.subscribe((event) => {
      if (event.type === 'entry_appended' && event.entry?.customType === TOOL_TIMING) {
        durations.set(event.entry.data?.toolCallId, event.entry.data?.durationMs);
        return;
      }
      if (event.type === 'compaction_start') {
        handler({ type: 'compaction_start', reason: event.reason || 'threshold' });
        return;
      }
      if (event.type === 'compaction_end') {
        handler({
          type: 'compaction_end', reason: event.reason || 'threshold',
          aborted: Boolean(event.aborted), errorMessage: event.errorMessage,
        });
        return;
      }
      if (event.type === 'message_start' && event.message?.role === 'assistant' && event.message.model) {
        handler({ type: 'model', model: event.message.model });
        return;
      }
      if (event.type === 'message_update') {
        const a = event.assistantMessageEvent;
        if (!a) return;
        if (a.type === 'thinking_start') {
          thinking = true;
          handler({ type: 'thinking_start' });
        } else if (a.type === 'thinking_delta') {
          thinking = true;
          const delta = textValue(a.delta) || textValue(a.partial);
          if (delta) handler({ type: 'thinking_delta', delta });
        } else if (a.type === 'thinking_end') {
          closeThinking();
        } else if (a.type === 'text_delta') {
          closeThinking();
          const delta = textValue(a.delta);
          if (delta) handler({ type: 'text_delta', delta });
        } else if (['text_start', 'toolcall_start'].includes(a.type)) {
          closeThinking();
        }
        return;
      }
      if (event.type === 'tool_execution_start') {
        closeThinking();
        handler({
          type: 'tool_call', id: event.toolCallId || 'default_id', name: event.toolName,
          args: event.args ?? event.toolArgs ?? event.input,
        });
        return;
      }
      if (event.type === 'tool_execution_end') {
        const durationMs = durations.get(event.toolCallId) ?? event.durationMs;
        durations.delete(event.toolCallId);
        handler({
          type: 'tool_result', id: event.toolCallId || 'default_id', name: event.toolName,
          result: event.result, durationMs,
          error: event.error || (event.isError && (textValue(event.result) || 'Tool failed')),
        });
        return;
      }
      if (event.type === 'agent_end') {
        closeThinking();
        handler({ type: 'turn_end', messages: event.messages });
        return;
      }
      if (event.type === 'message_end') {
        closeThinking();
      }
    });
  }
  return {
    prompt: (prompt, options) => session.prompt(prompt, options),
    subscribe,
    dispose: () => session.dispose(),
    abort: () => session.abort(),
    getLastAssistantText: () => session.getLastAssistantText(),
    sessionFile: () => session.sessionManager?.getSessionFile?.(),
    getContextUsage: () => session.getContextUsage?.(),
    compact: (customInstructions) => session.compact(customInstructions),
    setSessionName: (name) => session.setSessionName(name),
    async rewindLastUserMessage() {
      const branch = session.sessionManager.getBranch();
      for (let index = branch.length - 1; index >= 0; index -= 1) {
        const entry = branch[index];
        if (entry.type !== 'message' || entry.message?.role !== 'user') continue;
        const text = textValue(entry.message.content);
        if (!entry.parentId) return { text, rewound: false };
        await session.navigateTree(entry.parentId, { summarize: false });
        return { text, rewound: true };
      }
      return null;
    },
  };
}

export function createPiRuntime() {
  const agentDir = () => getAgentDir();

  return {
    name: 'pi',
    version: VERSION,
    webSessionDir(projectRoot) {
      return path.join(
        getAgentDir(), 'lab-os-web',
        crypto.createHash('sha256').update(projectRoot).digest('hex').slice(0, 16),
      );
    },
    async listSessions(projectRoot) {
      const webSessionDir = this.webSessionDir(projectRoot);
      const [web, cli] = await Promise.all([
        SessionManager.list(projectRoot, webSessionDir), SessionManager.list(projectRoot),
      ]);
      return [...web.map(info => ({ ...info, source: 'web' })), ...cli.map(info => ({ ...info, source: 'terminal' }))]
        .sort((a, b) => b.modified - a.modified);
    },
    transcript(sessionPath, options) {
      return transcriptFromBranch(SessionManager.open(sessionPath).getBranch(), options);
    },
    renameSession(sessionPath, name) {
      SessionManager.open(sessionPath).appendSessionInfo(name);
    },
    async createModelRuntime({ modelsPath }) {
      return ModelRuntime.create({ modelsPath });
    },
    async createLoader({ cwd, systemPromptOverride, noExtensions = false, noSkills = false }) {
      const loader = new DefaultResourceLoader({
        cwd, agentDir: getAgentDir(), noExtensions, noSkills,
        // The Lab OS extension and skills live in lab_agent/.pi, not under cwd.
        additionalExtensionPaths: noExtensions ? [] : [PI_EXTENSION_DIR],
        additionalSkillPaths: noSkills ? [] : [PI_SKILLS_DIR],
        noContextFiles: noExtensions, systemPromptOverride,
      });
      await loader.reload();
      return loader;
    },
    async createSession({
      cwd, sessionId, existingPath = null, dir = null, modelRuntime, model = null,
      excludeTools = [], noTools = null, resourceLoader, uiContext = null,
      mode = 'rpc', ephemeral = false,
    }) {
      const sessionManager = ephemeral
        ? SessionManager.inMemory()
        : (existingPath ? SessionManager.open(existingPath)
          : SessionManager.create(cwd, dir, { id: sessionId }));
      const { session } = await createAgentSession({
        cwd, sessionManager, modelRuntime, model,
        excludeTools, noTools, resourceLoader,
      });
      if (uiContext) {
        await session.bindExtensions({ uiContext, mode });
      }
      return makeSessionHandle(session);
    },
  };
}
