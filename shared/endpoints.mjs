/**
 * Lab OS service endpoints for Node (agent service, .pi tools, Vite config).
 *
 * One source of truth: shared/endpoints.json holds the defaults; a machine can
 * override backend_url / agent_url / frontend_url in lab_os/config.local.json;
 * LAB_BACKEND_URL / LAB_AGENT_URL / LAB_FRONTEND_URL win over both. Python
 * resolves the same keys in the same order (config.py `endpoints()`).
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const ROOT_DIR = path.resolve(here, '..');
const KEYS = { backend_url: 'LAB_BACKEND_URL', agent_url: 'LAB_AGENT_URL', frontend_url: 'LAB_FRONTEND_URL' };

function readJson(file) {
  try {
    const value = JSON.parse(fs.readFileSync(file, 'utf-8'));
    return value && typeof value === 'object' ? value : {};
  } catch {
    return {};
  }
}

const trim = (url) => String(url).replace(/\/+$/, '');

/** rootDir is the repository root: shared/endpoints.json and lab_os/config.local.json. */
export function resolveEndpoints({ env = process.env, rootDir = ROOT_DIR } = {}) {
  const defaults = readJson(path.join(rootDir, 'shared', 'endpoints.json'));
  const local = readJson(path.join(rootDir, 'lab_os', 'config.local.json'));
  const out = {};
  for (const [key, envName] of Object.entries(KEYS)) {
    const value = env[envName] || local[key] || defaults[key];
    if (!value) throw new Error(`Missing endpoint ${key} in shared/endpoints.json`);
    out[key] = trim(value);
  }
  return out;
}

/** Host and port to listen on for a service URL (LAB_OS_HOST overrides the host). */
export function bindAddress(url, env = process.env) {
  const parsed = new URL(url);
  const port = Number(parsed.port || (parsed.protocol === 'https:' ? 443 : 80));
  return { host: env.LAB_OS_HOST || parsed.hostname.replace(/^\[|\]$/g, ''), port };
}

/** CORS origins: frontend + backend, with localhost/127.0.0.1 aliases. */
export function corsOrigins(endpoints, env = process.env) {
  if (env.LAB_OS_CORS_ORIGINS) {
    const raw = env.LAB_OS_CORS_ORIGINS.trim();
    return raw === '*' ? '*' : raw.split(',').map(s => s.trim()).filter(Boolean);
  }
  const origins = new Set();
  for (const url of [endpoints.frontend_url, endpoints.backend_url]) {
    const parsed = new URL(url);
    origins.add(parsed.origin);
    for (const alias of ['localhost', '127.0.0.1']) {
      if (['localhost', '127.0.0.1'].includes(parsed.hostname)) {
        const copy = new URL(parsed.origin);
        copy.hostname = alias;
        origins.add(copy.origin);
      }
    }
  }
  return [...origins];
}

export const ENDPOINTS = resolveEndpoints();
