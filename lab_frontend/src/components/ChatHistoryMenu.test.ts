import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { expect, it, vi } from 'vitest'
import ChatHistoryMenu from './ChatHistoryMenu.vue'
import {
  listChatSessions, deleteChatSession, exportChatSession, renameChatSession,
} from '../api/agent'

vi.mock('../api/agent', () => ({
  listChatSessions: vi.fn(), deleteChatSession: vi.fn(), exportChatSession: vi.fn(),
  renameChatSession: vi.fn(),
}))

it('retains the selected conversation when file deletion fails, and allows a retry', async () => {
  const item = { id: 'test-id', title: 'Copper plate', source: 'web', modified: new Date(2026, 1, 3, 1, 6).toISOString() }
  vi.mocked(listChatSessions).mockResolvedValue({ data: [item] } as never)
  vi.mocked(deleteChatSession).mockRejectedValueOnce({ response: { status: 500, data: { error: 'File is locked' } } })
  const menu = mount(ChatHistoryMenu, { props: { currentId: item.id }, global: { plugins: [ElementPlus] } })
  try {
    await menu.get('.toolbar-btn').trigger('click')
    await flushPromises()
    expect(menu.get('time').text()).toBe('2026-02-03 01:06')
    await menu.get('.trash').trigger('click')
    expect(deleteChatSession).not.toHaveBeenCalled()
    await menu.get('.danger').trigger('click')
    await flushPromises()
    expect(menu.get('[role="alert"]').text()).toBe('File is locked')
    expect(menu.get('[aria-current="true"]').text()).toContain(item.title)
    expect(menu.emitted('deleted')).toBeUndefined()
    vi.mocked(deleteChatSession).mockResolvedValueOnce({ status: 204 } as never)
    vi.mocked(listChatSessions).mockResolvedValueOnce({ data: [] } as never)
    await menu.get('.trash').trigger('click')
    await menu.get('.danger').trigger('click')
    await flushPromises()
    expect(menu.emitted('deleted')).toEqual([[item.id]])
    expect(menu.text()).toContain('No saved conversations')
  } finally {
    menu.unmount()
  }
})

it('filters conversations and renames a web session inline', async () => {
  const items = [
    { id: 'one', title: 'Copper plate', source: 'web', modified: new Date(2026, 1, 3, 1, 6).toISOString() },
    { id: 'two', title: 'Laser shutter', source: 'web', modified: new Date(2026, 1, 4, 1, 6).toISOString() },
  ]
  vi.mocked(listChatSessions).mockResolvedValue({ data: items } as never)
  vi.mocked(renameChatSession).mockResolvedValue({ data: { id: 'one', name: 'Copper plate A' } } as never)
  const menu = mount(ChatHistoryMenu, { props: {}, global: { plugins: [ElementPlus] } })
  try {
    await menu.get('.toolbar-btn').trigger('click')
    await flushPromises()
    await menu.get('.history-search input').setValue('laser')
    expect(menu.text()).toContain('Laser shutter')
    expect(menu.text()).not.toContain('Copper plate')
    await menu.get('.history-search input').setValue('')
    await menu.get('.rename').trigger('click')
    await menu.get('.rename-row input').setValue('Copper plate A')
    await menu.get('.rename-row .row-action').trigger('click')
    await flushPromises()
    expect(renameChatSession).toHaveBeenCalledWith('one', 'Copper plate A')
    expect(menu.text()).toContain('Copper plate A')
  } finally {
    menu.unmount()
  }
})

it('downloads a conversation and its run data as a zip', async () => {
  const item = { id: 'test-id', title: 'Copper plate', source: 'web', modified: new Date(2026, 1, 3, 1, 6).toISOString() }
  vi.mocked(listChatSessions).mockResolvedValue({ data: [item] } as never)
  vi.mocked(exportChatSession).mockResolvedValue({
    data: new Blob(['zip'], { type: 'application/zip' }),
  } as never)
  const createObjectURL = vi.fn(() => 'blob:history')
  const revokeObjectURL = vi.fn()
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = createObjectURL
    static revokeObjectURL = revokeObjectURL
  })
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  const menu = mount(ChatHistoryMenu, { props: {}, global: { plugins: [ElementPlus] } })
  try {
    await menu.get('.toolbar-btn').trigger('click')
    await flushPromises()
    await menu.get('.download').trigger('click')
    await flushPromises()
    expect(exportChatSession).toHaveBeenCalledWith(item.id)
    expect(createObjectURL).toHaveBeenCalledOnce()
    expect(click).toHaveBeenCalledOnce()
  } finally {
    menu.unmount()
    click.mockRestore()
    vi.unstubAllGlobals()
  }
})

it('loads conversation history in pages', async () => {
  const first = Array.from({ length: 50 }, (_, index) => ({
    id: `s-${index}`,
    title: `Conversation ${index}`,
    source: 'web',
    modified: new Date(2026, 1, 3, 1, index).toISOString(),
  }))
  const extra = {
    id: 's-extra', title: 'Older conversation', source: 'web',
    modified: new Date(2026, 0, 1).toISOString(),
  }
  vi.mocked(listChatSessions)
    .mockResolvedValueOnce({ data: first } as never)
    .mockResolvedValueOnce({ data: [extra] } as never)
  const menu = mount(ChatHistoryMenu, { props: {}, global: { plugins: [ElementPlus] } })
  try {
    await menu.get('.toolbar-btn').trigger('click')
    await flushPromises()
    expect(menu.get('.load-more').text()).toBe('Load more')
    await menu.get('.load-more').trigger('click')
    await flushPromises()
    expect(listChatSessions).toHaveBeenLastCalledWith(50, 50)
    expect(menu.text()).toContain('Older conversation')
    expect(menu.find('.load-more').exists()).toBe(false)
  } finally {
    menu.unmount()
  }
})
