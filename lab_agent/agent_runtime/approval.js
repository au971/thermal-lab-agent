/**
 * Approval gateway: permission modes and approver channels.
 *
 * The harness owns the policy. The web UI is one approver, not the mechanism:
 *   auto  -> policy answers immediately (workspace actions and the ctx.ui
 *            prompts tools use for experiment starts; the backend safety
 *            envelope and run budget still apply)
 *   ask   -> wait for any registered interactive approver (currently web)
 *
 * Auto mode answers only approval cards, and only structurally: a select card
 * must carry `choices: [{label, value}]` and the policy picks the choice whose
 * value is 'approve'. A select without an approve choice is cancelled; option
 * wording is never interpreted. Cards marked `kind: 'question'` ask the user
 * for information rather than permission and always wait for a human.
 *
 * In ask mode the request is registered in the pending map even when no SSE
 * stream is attached. Any attached client (web, CLI, MCP) can answer it later;
 * if nobody answers before the timeout it resolves to the method's cancel value
 * and is traced with channel "timeout". This keeps headless runs from silently
 * approving while allowing an approver to attach after the web client closes.
 *
 * The gateway is deliberately runtime-independent; the SSE stream is only a
 * notification channel, not the source of truth.
 */

export { APPROVAL_MODES, normalizeApprovalMode } from './approval_mode.js';

export function cancelValueFor(method) {
  if (method === 'confirm') return false;
  if (method === 'input') return '';
  return undefined;
}

export function policyAnswer(method, fields = {}) {
  if (method === 'confirm') return true;
  if (method === 'select') {
    const choices = Array.isArray(fields.choices) ? fields.choices : [];
    const approve = choices.find(choice => choice && choice.value === 'approve');
    const options = Array.isArray(fields.options) ? fields.options.map(String) : [];
    if (!approve || !options.includes(String(approve.label))) return cancelValueFor(method);
    return String(approve.label);
  }
  return cancelValueFor(method);
}

/** True when auto mode may answer this card instead of a human. */
export function policyAnswers(method, fields = {}) {
  return fields.kind !== 'question' && (method === 'confirm' || method === 'select' || method === 'input');
}

// `audit(sessionId, record)` keeps who asked and who answered each card
// (server.js appends it to agent_workspace/logs/approvals.log).
export function createApprovalGateway({ audit = null, defaultTimeoutMs = 300000 } = {}) {
  return {
    request({ requestId, sessionId, method, fields = {}, mode = 'ask', stream = null,
              pendingUi, signal, timeout, turnId = null }) {
      const cancelValue = cancelValueFor(method);
      const id = requestId;
      const trace = (channel, value) => {
        if (!audit) return;
        audit(sessionId, {
          event: 'approval_response', request_id: id, method, value, channel,
        });
      };
      if (audit) {
        audit(sessionId, {
          event: 'approval_request', request_id: id, method, mode,
          title: fields.title, message: fields.message, options: fields.options,
          ...(fields.choices ? { choices: fields.choices } : {}),
          ...(fields.kind ? { kind: fields.kind } : {}),
        });
      }

      if (method === 'notify') return Promise.resolve(undefined);

      // Auto mode answers approval cards without a human. Questions (kind
      // 'question') still go to the user; the backend safety envelope and the
      // permission layer apply either way.
      if (mode === 'auto' && policyAnswers(method, fields)) {
        const answer = policyAnswer(method, fields);
        trace('policy', answer);
        return Promise.resolve(answer);
      }

      if (signal?.aborted) {
        trace('aborted', cancelValue);
        return Promise.resolve(cancelValue);
      }

      // Register the request even without an SSE stream. A CLI/MCP approver can
      // attach and answer it; nobody answering ends in a cancel, never approval.
      return new Promise((resolve) => {
        let timer;
        const finish = (value = cancelValue, channel = 'web') => {
          pendingUi.delete(id);
          stream?.pendingIds?.delete(id);
          clearTimeout(timer);
          signal?.removeEventListener('abort', cancel);
          trace(channel, value);
          if (stream) {
            try {
              stream.response.write(`event: ui_resolved\ndata: ${JSON.stringify({
                id, channel,
              })}\n\n`);
            } catch { /* client already detached */ }
          }
          resolve(value);
        };
        const cancel = () => finish(cancelValue, 'aborted');
        const expire = () => finish(cancelValue, 'timeout');
        const createdAt = new Date().toISOString();
        pendingUi.set(id, {
          sessionId, turnId, method, fields, createdAt, finish,
        });
        if (stream) {
          stream.pendingIds.add(id);
          stream.response.write(`event: ui_request\ndata: ${JSON.stringify({
            id, method, ...fields, turn_id: turnId, created_at: createdAt,
          })}\n\n`);
        }
        signal?.addEventListener('abort', cancel, { once: true });
        const timeoutMs = Number.isFinite(timeout) ? timeout : defaultTimeoutMs;
        if (Number.isFinite(timeoutMs) && timeoutMs >= 0) {
          timer = setTimeout(expire, timeoutMs);
        }
      });
    },
  };
}
