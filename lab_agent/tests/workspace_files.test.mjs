import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

import {
  MANIFEST_NAME, deleteSessionFiles, recordCreatedFile, sessionFiles, trackedPath,
} from '../agent_runtime/workspace_files.js';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const temp = await mkdtemp(path.join(tmpdir(), 'lab-workspace-files-'));
after(async () => { await rm(temp, { recursive: true, force: true }); });

let counter = 0;
function workspace() {
  const ws = path.join(temp, `ws${counter += 1}`);
  for (const dir of ['scripts/results', 'exports', 'drafts', 'plans', 'logs']) {
    fs.mkdirSync(path.join(ws, dir), { recursive: true });
  }
  return ws;
}

function put(ws, rel, text = 'x') {
  const file = path.join(ws, ...rel.split('/'));
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, text);
  return file;
}

const exists = (ws, rel) => fs.existsSync(path.join(ws, ...rel.split('/')));

test('only tracked folders inside the workspace count', () => {
  const ws = workspace();
  assert.equal(trackedPath(ws, path.join(ws, 'exports', 'a.png')), 'exports/a.png');
  assert.equal(trackedPath(ws, 'scripts/results/r.json'), 'scripts/results/r.json');
  assert.equal(trackedPath(ws, 'plans/p.json'), null);
  assert.equal(trackedPath(ws, 'logs/x.log'), null);
  assert.equal(trackedPath(ws, 'exports'), null);
  assert.equal(trackedPath(ws, '../outside.txt'), null);
  assert.equal(trackedPath(ws, 'exports/../plans/p.json'), null);
});

test('a new file is recorded, an existing file and an empty session are not', () => {
  const ws = workspace();
  put(ws, 'scripts/old.py');
  assert.equal(recordCreatedFile(ws, 's1', path.join(ws, 'scripts', 'new.py')), 'scripts/new.py');
  assert.equal(recordCreatedFile(ws, 's1', path.join(ws, 'scripts', 'old.py')), null);
  assert.equal(recordCreatedFile(ws, '', path.join(ws, 'exports', 'a.png')), null);
  assert.equal(recordCreatedFile(ws, 's1', path.join(ws, 'plans', 'p.json')), null);
  assert.deepEqual(sessionFiles(ws, 's1'), ['scripts/new.py']);
});

test('deleting a session deletes only the files it created', () => {
  const ws = workspace();
  recordCreatedFile(ws, 's1', path.join(ws, 'scripts', 'fit.py'));
  recordCreatedFile(ws, 's1', path.join(ws, 'exports', 'plot.png'));
  recordCreatedFile(ws, 's2', path.join(ws, 'exports', 'other.png'));
  put(ws, 'scripts/fit.py');
  put(ws, 'exports/plot.png');
  put(ws, 'exports/other.png');
  put(ws, 'exports/untracked.zip');

  assert.deepEqual(deleteSessionFiles(ws, 's1').sort(), ['exports/plot.png', 'scripts/fit.py']);
  assert.equal(exists(ws, 'scripts/fit.py'), false);
  assert.equal(exists(ws, 'exports/plot.png'), false);
  assert.equal(exists(ws, 'exports/other.png'), true);
  assert.equal(exists(ws, 'exports/untracked.zip'), true);
  assert.deepEqual(sessionFiles(ws, 's1'), []);
  assert.deepEqual(sessionFiles(ws, 's2'), ['exports/other.png']);
  assert.deepEqual(deleteSessionFiles(ws, 's1'), []);
});

test('manifest lines outside the tracked folders or shared with another session are not deleted', () => {
  const ws = workspace();
  put(ws, 'plans/p.json');
  put(ws, 'exports/shared.csv');
  const outside = put(temp, 'outside.txt');
  const lines = [
    { session_id: 's1', path: 'plans/p.json' },
    { session_id: 's1', path: '../outside.txt' },
    { session_id: 's1', path: 'exports/shared.csv' },
    { session_id: 's2', path: 'exports/shared.csv' },
  ].map(entry => JSON.stringify({ ...entry, source: 'test', ts: '' })).join('\n');
  fs.writeFileSync(path.join(ws, MANIFEST_NAME), lines + '\n{torn');

  assert.deepEqual(deleteSessionFiles(ws, 's1'), []);
  assert.equal(exists(ws, 'plans/p.json'), true);
  assert.equal(fs.existsSync(outside), true);
  assert.equal(exists(ws, 'exports/shared.csv'), true);
});

test('the write tool records files it creates under the session id', async () => {
  const require = createRequire(import.meta.url);
  const { createJiti } = require(path.join(
    root, 'node_modules', '@earendil-works', 'pi-coding-agent', 'node_modules', 'jiti'));
  const jiti = createJiti(path.join(root, 'server.js'), { interopDefault: true });
  const { registerPermissions } = jiti(path.join(root, '.pi', 'extensions', 'lab_os', 'permissions.ts'));
  let handler;
  registerPermissions({ on(name, fn) { if (name === 'tool_call') handler = fn; } });

  const cwd = path.join(temp, `cwd${counter += 1}`);
  const ws = path.join(cwd, 'agent_workspace');
  put(ws, 'scripts/existing.py');
  const ctx = { cwd, sessionManager: { getSessionId: () => 'web-9' } };

  assert.equal(await handler({ toolName: 'write', input: { path: 'agent_workspace/exports/a.png' } }, ctx), undefined);
  assert.equal(await handler({ toolName: 'write', input: { path: 'agent_workspace/scripts/existing.py' } }, ctx), undefined);
  assert.equal(await handler({ toolName: 'edit', input: { path: 'agent_workspace/scripts/new_by_edit.py' } }, ctx), undefined);
  assert.deepEqual(sessionFiles(ws, 'web-9'), ['exports/a.png']);
});
