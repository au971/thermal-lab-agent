import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const require = createRequire(import.meta.url);
const jitiPath = path.join(
  root, 'node_modules', '@earendil-works', 'pi-coding-agent', 'node_modules', 'jiti',
);
const { createJiti } = require(jitiPath);
const jiti = createJiti(path.join(root, 'server.js'), { interopDefault: true });
const { registerPermissions } = jiti(
  path.join(root, '.pi', 'extensions', 'lab_os', 'permissions.ts'),
);

const cwd = await mkdtemp(path.join(tmpdir(), 'lab-permissions-'));
let handler;
registerPermissions({
  on(name, fn) {
    if (name === 'tool_call') handler = fn;
  },
});

function gate(toolName, input) {
  return handler({ toolName, input }, { cwd });
}

function blocked(result) {
  return Boolean(result && result.block === true && result.reason);
}

after(async () => {
  await rm(cwd, { recursive: true, force: true });
});

test('write/edit are allowed only under agent_workspace', async () => {
  assert.equal(await gate('write', { path: 'agent_workspace/drafts/acme.json' }), undefined);
  assert.equal(await gate('edit', { path: 'agent_workspace/scripts/check.py' }), undefined);
  assert.equal(blocked(await gate('write', { path: 'core/power_supply.py' })), true);
  assert.equal(blocked(await gate('write', { path: '.pi/model-config.json' })), true);
  assert.equal(blocked(await gate('edit', { path: '../outside.py' })), true);
});

test('read blocks credential and config files but allows source', async () => {
  for (const file of [
    '.pi/auth-token.json',
    '.pi/model-config.json',
    'config.local.json',
    '.env',
  ]) {
    const result = await gate('read', { path: file });
    assert.equal(blocked(result), true, file);
    assert.match(result.reason, /credentials|config/i);
  }
  assert.equal(await gate('read', { path: 'core/power_supply.py' }), undefined);
  assert.equal(await gate('read', { path: 'agent_workspace/logs/permissions.log' }), undefined);
});

test('bash keeps only the service, git and credential rules', async () => {
  const commands = [
    'cat .pi/auth-token.json',
    'type config.local.json',
    'python -c "print(open(\'.env\').read())"',
    'python main.py',
    '.venv/Scripts/python.exe main.py',
    'node server.js',
    'npm start',
    'npm run dev',
    'uvicorn main:app --reload',
    'taskkill /PID 123',
    'Stop-Process -Name node',
    'kill -9 4321',
    'git push origin main',
    'git reset --hard HEAD',
    'git clean -fdx',
  ];
  for (const command of commands) {
    const result = await gate('bash', { command });
    assert.equal(blocked(result), true, command);
  }
  const secret = await gate('bash', { command: 'cat .pi/auth-token.json' });
  assert.match(secret.reason, /auth-token/);
});

test('bash allows network, installs, containers, data and subprocesses', async () => {
  for (const command of [
    'pip install requests',
    'npm install lodash',
    'curl http://127.0.0.1:8000/api/power/status',
    'wget https://example.com/manual.pdf -O agent_workspace/imports/manual.pdf',
    `python -c "import requests; requests.get('http://127.0.0.1:8000/api/leases')"`,
    'docker ps',
    'powershell -c "Get-Date"',
    'rm -rf collected_data/plan_1',
    '.venv/Scripts/python.exe -c "import os; print(os.environ.get(\'PATH\'))"',
    'python agent_workspace/scripts/check.py',
    'git status && git log --oneline -5',
    'git reset HEAD agent_workspace/x',
  ]) {
    assert.equal(await gate('bash', { command }), undefined, command);
  }
});

test('bash may not write into runtime source', async () => {
  for (const command of [
    'echo hi > core/power_supply.py',
    'echo hi >> lab_os/automation/controller.py',
    'echo hi > automation/foo.py 2>/dev/null',
    'cat patch.txt | tee api/routes_power.py',
    'cp agent_workspace/drafts/x.py services/x.py',
    'mv agent_workspace/x.ts .pi/extensions/lab_os/tools/x.ts',
    'rm devices/dc_runtime.py',
    'sed -i "s/a/b/" server.js',
    'git checkout -- core/video.py',
    'Set-Content main.py "x"',
  ]) {
    const result = await gate('bash', { command });
    assert.equal(blocked(result), true, command);
    assert.match(result.reason, /runtime source/);
  }
});

test('bash reads of runtime source and copies out of it stay allowed', async () => {
  for (const command of [
    'ls lab_os/automation/lab_sdk/ 2>/dev/null || ls automation/lab_sdk/; grep -rn "def read" automation/lab_sdk/',
    'grep -r "localhost:8000" core 2>&1 | head',
    'cat core/power_supply.py > agent_workspace/drafts/power.py',
    'cp core/power_supply.py agent_workspace/drafts/',
    'sed -n 1,40p server.js',
    'echo hi > agent_workspace/scripts/main.py',
  ]) {
    assert.equal(await gate('bash', { command }), undefined, command);
  }
});

test('plan mode is gone: approval mode no longer changes the gate', async () => {
  const result = await handler(
    { toolName: 'tool_write_power_params', input: { voltage: 1 } },
    { cwd, sessionManager: { getSessionId: () => 'any-session' } },
  );
  assert.equal(result, undefined);
  assert.equal(await gate('write', { path: 'agent_workspace/drafts/a.md' }), undefined);
});
