import { ref } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { useChatStream } from './useChatStream'
import {
  getActiveTurn, getApprovalMode, getTurn, getSessionImage, readChatSession, respondAgentUi, stopActive,
} from '../api/agent'

vi.mock('../api/agent', () => ({
  getActiveTurn: vi.fn(),
  getApprovalMode: vi.fn(),
  getTurn: vi.fn(),
  readChatSession: vi.fn(),
  respondAgentUi: vi.fn(),
  stopActive: vi.fn(),
  getContextUsage: vi.fn(),
  compactChatSession: vi.fn(),
  rewindChatSession: vi.fn(),
  getSessionImage: vi.fn(),
}))

const sse = (name: string, value: unknown) => `event: ${name}\ndata: ${JSON.stringify(value)}\n\n`
const encoder = new TextEncoder()

function chat() {
  const state = useChatStream()
  state.setChatContext({
    scrollToBottom: async () => {}, selectedModel: ref(null), currentPlanId: ref(''),
    planList: ref([]), chatInputRef: ref(null), AGENT_API_URL: '/api/agent/chat',
  })
  state.userInput.value = 'Measure copper-plate heat loss.'
  return state
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.resetAllMocks()
})

describe('experiment chat stream', () => {
  it('animates only the reasoning phase of a live reply and clears it on disconnect', async () => {
    let stream!: ReadableStreamDefaultController<Uint8Array>
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new ReadableStream<Uint8Array>({
      start(controller) { stream = controller },
    }))))
    const state = chat()
    const turn = state.sendChatMessage()
    await vi.waitFor(() => expect(stream).toBeDefined())
    const reply = state.chatHistory.value.at(-1)!
    stream.enqueue(encoder.encode(sse('thinking_start', {}) + sse('thinking_delta', { delta: 'Checking' })))
    await vi.waitFor(() => expect(reply.isThinking).toBe(true))
    stream.enqueue(encoder.encode(sse('thinking_end', {})))
    await vi.waitFor(() => expect(reply.isThinking).toBe(false))
    expect(state.isLlmLoading.value).toBe(true)
    expect(reply.thinking).toBe('Checking')
    stream.enqueue(encoder.encode(sse('thinking_start', {})))
    await vi.waitFor(() => expect(reply.isThinking).toBe(true))
    stream.close()
    await turn
    expect(reply.isThinking).toBe(false)
  })

  it('labels the actual responding model and settles a running tool dot to its history color', async () => {
    const chunk = sse('model', { model: 'test-model' })
      + sse('tool_start', { id: 'read-1', toolName: 'read', command: 'notes.md' })
      + sse('tool_end', { id: 'read-1', duration: 'took 0.2s' }) + sse('done', {})
    vi.stubGlobal('fetch', vi.fn(async () => new Response(chunk)))
    const state = chat()
    await state.sendChatMessage()
    const message = state.chatHistory.value.at(-1)!
    expect(message.modelLabel).toBe('test-model')
    expect(message.tools?.[0]).toMatchObject({ id: 'read-1', name: 'read', status: 'ok' })
    expect(message.content).toBe('')
  })

  it('keeps sent images in the user message and accepts image-only prompts', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(sse('done', {}))))
    const state = chat()
    state.userInput.value = ''
    state.pendingImages.value = [{ data: 'AA', mimeType: 'image/jpeg' }]
    await state.sendChatMessage()
    const user = state.chatHistory.value.find(message => message.role === 'user')!
    expect(user.images?.[0].dataUrl).toBe('data:image/jpeg;base64,AA')
    expect(state.pendingImages.value).toHaveLength(0)
  })

  it('places streamed tools between text deltas and preserves a mid-turn model change', async () => {
    const chunk = sse('model', { model: 'first' }) + sse('text_delta', { delta: 'Scan' })
      + sse('tool_start', { id: 'a', toolName: 'read' }) + sse('text_delta', { delta: 'Result' })
      + sse('model', { model: 'second' }) + sse('text_delta', { delta: 'Review' })
      + sse('tool_end', { id: 'a', durationMs: 75 }) + sse('done', {})
    vi.stubGlobal('fetch', vi.fn(async () => new Response(chunk)))
    const state = chat()
    await state.sendChatMessage()
    const replies = state.chatHistory.value.filter(message => message.role === 'ai')
    expect(replies.map(message => message.modelLabel)).toEqual(['first', 'second'])
    expect(replies[0].tools?.[0]).toMatchObject({ contentOffset: 4, status: 'ok', durationMs: 75 })
    expect(replies[1].content).toBe('Review')
  })

  it('tracks compaction state and context usage from the stream', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(
      sse('compaction_start', { reason: 'threshold' })
      + sse('context_usage', { tokens: 100, contextWindow: 1000, percent: 10 })
      + sse('compaction_end', { reason: 'threshold', aborted: false })
      + sse('done', {}),
    )))
    const state = chat()
    await state.sendChatMessage()
    expect(state.contextUsage.value?.percent).toBe(10)
    expect(state.compacting.value).toBe(false)
  })

  it('attaches a durable run to its originating turn without duplicating it', async () => {
    const chunk = sse('experiment_run', { run_id: 'run-1' }) + sse('done', {})
    vi.stubGlobal('fetch', vi.fn(async () => new Response(chunk)))
    const state = chat()
    await state.sendChatMessage()
    expect(state.chatHistory.value.at(-1)?.experimentRunId).toBe('run-1')
    state.userInput.value = 'Show the same plan.'
    await state.sendChatMessage()
    expect(state.chatHistory.value.filter(message => message.experimentRunId === 'run-1')).toHaveLength(1)
  })

  it('uses the single unified stop endpoint for active work', async () => {
    vi.mocked(stopActive).mockResolvedValue({ data: { status: 'stopped' } } as never)

    const state = chat()
    await state.abortAgent()

    expect(stopActive).toHaveBeenCalledWith(state.agentSessionId.value)
  })

  it('clears a pending question when another client answers it', async () => {
    let stream!: ReadableStreamDefaultController<Uint8Array>
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new ReadableStream<Uint8Array>({
      start(controller) {
        stream = controller
        controller.enqueue(encoder.encode(sse('ui_request', { id: 'question-2', method: 'confirm' })))
      },
    }))))
    const state = chat()
    const turn = state.sendChatMessage()
    try {
      await vi.waitFor(() => expect(state.uiRequest.value?.id).toBe('question-2'))
      stream.enqueue(encoder.encode(sse('ui_resolved', { id: 'question-2', channel: 'cli' })))
      await vi.waitFor(() => expect(state.uiRequest.value).toBeNull())
    } finally {
      stream?.close()
      await turn
    }
  })

  it('attaches a turn started by another client without aborting it', async () => {
    vi.mocked(getActiveTurn).mockResolvedValue({ data: { turn_id: 'remote-1', status: 'running' } } as never)
    vi.mocked(getTurn).mockResolvedValue({ data: {
      turn_id: 'remote-1', status: 'running', text: 'Remote answer', thinking: '',
      model: 'test-model', seq: 0,
    } } as never)
    vi.mocked(readChatSession).mockResolvedValue({ data: {
      messages: [{ role: 'ai', content: 'Remote answer continued', modelLabel: 'test-model' }],
      active: false, source: 'web', pending_ui: null, liveThinking: null,
    } } as never)
    vi.stubGlobal('fetch', vi.fn(async () => new Response(
      sse('text_delta', { delta: ' continued' }) + sse('done', {}),
    )))
    const state = chat()
    await state.checkActiveTurn()
    expect(state.chatHistory.value.at(-1)?.content).toBe('Remote answer continued')
    expect(stopActive).not.toHaveBeenCalled()
  })

  it('opens a turn the platform started with its marker', async () => {
    vi.mocked(getActiveTurn).mockResolvedValue({ data: { turn_id: 'event-1', status: 'running' } } as never)
    vi.mocked(getTurn).mockResolvedValue({ data: {
      turn_id: 'event-1', status: 'running', text: 'Checking run r1', thinking: '', model: 'test-model', seq: 0,
      marker: 'Run r1 finished (succeeded)',
    } } as never)
    vi.stubGlobal('fetch', vi.fn(async () => new Response(sse('done', {}))))
    const state = chat()
    state.chatHistory.value.push({ role: 'ai', content: 'Earlier report' })
    await state.checkActiveTurn()
    const tail = state.chatHistory.value.slice(-2)
    expect(tail[0]).toEqual({ role: 'event', content: 'Run r1 finished (succeeded)' })
    expect(tail[1].content).toContain('Checking run r1')
  })

  it('does not auto-abort another client run when the user sends a message', async () => {
    let stream!: ReadableStreamDefaultController<Uint8Array>
    vi.mocked(getActiveTurn).mockResolvedValue({ data: { turn_id: 'remote-2', status: 'running' } } as never)
    vi.mocked(getTurn).mockResolvedValue({ data: {
      turn_id: 'remote-2', status: 'running', text: 'Working', thinking: '',
      model: 'test-model', seq: 0,
    } } as never)
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new ReadableStream<Uint8Array>({
      start(controller) { stream = controller },
    }))))
    const state = chat()
    const attach = state.checkActiveTurn()
    await vi.waitFor(() => expect(state.isLlmLoading.value).toBe(true))
    await state.sendChatMessage()
    expect(stopActive).not.toHaveBeenCalled()
    expect(state.chatHistory.value.at(-1)?.content).toContain('Another client is running')
    stream.close()
    await attach
  })

  it('lazily hydrates images restored from a saved session', async () => {
    vi.mocked(getApprovalMode).mockResolvedValue({ data: { mode: 'ask' } } as never)
    vi.mocked(readChatSession).mockResolvedValue({ data: {
      messages: [{ role: 'user', content: 'image', images: [
        { mimeType: 'image/jpeg', messageIndex: 0, imageIndex: 0 },
      ] }],
      active: false, source: 'web', pending_ui: null, liveThinking: null,
    } } as never)
    vi.mocked(getSessionImage).mockResolvedValue({ data: new Blob(['jpeg']) } as never)
    vi.stubGlobal('URL', { createObjectURL: () => 'blob:session-image', revokeObjectURL: () => {} })
    const state = chat()
    await state.openChat('session-image')
    await vi.waitFor(() => expect(
      state.chatHistory.value.find(message => message.images)?.images?.[0]?.dataUrl,
    ).toBe('blob:session-image'))
    expect(getSessionImage).toHaveBeenCalledWith('session-image', 0, 0)
  })

  it('reattaches a durable turn from its snapshot and replays later deltas', async () => {
    vi.mocked(getApprovalMode).mockResolvedValue({ data: { mode: 'ask' } } as never)
    vi.mocked(readChatSession).mockResolvedValue({ data: {
      messages: [], active: true, source: 'web', pending_ui: null, liveThinking: null,
    } } as never)
    vi.mocked(getActiveTurn).mockResolvedValue({ data: { turn_id: 'turn-1', status: 'running' } } as never)
    vi.mocked(getTurn).mockResolvedValue({ data: {
      turn_id: 'turn-1', status: 'running', text: 'Partial answer', thinking: '',
      model: 'test-model', seq: 5,
    } } as never)
    vi.stubGlobal('fetch', vi.fn(async () => new Response(
      sse('text_delta', { delta: ' continued' }) + sse('done', {}),
    )))
    const state = chat()
    await state.openChat('session-1')
    await vi.waitFor(() => expect(state.chatHistory.value.at(-1)?.content).toContain('Partial answer continued'))
    expect(state.chatHistory.value.at(-1)?.modelLabel).toBe('test-model')
    expect(state.chatHistory.value.filter(item => /Partial answer/.test(item.content))).toHaveLength(1)
    const url = String(vi.mocked(fetch).mock.calls[0][0])
    expect(url).toContain('/api/agent/turns/turn-1/events?from_seq=5')
  })

  it('replays an active turn once when history already includes its first tool call', async () => {
    const tool = { id: 'r', name: 'read', status: 'ok' }
    vi.mocked(readChatSession).mockResolvedValue({ data: {
      messages: [{ role: 'user', content: 'Check' }, { role: 'ai', modelLabel: 'm', content: 'Checking', tools: [tool] }],
      active: true, source: 'web',
    } } as never)
    vi.mocked(getActiveTurn).mockResolvedValue({ data: { turn_id: 'turn-r' } } as never)
    vi.mocked(getTurn).mockResolvedValue({ data: {
      turn_id: 'turn-r', status: 'running', text: 'Checking', model: 'm', tools: [tool], seq: 4, firstSeq: 1,
    } } as never)
    vi.stubGlobal('fetch', vi.fn(async () => new Response(sse('text_delta', { delta: 'Checking' })
      + sse('tool_start', { id: 'r', toolName: 'read' }) + sse('tool_end', { id: 'r', durationMs: 120 })
      + sse('text_delta', { delta: 'Done' }) + sse('done', {}))))
    const state = chat()
    await state.openChat('session-r')
    await vi.waitFor(() => expect(state.chatHistory.value.at(-1)?.content).toBe('CheckingDone'))
    expect(state.chatHistory.value.flatMap(message => message.tools || [])).toHaveLength(1)
    expect(String(vi.mocked(fetch).mock.calls[0][0])).toContain('from_seq=0')
  })

  it('replays a pending approval after reattaching and clears it when another client answers', async () => {
    vi.mocked(getApprovalMode).mockResolvedValue({ data: { mode: 'ask' } } as never)
    vi.mocked(readChatSession).mockResolvedValue({ data: {
      messages: [], active: true, source: 'web', pending_ui: null, liveThinking: null,
    } } as never)
    vi.mocked(getActiveTurn).mockResolvedValue({ data: { turn_id: 'turn-2', status: 'running' } } as never)
    vi.mocked(getTurn).mockResolvedValue({ data: {
      turn_id: 'turn-2', status: 'running', text: '', thinking: '',
      model: 'test-model', seq: 2,
    } } as never)
    let stream!: ReadableStreamDefaultController<Uint8Array>
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new ReadableStream<Uint8Array>({
      start(controller) { stream = controller },
    }))))
    const state = chat()
    await state.openChat('session-1')
    await vi.waitFor(() => expect(stream).toBeDefined())
    stream.enqueue(encoder.encode(sse('ui_request', { id: 'approval-1', method: 'confirm', title: 'Start?' })))
    await vi.waitFor(() => expect(state.uiRequest.value?.id).toBe('approval-1'))
    stream.enqueue(encoder.encode(sse('ui_resolved', { id: 'approval-1', channel: 'cli' })))
    await vi.waitFor(() => expect(state.uiRequest.value).toBeNull())
    stream.close()
  })

  it('keeps a question and reports the error until a response is acknowledged', async () => {
    let stream!: ReadableStreamDefaultController<Uint8Array>
    vi.stubGlobal('fetch', vi.fn(async () => new Response(new ReadableStream<Uint8Array>({
      start(controller) {
        stream = controller
        controller.enqueue(encoder.encode(sse('ui_request', { id: 'question-1', method: 'select' })))
      },
    }))))
    const state = chat()
    const turn = state.sendChatMessage()
    try {
      await vi.waitFor(() => expect(state.uiRequest.value?.id).toBe('question-1'))
      vi.mocked(respondAgentUi)
        .mockRejectedValueOnce({ response: { data: { detail: 'Answer is too long' } } })
        .mockResolvedValueOnce({ data: { status: 'ok' } } as never)
      await state.respondToUi({ other_value: 'First answer' })
      expect(state.uiRequest.value?.id).toBe('question-1')
      expect(state.uiResponseError.value).toBe('Answer is too long')
      await state.respondToUi({ other_value: 'Shorter answer' })
      expect(state.uiRequest.value).toBeNull()
      expect(respondAgentUi).toHaveBeenLastCalledWith(state.agentSessionId.value, 'question-1', { other_value: 'Shorter answer' })
    } finally {
      stream?.close()
      await turn
    }
  })
})
