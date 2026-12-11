import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import AgentInbox from './AgentInbox.vue'
import {
  dismissAgentEvent, INBOX_CHANGED_EVENT, listInboxEvents, routeAgentEvent,
} from '../api/agentEvents'

vi.mock('../api/agentEvents', async importOriginal => ({
  ...(await importOriginal<typeof import('../api/agentEvents')>()),
  listInboxEvents: vi.fn(), routeAgentEvent: vi.fn(), dismissAgentEvent: vi.fn(),
}))

const trip = {
  id: 7, kind: 'safety_trip', session_id: null, status: 'inbox', handled: false,
  created_at: '2026-12-09T10:00:00+00:00', payload: { cam_id: 'cam2', temp_c: 101.2, limit_c: 100 },
}
const offline = {
  id: 8, kind: 'device_offline', session_id: null, status: 'inbox', handled: false,
  created_at: '2026-12-09T10:01:00+00:00', payload: { device_id: 'mp711057' },
}

afterEach(() => vi.clearAllMocks())

it('stays hidden while the inbox is empty and refreshes on the bridge event', async () => {
  vi.mocked(listInboxEvents).mockResolvedValueOnce({ data: { events: [] } } as never)
  const inbox = mount(AgentInbox, { props: { currentSessionId: 'web-1' } })
  try {
    await flushPromises()
    expect(inbox.find('.inbox-trigger').exists()).toBe(false)
    vi.mocked(listInboxEvents).mockResolvedValueOnce({ data: { events: [trip] } } as never)
    window.dispatchEvent(new Event(INBOX_CHANGED_EVENT))
    await flushPromises()
    expect(inbox.get('.inbox-count').text()).toBe('1')
  } finally {
    inbox.unmount()
  }
})

it('sends an event to the current chat or dismisses it', async () => {
  vi.mocked(listInboxEvents).mockResolvedValue({ data: { events: [trip, offline] } } as never)
  vi.mocked(routeAgentEvent).mockResolvedValue({ data: {} } as never)
  vi.mocked(dismissAgentEvent).mockResolvedValue({ data: {} } as never)
  const inbox = mount(AgentInbox, { props: { currentSessionId: 'web-1' } })
  try {
    await flushPromises()
    await inbox.get('.inbox-trigger').trigger('click')
    const items = inbox.findAll('.inbox-item')
    expect(items[0].text()).toContain('Safety trip')
    expect(items[0].text()).toContain('cam2 read 101.2 °C (limit 100 °C)')
    expect(items[1].text()).toContain('Device offline')
    await items[0].get('.route').trigger('click')
    await flushPromises()
    expect(routeAgentEvent).toHaveBeenCalledWith(7, 'web-1')
    await inbox.get('.inbox-item .dismiss').trigger('click')
    await flushPromises()
    expect(dismissAgentEvent).toHaveBeenCalledWith(8)
    expect(inbox.find('.inbox-trigger').exists()).toBe(false)
  } finally {
    inbox.unmount()
  }
})

it('cannot route without an open chat and shows a failed request', async () => {
  vi.mocked(listInboxEvents).mockResolvedValue({ data: { events: [offline] } } as never)
  vi.mocked(dismissAgentEvent).mockRejectedValueOnce({ response: { data: { detail: 'Agent event 8 is acked.' } } })
  const inbox = mount(AgentInbox, { props: {} })
  try {
    await flushPromises()
    await inbox.get('.inbox-trigger').trigger('click')
    expect(inbox.get('.route').attributes('disabled')).toBeDefined()
    await inbox.get('.dismiss').trigger('click')
    await flushPromises()
    expect(inbox.get('[role="alert"]').text()).toBe('Agent event 8 is acked.')
    expect(inbox.findAll('.inbox-item')).toHaveLength(1)
  } finally {
    inbox.unmount()
  }
})
