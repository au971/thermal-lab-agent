import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, mkdir, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';

import { bindAddress, corsOrigins, resolveEndpoints } from '../endpoints.mjs';

async function fixture(t, local) {
  const dir = await mkdtemp(path.join(tmpdir(), 'lab-endpoints-'));
  t.after(() => rm(dir, { recursive: true, force: true }));
  await mkdir(path.join(dir, 'shared'));
  await writeFile(path.join(dir, 'shared', 'endpoints.json'), JSON.stringify({
    backend_url: 'http://127.0.0.1:8000/', agent_url: 'http://127.0.0.1:3000', frontend_url: 'http://localhost:5173',
  }));
  if (local) {
    await mkdir(path.join(dir, 'lab_os'));
    await writeFile(path.join(dir, 'lab_os', 'config.local.json'), JSON.stringify(local));
  }
  return dir;
}

test('defaults come from shared/endpoints.json, trailing slashes trimmed', async t => {
  const rootDir = await fixture(t);
  assert.deepEqual(resolveEndpoints({ env: {}, rootDir }), {
    backend_url: 'http://127.0.0.1:8000', agent_url: 'http://127.0.0.1:3000', frontend_url: 'http://localhost:5173',
  });
});

test('config.local.json overrides the shared file and env overrides both', async t => {
  const rootDir = await fixture(t, { agent_url: 'http://127.0.0.1:3100', vlm_api_key: 'ignored' });
  assert.equal(resolveEndpoints({ env: {}, rootDir }).agent_url, 'http://127.0.0.1:3100');
  const env = { LAB_AGENT_URL: 'http://127.0.0.1:3200', LAB_BACKEND_URL: 'http://127.0.0.1:8100' };
  const resolved = resolveEndpoints({ env, rootDir });
  assert.equal(resolved.agent_url, 'http://127.0.0.1:3200');
  assert.equal(resolved.backend_url, 'http://127.0.0.1:8100');
});

test('the agent listens on its URL; LAB_OS_HOST overrides only the host', () => {
  assert.deepEqual(bindAddress('http://127.0.0.1:3000', {}), { host: '127.0.0.1', port: 3000 });
  assert.deepEqual(bindAddress('http://127.0.0.1:3000', { LAB_OS_HOST: '0.0.0.0' }), { host: '0.0.0.0', port: 3000 });
});

test('CORS covers frontend and backend with loopback aliases unless overridden', () => {
  const endpoints = { frontend_url: 'http://localhost:5173', backend_url: 'http://127.0.0.1:8000' };
  assert.deepEqual(new Set(corsOrigins(endpoints, {})), new Set([
    'http://localhost:5173', 'http://127.0.0.1:5173', 'http://127.0.0.1:8000', 'http://localhost:8000',
  ]));
  assert.equal(corsOrigins(endpoints, { LAB_OS_CORS_ORIGINS: '*' }), '*');
  assert.deepEqual(corsOrigins(endpoints, { LAB_OS_CORS_ORIGINS: 'http://a, http://b' }), ['http://a', 'http://b']);
});
