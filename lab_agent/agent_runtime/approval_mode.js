/**
 * Per-session approval mode, shared by the server (ESM) and the extension
 * permission layer (loaded by jiti). The registry lives on globalThis so both
 * module instances see the same state.
 *
 *   ask  -> approval-gated actions show the confirmation card and wait
 *   auto -> approval-gated actions answer immediately; backend safety envelope
 *           and the permission layer still apply
 */

export const APPROVAL_MODES = new Set(['auto', 'ask']);

const REGISTRY_KEY = Symbol.for('lab_os.approval_modes');

function registry() {
  if (!globalThis[REGISTRY_KEY]) globalThis[REGISTRY_KEY] = new Map();
  return globalThis[REGISTRY_KEY];
}

export function normalizeApprovalMode(value, fallback = 'ask') {
  const mode = String(value || '').trim().toLowerCase();
  return APPROVAL_MODES.has(mode) ? mode : fallback;
}

export function setApprovalMode(sessionId, value) {
  const id = String(sessionId || '');
  const mode = normalizeApprovalMode(value);
  registry().set(id, mode);
  return mode;
}

export function getApprovalMode(sessionId, fallback = 'ask') {
  const mode = registry().get(String(sessionId || ''));
  return APPROVAL_MODES.has(mode) ? mode : fallback;
}

export function clearApprovalMode(sessionId) {
  registry().delete(String(sessionId || ''));
}
