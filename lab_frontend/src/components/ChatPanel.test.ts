import { enableAutoUnmount, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { h, nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ChatPanel from './ChatPanel.vue'
import * as agentApi from '../api/agent'

const question = {
  id: 'choice-1',
  method: 'select',
  title: 'How should I measure heat loss?',
  options: ['40 °C single point', 'Temperature sweep', 'Other'],
  question_options: [
    { label: '40 °C single point', description: 'Quicker estimate at one temperature' },
    { label: 'Temperature sweep', description: 'More temperatures, longer experiment' },
  ],
  other_label: 'Other',
  other_placeholder: 'Describe your request',
  submit_label: 'Submit',
}

function render(props = {}) {
  return mount(ChatPanel, {
    attachTo: document.body,
    props: {
      chatHistory: [], isLlmLoading: false, pendingImages: [], pendingTextFiles: [],
      renderFormattedContent: (text: string) => text, formatFileName: (name: string) => name,
      ...props,
    },
    slots: {
      'experiment-run': (({ runId, approvalTarget }: { runId?: string; approvalTarget?: HTMLElement }) =>
        h('div', { class: 'run-test', 'data-approval-target': approvalTarget?.className }, runId || 'recovery')) as never,
    },
    global: { plugins: [ElementPlus], stubs: { LabIcon: true } },
  })
}

enableAutoUnmount(afterEach)

describe('chat interactions', () => {
  it('opens the camera list inside the hardware summary', async () => {
    const panel = render({ chatHistory: [{ role: 'hardware', content: 'Lab OS Ready', hardwareStatus: {
      power: 'connected', laser: 'disconnected', cameraMode: 'online', cameraIds: ['cam1', 'cam2'],
    } }] })
    expect(panel.find('.avatar').exists()).toBe(false)
    const summary = panel.get('.camera-disclosure summary')
    expect(summary.text()).toBe('Cameras 2/6 online')
    await summary.trigger('click')
    expect((panel.get('.camera-disclosure').element as HTMLDetailsElement).open).toBe(true)
    expect(panel.get('.camera-disclosure > span').text()).toBe('cam1, cam2')
  })
  it('keeps the same expandable disclosure when the thinking animation stops', async () => {
    const reply = { role: 'ai', content: '', thinking: 'Checking readings', isThinking: true }
    const page = render({ chatHistory: [reply] })
    const details = page.get('details').element as HTMLDetailsElement
    await page.get('.pi-thinking-spinner').trigger('click')
    expect(details.open).toBe(true)
    await page.setProps({ chatHistory: [{ ...reply, isThinking: false }] })
    expect(page.find('.pi-thinking-spinner').exists()).toBe(false)
    expect(page.get('details').element).toBe(details)
    expect(details.open).toBe(true)
    await page.get('summary').trigger('click')
    expect(details.open).toBe(false)
  })

  it('keeps hardware refresh available with or without a Pi version', async () => {
    const page = render()
    const refresh = page.get('button[aria-label="Refresh hardware status"]')
    expect(page.find('.agent-title small').exists()).toBe(false)
    await refresh.trigger('click')
    expect(page.emitted('refresh-status')).toEqual([[]])
    await page.setProps({ piVersion: '0.84.2' })
    const version = page.get('.agent-title small')
    expect(version.text()).toBe('0.84.2')
    expect(version.attributes('title')).toBe('Pi Coding Agent v0.84.2')
  })

  it('shows a legacy fallback instead of [object Object] thinking', async () => {
    const page = render({ chatHistory: [{
      role: 'ai', content: '', thinking: '[object Object][object Object]', isThinking: false,
    }] })
    expect(page.get('.thinking-text').text()).toBe('Thinking content was not captured for this legacy message.')
  })

  it('sends on Enter and keeps Shift+Enter and IME composition as new lines', async () => {
    const page = render({ userInput: 'hello' })
    const textarea = page.get('textarea')
    await textarea.trigger('keydown', { key: 'Enter' })
    expect(page.emitted('send')).toHaveLength(1)
    await textarea.trigger('keydown', { key: 'Enter', shiftKey: true })
    await textarea.trigger('keydown', { key: 'Enter', isComposing: true })
    expect(page.emitted('send')).toHaveLength(1)
  })

  it('renders user attachments and expandable tool details', async () => {
    const page = render({ chatHistory: [
      { role: 'user', content: 'Read this', images: [
        { mimeType: 'image/jpeg', dataUrl: 'data:image/jpeg;base64,AA' },
      ] },
      { role: 'ai', content: '', tools: [
        { id: 't1', name: 'tool_read_temperature', command: 'cam2',
          status: 'error', error: 'camera offline', durationMs: 1200 },
      ] },
    ] })
    expect(page.get('.msg-images img').attributes('src')).toContain('data:image/jpeg')
    const tool = page.get('.tool-call')
    expect(tool.classes()).toContain('error')
    expect(tool.get('.tool-error').text()).toBe('camera offline')
    expect(tool.text()).toContain('1.2s')
  })

  it('groups adjacent history calls within one reply, preserving prose, run cards and turn boundaries', async () => {
    const call = (id: string) => ({ id, name: 'read', status: 'ok', command: id, durationMs: 200 })
    const page = render({ chatHistory: [
      { role: 'user', content: 'Check' },
      { role: 'ai', modelLabel: 'Qwen', content: 'Starting', thinking: 'First step', tools: [call('a')] },
      { role: 'ai', modelLabel: 'Qwen', content: '', thinking: 'Next step', tools: [call('b')] },
      { role: 'ai', modelLabel: 'Qwen', content: 'Progress', experimentRunId: 'r1' },
      { role: 'ai', modelLabel: 'Qwen', content: '', tools: [call('c')] },
      { role: 'ai', modelLabel: 'Other', content: 'Review' },
      { role: 'user', content: 'Again' },
      { role: 'ai', modelLabel: 'Other', content: 'Done' },
    ] })
    // The model is in the picker, not above each reply; a change of model is marked once.
    expect(page.find('.avatar').exists()).toBe(false)
    expect(page.findAll('.row-ai')).toHaveLength(3)
    expect(page.findAll('.event-marker').map(el => el.text())).toEqual(['Switched to Other'])
    const first = page.findAll('.row-ai')[0]
    expect(first.findAll('.thinking-block')).toHaveLength(1)
    const blocks = first.findAll('.text-body, .tool-group, .run-test')
    expect(blocks.map(el => el.classes()[0])).toEqual(['text-body', 'tool-group', 'text-body', 'run-test', 'tool-group'])
    const group = blocks[1].get('details')
    expect(group.element.open).toBe(false)
    expect(group.get('summary').text()).toBe('2 tool calls')
    await group.get('summary').trigger('click')
    expect(group.element.open).toBe(true)
    expect(group.findAll('.tool-duration').map(el => el.text())).toEqual(['0.2s', '0.2s'])
  })

  it('marks a model switch as soon as it is picked, and keeps it in place once sent', async () => {
    const before = [
      { role: 'user', content: 'Check devices' },
      { role: 'ai', modelLabel: 'deepseek-flash', content: 'All online.' },
    ]
    const page = render({ chatHistory: before, selectedModel: { key: 'q', name: 'example-vision-model', modelId: 'example-vision-model' } })
    const kinds = () => page.findAll('.chat-row').map(row => row.classes().find(c => c.startsWith('row-')))
    // Picked, not sent yet: the marker is already at the end.
    expect(kinds()).toEqual(['row-user', 'row-ai', 'row-event'])
    expect(page.get('.event-marker').text()).toBe('Switched to example-vision-model')
    // Sent: the marker stays above the new message, not between it and the reply.
    await page.setProps({ chatHistory: [...before,
      { role: 'user', content: 'Heat to 40 °C in 30 s' },
      { role: 'ai', modelLabel: 'example-vision-model', content: 'Starting.' }] })
    expect(kinds()).toEqual(['row-user', 'row-ai', 'row-event', 'row-user', 'row-ai'])
    expect(page.findAll('.event-marker')).toHaveLength(1)
    // Switching back before sending removes a pending marker.
    await page.setProps({ chatHistory: before, selectedModel: { key: 'd', name: 'deepseek-flash', modelId: 'deepseek-flash' } })
    expect(page.find('.event-marker').exists()).toBe(false)
  })

  it('shows a platform-triggered reply under its own marker, not as part of the answer above', () => {
    const page = render({ chatHistory: [
      { role: 'user', content: 'Heat to 40 °C' },
      { role: 'ai', modelLabel: 'Qwen', content: 'Report: 38.7 °C peak.' },
      { role: 'event', content: 'Run protocol_x finished (succeeded)' },
      { role: 'ai', modelLabel: 'Qwen', content: 'Nothing new to add.' },
    ] })
    const rows = page.findAll('.chat-row')
    expect(rows.map(row => row.classes().find(c => c.startsWith('row-')))).toEqual(['row-user', 'row-ai', 'row-event', 'row-ai'])
    // A short label; the reason is the tooltip.
    expect(rows[2].get('.event-marker').text()).toBe('Automatic follow-up')
    expect(rows[2].get('.event-marker').attributes('title')).toBe('Run protocol_x finished (succeeded)')
    expect(rows[2].find('.msg-actions').exists()).toBe(false)
    expect(rows[3].text()).toContain('Nothing new to add.')
  })

  it('keeps a live tool disclosure open across updates and shows errors inside its own row', async () => {
    const tool = { id: 't', name: 'scan', contentOffset: 5, status: 'running' }
    const msg = { role: 'ai', content: 'Start', tools: [tool] }
    const page = render({ chatHistory: [msg] })
    const group = page.get<HTMLDetailsElement>('.tool-group details')
    expect(group.get('.tool-name').text()).toBe('Scan')
    expect(group.get('.tool-duration').text()).toBe('Running')
    await group.get('summary').trigger('click')
    await page.setProps({ chatHistory: [{ ...msg, content: 'StartFinished', tools: [{ ...tool, status: 'error', error: 'Device offline' }] }] })
    expect(page.get('.tool-group details').element).toBe(group.element)
    expect(group.element.open).toBe(true)
    await group.get('summary').trigger('click')
    expect(group.find('.tool-line .outcome').exists()).toBe(false)
    expect(group.get('.tool-line .visually-hidden').text()).toBe('Failed')
    expect(group.get('.tool-error').text()).toBe('Device offline')
    expect(page.find('.failure').exists()).toBe(false)
    expect(page.findAll('.text-body').map(el => el.text())).toEqual(['Start', 'Finished'])
  })

  it('opens a single cancelled plan directly and locates a failed call among eleven', async () => {
    const plan = { id: 'p', name: 'tool_propose_plan', status: 'cancelled', durationMs: 30000 }
    const page = render({ chatHistory: [{ role: 'ai', tools: [plan] }] })
    expect(page.findAll('.tool-group details')).toHaveLength(1)
    expect(page.get('.tool-line').text()).toContain('Cancelled')
    expect(page.get('.tool-duration').text()).toBe('30.0s')
    await page.get('.tool-line').trigger('click')
    expect(page.get('.tool-detail code').text()).toBe('tool_propose_plan')

    const tools = Array.from({ length: 11 }, (_, i) => ({
      id: String(i), name: i === 7 ? 'read' : 'bash', command: 'path/'.repeat(100),
      status: i === 7 ? 'error' : 'ok', error: i === 7 ? 'Missing file' : undefined,
    }))
    await page.setProps({ chatHistory: [{ role: 'ai', tools }] })
    expect(page.get('.group-summary').text()).toBe('11 tool calls')
    expect(page.get<HTMLDetailsElement>('.tool-group details').element.open).toBe(false)
    await page.get('.group-summary').trigger('click')
    expect(page.get<HTMLDetailsElement>('.tool-group details').element.open).toBe(true)
    const rows = page.findAll('details.tool-call')
    expect(rows[8].get('.tool-dot').classes()).toContain('ok')
    expect(rows[7].get('.tool-dot').classes()).toContain('error')
    await rows[7].get('summary').trigger('click')
    expect(page.findAll<HTMLDetailsElement>('details.tool-call')[7].element.open).toBe(true)
    expect(page.get('.tool-error').text()).toBe('Missing file')
  })

  it('reports whether the chat is near the bottom for sticky auto-scroll', async () => {
    const page = render()
    const messages = page.get('.chat-messages').element as HTMLElement
    Object.defineProperty(messages, 'scrollHeight', { value: 1000, configurable: true })
    Object.defineProperty(messages, 'clientHeight', { value: 500, configurable: true })
    messages.scrollTop = 100
    await page.get('.chat-messages').trigger('scroll')
    expect(page.emitted('scroll-state')?.at(-1)).toEqual([false])
    messages.scrollTop = 480
    await page.get('.chat-messages').trigger('scroll')
    expect(page.emitted('scroll-state')?.at(-1)).toEqual([true])
  })

  it('opens the Activity panel from More actions', async () => {
    const page = render()
    await page.get('[aria-label="More actions"]').trigger('click')
    const items = Array.from(document.querySelectorAll<HTMLElement>('[role="menuitem"]'))
    expect(items.some(node => node.textContent?.trim() === 'Runs')).toBe(false)
    expect(items.some(node => node.textContent?.trim() === 'Experiments')).toBe(false)
    const activity = items.find(node => node.textContent?.trim() === 'Activity')
    expect(activity).toBeDefined()
    activity!.click()
    await nextTick()
    expect(page.emitted('open-activity')).toEqual([[]])
  })

  it('opens the Devices panel from More actions', async () => {
    const page = render()
    await page.get('[aria-label="More actions"]').trigger('click')
    const items = Array.from(document.querySelectorAll<HTMLElement>('[role="menuitem"]'))
    expect(items.some(node => node.textContent?.trim() === 'Instruments')).toBe(false)
    const devices = items.find(node => node.textContent?.trim() === 'Devices')
    expect(devices).toBeDefined()
    devices!.click()
    await nextTick()
    expect(page.emitted('open-devices')).toEqual([[]])
  })

  it('opens History from More on a narrow composer and returns focus there on Escape', async () => {
    vi.stubGlobal('ResizeObserver', class {
      constructor(private callback: Function) {}
      observe(element: Element) {
        if (element.classList.contains('chat-input-area')) this.callback([{ contentRect: { width: 290 } }])
      }
      unobserve() {}
      disconnect() {}
    })
    const list = vi.spyOn(agentApi, 'listChatSessions').mockResolvedValue({ data: [] } as any)
    try {
      const page = render()
      await nextTick()
      const more = page.get<HTMLButtonElement>('[aria-label="More actions"]')
      await more.trigger('click')
      const history = Array.from(document.querySelectorAll<HTMLElement>('[role="menuitem"]'))
        .find(node => node.textContent?.trim() === 'History')
      expect(history).toBeDefined()
      history!.click()
      await nextTick()
      expect(page.find('.history-menu').exists()).toBe(true)
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
      await nextTick()
      expect(page.find('.history-menu').exists()).toBe(false)
      expect(document.activeElement).toBe(more.element)
    } finally {
      list.mockRestore()
      vi.unstubAllGlobals()
    }
  })

  it('enables sending an attachment-only message and makes the file removable by name', async () => {
    const page = render()
    expect(page.get<HTMLButtonElement>('[aria-label="Send message"]').element.disabled).toBe(true)
    await page.setProps({ pendingImages: [{ name: 'plate.jpg' }] })
    expect(page.get('.attach-chip-name').text()).toBe('plate.jpg')
    expect(page.get<HTMLButtonElement>('[aria-label="Send message"]').element.disabled).toBe(false)
    await page.get('[aria-label="Remove plate.jpg"]').trigger('click')
    expect(page.emitted('remove-image')).toEqual([[0]])
  })

  it('exposes the approval mode and emits mode changes', async () => {
    const page = render({ approvalMode: 'ask' })
    const trigger = page.get('.chat-approval-trigger')
    expect(page.find('.chat-controls .chat-approval-trigger').exists()).toBe(true)
    expect(page.find('.window-title .chat-approval-trigger').exists()).toBe(false)
    expect(trigger.text()).toContain('Ask')
    await trigger.trigger('click')
    const options = Array.from(document.querySelectorAll<HTMLElement>('.approval-option'))
    expect(options.map(option => option.querySelector('small')?.textContent)).toEqual([
      'Ask before acting',
      'Approve automatically',
    ])
    options[1].click()
    await nextTick()
    expect(page.emitted('update:approval-mode')).toEqual([['auto']])
    await page.setProps({ approvalMode: 'auto' })
    expect(page.get('.chat-approval-trigger').text()).toContain('Auto')
  })

  it('shows model names alone and distinguishes providers when names collide', async () => {
    const unique = { key: '1:qwen', provider: '1', providerName: 'Qwen', name: 'qwen-flash' }
    const first = { ...unique, key: '1:shared', name: 'shared' }
    const second = { ...first, key: '2:shared', provider: '2', providerName: 'Local' }
    const page = render({ selectedModel: unique, modelList: [unique, first, second] })
    const trigger = page.get('.chat-model-trigger')
    expect(trigger.text()).toBe('qwen-flash')
    expect(trigger.attributes('title')).toBe('qwen-flash')
    await trigger.trigger('click')
    const options = Array.from(document.querySelectorAll<HTMLElement>('.model-option'))
    expect(options.map(option => option.textContent?.trim())).toEqual(['qwen-flash', 'shared Qwen', 'shared Local'])
    options[2].click()
    await nextTick()
    expect(page.emitted('update:selectedModel')).toEqual([[second]])
  })

  it('opens provider settings from the model menu', async () => {
    const page = render()
    await page.get('.chat-model-trigger').trigger('click')
    const items = Array.from(document.querySelectorAll<HTMLElement>('.el-dropdown-menu__item'))
    const settings = items.find(item => item.textContent?.includes('Add Provider'))
    expect(settings).toBeDefined()
    settings!.click()
    await nextTick()
    expect(page.emitted('open-model-settings')).toEqual([[]])
  })

  it('enables Markdown strong rendering only for Agent replies', () => {
    const format = vi.fn((text: string) => text)
    render({ renderFormattedContent: format, chatHistory: [
      { role: 'user', content: '**literal input**' },
      { role: 'ai', content: '**Agent answer**' },
    ] })
    expect(format.mock.calls).toEqual([['**literal input**', false], ['**Agent answer**', true]])
  })

  it('shows trade-offs, then submits exactly the chosen option', async () => {
    const page = render({ isLlmLoading: true, chatHistory: [{ role: 'ai', content: '' }] })
    await page.setProps({ uiRequest: question })
    const prompt = page.get(`.chat-window .chat-prompts > section[aria-label="${question.title}"]`)
    const submit = prompt.get('.chat-prompt-actions button:nth-child(2)')
    expect(page.get('.chat-prompts').element.nextElementSibling).toBe(page.get('.chat-input-area').element)
    expect(prompt.text()).toContain('More temperatures, longer experiment')
    expect(prompt.attributes('aria-modal')).toBeUndefined()
    expect(page.get('.chat-messages').find('input[type="radio"]').exists()).toBe(false)
    expect(page.find('.typing-cursor').exists()).toBe(false)
    expect(submit.attributes()).toHaveProperty('disabled')
    await prompt.findAll('input[type="radio"]')[1].setValue(true)
    await submit.trigger('click')
    expect(page.emitted('respond-ui')).toEqual([[{ value: 'Temperature sweep' }]])
    await page.setProps({ uiRequest: null })
    expect(document.body.contains(prompt.element)).toBe(false)
  })

  it('submits a trimmed Other answer without treating it as approval', async () => {
    const page = render()
    await page.setProps({ uiRequest: question })
    const prompt = page.get('.chat-prompts .chat-prompt')
    await prompt.findAll('input[type="radio"]')[2].setValue(true)
    const answer = prompt.get('input[placeholder="Describe your request"]')
    const submit = prompt.get('.chat-prompt-actions button:nth-child(2)')
    await answer.setValue('   ')
    expect(submit.attributes()).toHaveProperty('disabled')
    await answer.setValue('  35 °C only  ')
    await submit.trigger('click')
    expect(page.emitted('respond-ui')).toEqual([[{ other_value: '35 °C only' }]])
    await page.setProps({ uiResponseError: 'Could not submit', uiResponsePending: false })
    expect(prompt.get('[role="alert"]').text()).toBe('Could not submit')
    expect(answer.element).toHaveProperty('value', '  35 °C only  ')
  })

  it('renders a legacy experiment plan once in the small prompt above the composer', () => {
    const page = render({ uiRequest: {
      id: 'legacy-plan', method: 'select', title: 'Experiment plan\nGoal: Hold at 40 °C',
      options: ['Approve and run', 'Modify the plan', 'Cancel'],
    } })
    const prompt = page.get('.chat-prompts section[aria-label="Experiment plan"]')
    expect(prompt.get('h3').text()).toBe('Experiment plan')
    expect(prompt.text().match(/Goal: Hold at 40 °C/g)).toHaveLength(1)
    expect(prompt.findAll('input[type="radio"]')).toHaveLength(3)
  })

  it('opens an empty chat without an experiment and recovers an active run once', async () => {
    const page = render()
    await nextTick()
    expect(page.find('.run-test').exists()).toBe(false)
    await page.setProps({ globalRunId: 'run-123' })
    const recovery = page.get('.chat-messages .run-test')
    expect(recovery.text()).toBe('run-123')
    expect(recovery.attributes('data-approval-target')).toBe('chat-prompts')
    await page.setProps({ chatHistory: [{ role: 'ai', content: 'Plan ready', experimentRunId: 'run-123' }] })
    expect(page.findAll('.run-test')).toHaveLength(1)
    expect(page.get('.chat-row .run-test').text()).toBe('run-123')
    expect(page.get('.chat-row .run-test').attributes('data-approval-target')).toBe('chat-prompts')
    await page.setProps({ globalRunId: '', chatHistory: [] })
    expect(page.find('.run-test').exists()).toBe(false)
    await page.setProps({ pinnedRunId: 'older-run' })
    expect(page.get('.run-test').text()).toBe('older-run')
  })
})
