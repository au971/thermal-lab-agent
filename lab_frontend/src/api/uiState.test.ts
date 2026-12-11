import { reactive, ref } from 'vue'
import { expect, it } from 'vitest'
import { resolve } from 'node:path'
import { readFileSync } from 'node:fs'
import { UI_STATE_KEY_NAMES } from './uiState'
import { buildUiRegistry } from '../composables/useAgentBridge'

const shared = JSON.parse(readFileSync(resolve(__dirname, '../../../shared/ui_state.json'), 'utf-8'))

it('the frontend keys are exactly the shared definition', () => {
  expect(UI_STATE_KEY_NAMES).toEqual(shared.keys.map((entry: { key: string }) => entry.key))
})

it('the uiRegistry holds a target for every defined key and nothing else', () => {
  const ctx = {
    isVideoCollapsed: ref(false), activeTab: ref('power'), currentPlanId: ref(''),
    selectedCamera: ref(['cam1']), powerForm: reactive({ channel: 'CH1', deviceId: 'mp711057' }),
    laserForm: reactive({ deviceId: 'hlm3380' }), runStream: reactive({ cam1: true }),
    mp711057State: reactive({}),
  }
  const registry = buildUiRegistry(ctx)
  expect(Object.keys(registry).sort()).toEqual(
    ['activeTab', 'currentPlanId', 'isVideoCollapsed', 'laserForm', 'powerForm', 'selectedCamera'])
  for (const key of UI_STATE_KEY_NAMES) {
    const [root, prop] = key.split('.')
    expect(registry[root]).toBeDefined()
    if (prop) expect(prop in registry[root]).toBe(true)
  }
})
