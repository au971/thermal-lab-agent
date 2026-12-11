import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { afterEach, expect, it, vi } from 'vitest'
import ActivityPanel from './components/ActivityPanel.vue'
import ChatPanel from './components/ChatPanel.vue'
import DevicesPanel from './components/DevicesPanel.vue'
import SidebarPanel from './components/SidebarPanel.vue'

// Every request resolves empty: this checks that App's setup and template
// wiring are intact (every name the template and hooks use is defined), not
// any feature's behaviour.
vi.mock('axios', () => {
  const reply = () => Promise.resolve({ data: {} })
  const client: any = { get: vi.fn(reply), post: vi.fn(reply), put: vi.fn(reply), delete: vi.fn(reply), patch: vi.fn(reply) }
  client.create = () => client
  client.isCancel = () => false
  client.interceptors = { request: { use() {} }, response: { use() {} } }
  return { default: client, ...client }
})

class FakeEventSource {
  onmessage: unknown = null
  onerror: unknown = null
  onopen: unknown = null
  addEventListener() {}
  removeEventListener() {}
  close() {}
}

afterEach(() => vi.unstubAllGlobals())

it('mounts with every template binding and hook defined', async () => {
  vi.stubGlobal('EventSource', FakeEventSource)
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response('{}', { status: 200 }))))
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  const store = new Map<string, string>()
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => { store.set(key, String(value)) },
    removeItem: (key: string) => { store.delete(key) },
    clear: () => store.clear(),
  })
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
  const error = vi.spyOn(console, 'error').mockImplementation(() => {})

  const { default: App } = await import('./App.vue')
  // Real layout, stubbed feature panels: every prop expression App passes is evaluated.
  const stubs = Object.fromEntries(['ChatPanel', 'SidebarPanel', 'ActivityPanel', 'DevicesPanel', 'AppDialogs',
    'VideoMatrixPanel', 'ChartPanel', 'BatchMonitor', 'ExperimentToolbar', 'ExperimentRunPanel'].map(name => [name, true]))
  const page = mount(App, { global: { plugins: [ElementPlus], stubs } })
  await flushPromises()

  const vueWarnings = warn.mock.calls.map(call => String(call[0])).filter(text => text.startsWith('[Vue warn]'))
  expect(vueWarnings.filter(text => /not defined|undefined|Unhandled error/.test(text))).toEqual([])
  expect(error.mock.calls.map(call => String(call[0])).filter(text => /ReferenceError|TypeError: .* is not a function/.test(text))).toEqual([])
  for (const component of [ChatPanel, SidebarPanel, ActivityPanel, DevicesPanel]) {
    expect(page.findComponent(component).exists()).toBe(true)
  }
  page.unmount()
})
