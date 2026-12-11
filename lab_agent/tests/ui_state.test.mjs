import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { UI_STATE_KEYS, checkUiValue, describeUiKeys } from '../../shared/ui_state.mjs';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const shared = JSON.parse(fs.readFileSync(path.join(root, '..', 'shared', 'ui_state.json'), 'utf-8'));

test('tool_control_ui takes its keys from the shared UI definition only', async () => {
  assert.deepEqual(UI_STATE_KEYS, shared.keys.map(entry => entry.key));
  const source = fs.readFileSync(path.join(root, '.pi/extensions/lab_os/tools/tool_control_ui.ts'), 'utf-8');
  assert.match(source, /shared\/ui_state\.mjs/);
  for (const key of UI_STATE_KEYS) {
    assert.ok(!source.includes(`'${key}'`), `tool_control_ui hard-codes ${key}`);
    assert.ok(describeUiKeys().includes(`'${key}'`));
  }
  const prompt = fs.readFileSync(path.join(root, 'agent_runtime', 'system_prompt.md'), 'utf-8');
  for (const key of UI_STATE_KEYS) assert.ok(!prompt.includes(key), `system prompt hard-codes ${key}`);
});

test('UI values are validated against the definition', () => {
  assert.equal(checkUiValue('isVideoCollapsed', true), '');
  assert.equal(checkUiValue('activeTab', 'laser'), '');
  assert.equal(checkUiValue('selectedCamera', ['cam1', 'cam6']), '');
  assert.match(checkUiValue('laser_is_on', true), /unsupported UI key/);
  assert.match(checkUiValue('activeTab', 'video'), /power, laser/);
  assert.match(checkUiValue('selectedCamera', 'cam1'), /array/);
  assert.match(checkUiValue('selectedCamera', ['cam9']), /array/);
  assert.match(checkUiValue('isVideoCollapsed', 'yes'), /true or false/);
  assert.match(checkUiValue('currentPlanId', ''), /needs a value/);
});
