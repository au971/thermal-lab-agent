import type { Row } from '../../types/ui'
import { nextTick } from 'vue'
import * as agentApi from '../../api/agent'
import {
  addToolCall, finishToolCall, makeSessionId, SESSION_STORAGE_KEY, type ChatMessage, type ChatState,
} from './chatState'

// The chat session: open / new / restore a conversation, follow a turn that is
// already running (attach to its stream, or poll), context usage, approval
// mode and compaction.
export function useChatSession(state: ChatState) {
  const { userInput, isLlmLoading, chatHistory, agentSessionId, terminalView, restoring, approvalMode, compacting, contextUsage, pendingImages, pendingTextFiles, uiRequest, uiResponseError, run } = state

  let generation = 0
  let activePoll: ReturnType<typeof setInterval> | null = null
  let turnWatch: ReturnType<typeof setInterval> | null = null
  let attachedTurnId = ''
  let attachedByWatch = false
  let attachingTurn = false
  const sessionImageCache = new Map<string, string>()

  function stopActivePoll() {
    if (activePoll) {
      clearInterval(activePoll)
      activePoll = null
    }
  }

  // Keep the originating turn for late tool results even if the model changes.
  function streamReply(firstIndex: number) {
    let index = firstIndex
    return (event: string, data: any) => {
      const current = chatHistory.value[index]
      if (event === 'tool_end') {
        for (let i = index; i >= firstIndex; i--) {
          if (chatHistory.value[i].tools?.some(tool => tool.id === data.id)) return chatHistory.value[i]
        }
      }
      const changedModel = event === 'model' && data.model && data.model !== current.modelLabel
        && (current.content || current.thinking || current.tools?.length || current.experimentRunId)
      const afterRun = current.experimentRunId && (
        ['text_delta', 'thinking_start', 'thinking_delta', 'tool_start'].includes(event)
        || (event === 'experiment_run' && data.run_id !== current.experimentRunId)
      )
      if (changedModel || afterRun) {
        current.isThinking = false
        index = chatHistory.value.push({ role: 'ai', content: '', modelLabel: data.model || current.modelLabel }) - 1
      }
      return chatHistory.value[index]
    }
  }

  function settleReply(firstIndex: number) {
    for (const message of chatHistory.value.slice(firstIndex)) {
      if (message.role !== 'ai') break
      message.isThinking = false
      for (const tool of message.tools || []) {
        if (tool.status === 'running') tool.status = 'unknown'
      }
    }
  }

  async function refreshContextUsage(id = agentSessionId.value) {
    try {
      const { data } = await agentApi.getContextUsage(id)
      if (id === agentSessionId.value) contextUsage.value = data.usage || null
    } catch (e: any) { /* usage is advisory */ }
  }

  function applySessionData(data: any) {
    chatHistory.value.splice(1, chatHistory.value.length, ...data.messages)
    void hydrateSessionImages(data.messages, agentSessionId.value)
    contextUsage.value = data.context_usage || null
    uiRequest.value = data.pending_ui || null
    uiResponseError.value = ''
    if (data.active) {
      isLlmLoading.value = true
      if (!data.pending_ui) {
        chatHistory.value.push(data.liveThinking ? {
          role: 'ai', content: '', modelLabel: data.liveThinking.modelLabel,
          thinking: data.liveThinking.thinking, isThinking: true, livePlaceholder: true,
        } : {
          role: 'ai',
          content: '[[DOT_BLINK:#409EFF]] Agent is still running in the background — waiting for it to finish…',
          modelLabel: 'Lab Agent', livePlaceholder: true,
        })
      }
    } else {
      isLlmLoading.value = false
    }
  }

  function startActivePoll(id: string, ticket: number) {
    stopActivePoll()
    activePoll = setInterval(async () => {
      if (ticket !== generation) {
        stopActivePoll()
        return
      }
      try {
        const { data } = await agentApi.readChatSession(id)
        if (ticket !== generation) return
        applySessionData(data)
        if (!data.active) stopActivePoll()
        await run.ctx?.scrollToBottom()
      } catch (e: any) {
        // Keep the last rendered transcript; the next tick can recover.
      }
    }, 1500)
  }

  async function reconcileSession(id: string) {
    try {
      const { data } = await agentApi.readChatSession(id)
      if (id !== agentSessionId.value || isLlmLoading.value) return
      applySessionData(data)
      await run.ctx?.scrollToBottom()
    } catch (e: any) {
      // Keep the replayed turn; the next session open will reconcile it.
    }
  }

  async function refreshChatSession() {
    if (!agentSessionId.value) return
    await reconcileSession(agentSessionId.value)
  }

  async function attachActiveTurn(id: string, ticket: number) {
    run.turnAttachController?.abort()
    run.turnAttachController = null
    let turnId = ''
    let completed = false
    try {
      const { data: active } = await agentApi.getActiveTurn(id)
      if (ticket !== generation) return
      if (!active) {
        startActivePoll(id, ticket)
        return
      }
      const { data: turn } = await agentApi.getTurn(active.turn_id)
      if (ticket !== generation) return
      turnId = turn.turn_id
      attachedTurnId = turnId
      run.remoteAttachedTurn = true

      const placeholder = chatHistory.value.findIndex(message => message.livePlaceholder)
      // Pi can already have saved several assistant steps of this active turn.
      // Rebuild that suffix from its ordered events rather than appending a second copy.
      const userIndex = lastUserMessageIndex()
      const savedSteps = chatHistory.value.slice(userIndex + 1).filter(msg => msg.role === 'ai' && !msg.livePlaceholder)
      const knownCalls = new Set((turn.tools || []).map((tool: Row) => tool.id))
      const replay = !attachedByWatch && turn.firstSeq === 1 && userIndex >= 0 && savedSteps.some(msg =>
        msg.tools?.some(tool => knownCalls.has(tool.id)) || (msg.content && turn.text?.startsWith(msg.content)))
      const snapshot: ChatMessage = {
        role: 'ai',
        startsTurn: attachedByWatch,
        content: replay ? '' : turn.text || '',
        thinking: replay ? '' : turn.thinking || '',
        modelLabel: turn.model || 'Lab Agent',
        isThinking: !replay && Boolean(turn.thinking) && !turn.text && !turn.tools?.length,
        tools: !replay && Array.isArray(turn.tools) ? turn.tools.map((tool: Row) => ({ ...tool })) : [],
      }
      let start = replay ? userIndex + 1 : placeholder >= 0 ? placeholder : chatHistory.value.length
      // A turn the platform started for an event opens with its marker, as
      // the saved transcript shows it once the turn ends.
      const marker: ChatMessage[] = attachedByWatch && turn.marker && chatHistory.value[start - 1]?.content !== turn.marker
        ? [{ role: 'event', content: turn.marker }] : []
      chatHistory.value.splice(start, chatHistory.value.length - start, ...marker, snapshot)
      start += marker.length
      const replyFor = streamReply(start)

      const terminal = ['completed', 'failed', 'aborted'].includes(turn.status)
      isLlmLoading.value = !terminal
      await run.ctx?.scrollToBottom()
      if (terminal && !replay) {
        settleReply(start)
        completed = true
        return
      }

      const controller = new AbortController()
      run.turnAttachController = controller
      const base = (run.ctx?.AGENT_API_URL || '').replace(/\/chat$/, '')
      const response = await fetch(
        `${base}/turns/${encodeURIComponent(turn.turn_id)}/events?from_seq=${replay ? 0 : turn.seq}`,
        { signal: controller.signal },
      )
      if (!response.ok) throw new Error(`turn attach failed: HTTP ${response.status}`)
      const reader = response.body!.getReader()
      const decoder = new TextDecoder('utf-8')
      let buffer = ''

      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        const blocks = buffer.split(String.fromCharCode(10, 10))
        buffer = blocks.pop() || ''
        for (const block of blocks) {
          if (!block.trim()) continue
          let eventType = 'text_delta'
          let data: any = {}
          block.split(String.fromCharCode(10)).forEach(line => {
            if (line.startsWith('event: ')) eventType = line.slice(7).trim()
            if (line.startsWith('data: ')) {
              try { data = JSON.parse(line.slice(6).trim()) } catch { data = {} }
            }
          })
          const message = replyFor(eventType, data)
          if (eventType === 'text_delta' && typeof data.delta === 'string') {
            message.content += data.delta
            message.isThinking = false
          } else if (eventType === 'thinking_start' || eventType === 'thinking_delta') {
            message.isThinking = true
            if (typeof data.delta === 'string') message.thinking = (message.thinking || '') + data.delta
          } else if (eventType === 'thinking_end') {
            message.isThinking = false
          } else if (eventType === 'model' && data.model) {
            message.modelLabel = data.model
          } else if (eventType === 'tool_start') {
            message.isThinking = false
            addToolCall(message, data)
          } else if (eventType === 'tool_end') {
            finishToolCall(message, data)
            if (data.imageUrl) message.content += String.fromCharCode(10, 10) + '[[IMG:' + data.imageUrl + ']]' + String.fromCharCode(10)
          } else if (eventType === 'compaction_start') {
            compacting.value = true
          } else if (eventType === 'compaction_end') {
            compacting.value = false
            void refreshContextUsage(id)
          } else if (eventType === 'context_usage' && data.contextWindow) {
            contextUsage.value = data
          } else if (eventType === 'experiment_run' && typeof data.run_id === 'string') {
            message.experimentRunId = data.run_id
          } else if (eventType === 'ui_request' && ['select', 'confirm', 'input'].includes(data.method)) {
            uiRequest.value = data
            uiResponseError.value = ''
          } else if (eventType === 'ui_resolved' && uiRequest.value?.id === data.id) {
            uiRequest.value = null
            uiResponseError.value = ''
          } else if (eventType === 'error') {
            message.content += String.fromCharCode(10, 10) + '[Service error: ' + (data.error || 'unknown error') + ']'
          } else if (eventType === 'done') {
            settleReply(start)
            run.resumeSession = true
            completed = true
          }
          await run.ctx?.scrollToBottom()
        }
      }
    } catch (e: any) {
      if (e?.name !== 'AbortError' && ticket === generation) {
        startActivePoll(id, ticket)
      }
    } finally {
      attachingTurn = false
      if (ticket === generation) {
        isLlmLoading.value = false
        void refreshContextUsage(id)
        if (attachedTurnId === turnId) attachedTurnId = ''
        run.remoteAttachedTurn = false
        if (completed && attachedByWatch) void reconcileSession(id)
        attachedByWatch = false
      }
    }
  }

  /**
   * A turn belongs to the session, not to one HTTP client. When another tab or
   * browser starts a turn, attach to its event log instead of sending a second
   * prompt (the server still allows only one active turn per session).
   */
  async function checkActiveTurn() {
    if (!run.ctx || run.abortController || restoring.value || terminalView.value || attachingTurn) return
    const id = agentSessionId.value
    if (!id) return
    try {
      const { data: active } = await agentApi.getActiveTurn(id)
      if (id !== agentSessionId.value || run.abortController || !active) return
      if (attachedTurnId === active.turn_id) return
      stopActivePoll()
      attachingTurn = true
      attachedByWatch = true
      await attachActiveTurn(id, generation)
    } catch (e: any) {
      attachingTurn = false
      attachedByWatch = false
    }
  }

  function startTurnWatch() {
    if (turnWatch) return
    void checkActiveTurn()
    turnWatch = setInterval(() => { void checkActiveTurn() }, 2000)
  }

  function stopTurnWatch() {
    if (turnWatch) {
      clearInterval(turnWatch)
      turnWatch = null
    }
    attachingTurn = false
  }

  function newChat() {
    if (isLlmLoading.value) return
    releaseSessionImageCache()
    stopActivePoll()
    run.turnAttachController?.abort()
    run.turnAttachController = null
    generation++
    restoring.value = false
    terminalView.value = false
    run.resumeSession = false
    attachedTurnId = ''
    run.remoteAttachedTurn = false
    attachedByWatch = false
    agentSessionId.value = makeSessionId()
    globalThis.localStorage?.setItem(SESSION_STORAGE_KEY, agentSessionId.value)
    fetchApprovalMode()
    chatHistory.value.splice(1)
    pendingImages.value = []
    pendingTextFiles.value = []
    userInput.value = ''
    contextUsage.value = null
    compacting.value = false
    run.pendingRewind = null
  }

  async function openChat(id: string, follow = false) {
    if ((run.abortController && isLlmLoading.value) || (follow && restoring.value)) return
    if (id !== agentSessionId.value) releaseSessionImageCache()
    stopActivePoll()
    run.turnAttachController?.abort()
    run.turnAttachController = null
    const ticket = ++generation
    if (!follow) restoring.value = true
    try {
      const { data } = await agentApi.readChatSession(id)
      if (ticket !== generation || (run.abortController && isLlmLoading.value)) return
      agentSessionId.value = id
      globalThis.localStorage?.setItem(SESSION_STORAGE_KEY, id)
      fetchApprovalMode()
      terminalView.value = data.source === 'terminal'
      run.resumeSession = true
      run.pendingRewind = null
      attachedTurnId = ''
      run.remoteAttachedTurn = false
      attachedByWatch = false
      applySessionData(data)
      if (!terminalView.value) void refreshContextUsage(id)
      if (data.active) attachActiveTurn(id, ticket)
      if (!follow) {
        userInput.value = ''
        pendingImages.value = []
        pendingTextFiles.value = []
        await run.ctx?.scrollToBottom()
      }
    } finally {
      if (ticket === generation) restoring.value = false
    }
  }


  function releaseSessionImageCache() {
    for (const url of sessionImageCache.values()) {
      try { URL.revokeObjectURL(url); } catch (e: any) { /* already gone */ }
    }
    sessionImageCache.clear()
  }

  async function hydrateSessionImages(messages: any[], sessionId: string) {
    if (typeof agentApi.getSessionImage !== 'function') return
    const jobs = []
    for (const message of messages || []) {
      for (const image of message.images || []) {
        if (image.dataUrl) continue
        if (!Number.isInteger(image.messageIndex) || !Number.isInteger(image.imageIndex)) continue
        const key = `${sessionId}:${image.messageIndex}:${image.imageIndex}`
        if (sessionImageCache.has(key)) {
          image.dataUrl = sessionImageCache.get(key)
          continue
        }
        jobs.push(agentApi.getSessionImage(sessionId, image.messageIndex, image.imageIndex)
          .then(({ data }) => {
            if (sessionId !== agentSessionId.value) return
            const url = URL.createObjectURL(data)
            sessionImageCache.set(key, url)
            image.dataUrl = url
          })
          .catch(() => {}))
      }
    }
    if (jobs.length) await Promise.all(jobs)
  }

  async function fetchApprovalMode() {
    try {
      const { data } = await agentApi.getApprovalMode(agentSessionId.value)
      approvalMode.value = data.mode === 'auto' ? 'auto' : 'ask'
    } catch {
      approvalMode.value = 'ask'
    }
  }

  async function setApprovalMode(mode: 'auto' | 'ask') {
    const { data } = await agentApi.setApprovalMode(agentSessionId.value, mode)
    approvalMode.value = data.mode === 'auto' ? 'auto' : 'ask'
    return approvalMode.value
  }

  function lastUserMessageIndex() {
    for (let index = chatHistory.value.length - 1; index >= 0; index -= 1) {
      if (chatHistory.value[index].role === 'user') return index
    }
    return -1
  }


  async function compactSession() {
    if (isLlmLoading.value || restoring.value || terminalView.value) return
    compacting.value = true
    try {
      const { data } = await agentApi.compactChatSession(agentSessionId.value)
      if (data.usage) contextUsage.value = data.usage
      await refreshContextUsage()
      return data
    } finally {
      compacting.value = false
    }
  }

  return {
    streamReply, settleReply, refreshContextUsage, refreshChatSession, checkActiveTurn, startTurnWatch, stopTurnWatch, newChat, openChat, fetchApprovalMode, setApprovalMode, compactSession, lastUserMessageIndex,
  }
}

export type ChatSession = ReturnType<typeof useChatSession>
