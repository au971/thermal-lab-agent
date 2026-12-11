/**
 * The agent-settable web UI state, read from shared/ui_state.json (the single
 * definition also used by the MCP server and the frontend uiRegistry).
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));

export const UI_STATE = JSON.parse(fs.readFileSync(path.join(here, 'ui_state.json'), 'utf-8'));
export const UI_STATE_KEYS = UI_STATE.keys.map(entry => entry.key);

/** One line per key, used as the tool parameter description. */
export function describeUiKeys() {
  return UI_STATE.keys.map(entry => {
    const values = entry.values ? ` one of ${entry.values.map(v => `'${v}'`).join(' / ')}`
      : entry.items ? ` array of ${entry.items.map(v => `'${v}'`).join(', ')}` : ` ${entry.type}`;
    return `'${entry.key}' (${values.trim()}): ${entry.description}`;
  }).join('; ');
}

/** Returns an error message, or '' when the key/value pair is valid. */
export function checkUiValue(key, value) {
  const entry = UI_STATE.keys.find(item => item.key === key);
  if (!entry) return `unsupported UI key '${key}' (allowed: ${UI_STATE_KEYS.join(', ')})`;
  if (entry.type === 'boolean' && typeof value !== 'boolean' && value !== 'true' && value !== 'false') {
    return `'${key}' needs true or false`;
  }
  if (entry.values && !entry.values.includes(String(value))) {
    return `'${key}' must be one of ${entry.values.join(', ')}`;
  }
  if (entry.type === 'array') {
    const list = Array.isArray(value) ? value : null;
    if (!list || (entry.items && list.some(item => !entry.items.includes(String(item))))) {
      return `'${key}' needs an array of ${(entry.items || []).join(', ')}`;
    }
  }
  if (entry.type === 'string' && (value === null || value === undefined || value === '')) {
    return `'${key}' needs a value`;
  }
  return '';
}
