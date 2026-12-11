import { nextTick } from 'vue'
import * as agentApi from '../../api/agent'
import {
  addToolCall, finishToolCall, SESSION_STORAGE_KEY, type ChatState,
} from './chatState'
import type { ChatSession } from './useChatSession'

// Sending a turn: post the message (with attachments) and stream the reply
// (text, thinking, tool calls, UI questions); retry / edit the last turn; stop.
export function useChatSend(state: ChatState, session: ChatSession) {
  const { userInput, isLlmLoading, chatHistory, agentSessionId, terminalView, restoring, approvalMode, compacting, contextUsage, pendingImages, pendingTextFiles, uiRequest, uiResponseError, run } = state
  const { streamReply, settleReply, refreshContextUsage, checkActiveTurn, lastUserMessageIndex } = session

  const sendChatMessage = async () => {
    if (!run.ctx || restoring.value || terminalView.value) return
    globalThis.localStorage?.setItem(SESSION_STORAGE_KEY, agentSessionId.value)

    const context = run.ctx
    const hasAttachments = pendingImages.value.length > 0 || pendingTextFiles.value.length > 0
    if (!userInput.value.trim() && !hasAttachments) return

    // Close the race where another tab started a turn less than one watcher
    // interval ago: attach it before sending a second prompt.
    if (!isLlmLoading.value) {
      await checkActiveTurn()
      if (isLlmLoading.value) {
        chatHistory.value.push({
          role: 'ai',
          content: 'Attached to the response already running in another client. Your message was not sent.',
          modelLabel: 'Lab Agent',
        })
        await run.ctx?.scrollToBottom(true)
        return
      }
    }

    // The agent can be blocked for a long time (e.g. waiting for a run to
    // finish). Let the user interrupt by simply typing and sending: abort the
    // current turn first, wait for it to settle, then send the new message.
    if (isLlmLoading.value) {
      if (run.remoteAttachedTurn) {
        chatHistory.value.push({
          role: 'ai',
          content: 'Another client is running this conversation. Wait for it to finish, or press Stop to interrupt it.',
          modelLabel: 'Lab Agent',
        })
        await run.ctx?.scrollToBottom(true)
        return
      }
      await abortAgent()
      for (let i = 0; i < 30 && isLlmLoading.value; i++) {
        await new Promise((r) => setTimeout(r, 100))
      }
    }
    run.remoteAttachedTurn = false

    if (run.pendingRewind) {
      try {
        await agentApi.rewindChatSession(agentSessionId.value)
      } catch (e: any) {
        const detail = e.response?.data?.error || e.message || 'Could not rewind the conversation.'
        chatHistory.value.push({ role: 'ai', content: `[Could not retry: ${detail}]`, modelLabel: 'Lab Agent' })
        run.pendingRewind = null
        return
      }
      chatHistory.value.splice(run.pendingRewind.index)
      run.pendingRewind = null
    }

    const text = userInput.value.trim() || 'Analyze the attached content.'
    let fullPrompt = text
    if (pendingTextFiles.value.length) {
      fullPrompt += '\n\n' + pendingTextFiles.value.map(f => `[Attached file: ${f.name}]\n${f.content}`).join('\n\n')
    }
    const images = pendingImages.value.map(i => ({ data: i.data, mimeType: i.mimeType }))
    const messageImages = pendingImages.value.map(i => ({
      mimeType: i.mimeType, dataUrl: `data:${i.mimeType};base64,${i.data}`,
    }))

    chatHistory.value.push({ role: 'user', content: text, images: messageImages.length ? messageImages : undefined })
    userInput.value = ''
    isLlmLoading.value = true
    pendingImages.value = []
    pendingTextFiles.value = []

    await context.scrollToBottom(true)

    const firstReply = chatHistory.value.push({ role: 'ai', content: '', modelLabel: context.selectedModel.value?.modelId || context.selectedModel.value?.name || 'Lab Agent' }) - 1
    const replyFor = streamReply(firstReply)
    let message = chatHistory.value[firstReply]
    await context.scrollToBottom()

    const controller = new AbortController()
    run.abortController = controller

    try {
      const response = await fetch(context.AGENT_API_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: controller.signal,
        body: JSON.stringify({
          prompt: fullPrompt,
          provider: context.selectedModel.value?.provider,
          modelId: context.selectedModel.value?.modelId,
          sessionId: agentSessionId.value,
          permissionMode: approvalMode.value,
          resume: run.resumeSession,
          images,
          currentPlanId: context.currentPlanId.value,
          currentPlanName: context.planList.value.find(p => p.id === context.currentPlanId.value)?.name || ''
        })
      })

      if (!response.ok) {
        throw new Error(`HTTP error! Status code: ${response.status}`)
      }

      const reader = response.body!.getReader()
      const decoder = new TextDecoder('utf-8')
      let buffer = ''

      while (true) {
        const { done, value } = await reader.read()
        if (done) break

        buffer += decoder.decode(value, { stream: true })

        const blocks = buffer.split('\n\n')
        buffer = blocks.pop() || ''

        for (const block of blocks) {
          if (!block.trim()) continue

          let eventType = 'text_delta'
          let data: any = {}

          block.split('\n').forEach(line => {
            if (line.startsWith('event: ')) {
              eventType = line.replace('event: ', '').trim()
            }
            if (line.startsWith('data: ')) {
              try {
                data = JSON.parse(line.replace('data: ', '').trim())
              } catch (err) {
                data = { raw: line.replace('data: ', '').trim() }
              }
            }
          })

          message = replyFor(eventType, data)
          if (eventType === 'thinking_start' || eventType === 'thinking_delta') {
            message.isThinking = true
            if (typeof data.delta === 'string' && data.delta) {
              message.thinking = (message.thinking || '') + data.delta
            }
          }
          else if (eventType === 'model' && data.model) {
            message.modelLabel = data.model
          }
          else if (eventType === 'text_delta' && typeof data.delta === 'string' && data.delta) {
            message.content += data.delta
            await context.scrollToBottom()
          }

          else if (eventType === 'tool_start') {
            addToolCall(message, data)
            await context.scrollToBottom()
          }

          else if (eventType === 'tool_end') {
            finishToolCall(message, data)
            if (data.imageUrl) {
              message.content += `\n\n[[IMG:${data.imageUrl}]]\n`
            }
            await context.scrollToBottom()
          }

          else if (eventType === 'compaction_start') {
            compacting.value = true
            await context.scrollToBottom()
          }

          else if (eventType === 'compaction_end') {
            compacting.value = false
            void refreshContextUsage()
            await context.scrollToBottom()
          }

          else if (eventType === 'context_usage' && data.contextWindow) {
            contextUsage.value = data
          }

          else if (eventType === 'done') {
            run.resumeSession = true
            if (run.abortController === controller) isLlmLoading.value = false
            void refreshContextUsage()
          }

          else if (eventType === 'error') {
            message.content += `\n\n[Service error: ${data.error || 'unknown error'}]`
            await context.scrollToBottom()
          }

          else if (eventType === 'experiment_run' && typeof data.run_id === 'string') {
            if (!chatHistory.value.some(message => message.experimentRunId === data.run_id)) {
              message.experimentRunId = data.run_id
            }
            await context.scrollToBottom()
          }

          else if (eventType === 'ui_request' && run.abortController === controller
              && ['select', 'confirm', 'input'].includes(data.method)) {
            uiRequest.value = data
            uiResponseError.value = ''
            await context.scrollToBottom()
          }

          else if (eventType === 'ui_resolved' && uiRequest.value?.id === data.id) {
            uiRequest.value = null
            uiResponseError.value = ''
          }
          if (message.isThinking && ['thinking_end', 'text_delta', 'tool_start', 'ui_request', 'error', 'done'].includes(eventType)) {
            message.isThinking = false
          }
        }
      }
    } catch (e: any) {
      if (e.name === 'AbortError') {
        message.content += '\n\n[Stopped]'
      } else {
        console.error('[SSE Error]', e)
        message.content += `\n\n[Network error: cannot reach backend Agent service - ${e.message}]`
      }
    } finally {
      if (run.abortController === controller) {
        settleReply(firstReply)
        run.abortController = null
        isLlmLoading.value = false
        compacting.value = false
        uiRequest.value = null
        uiResponseError.value = ''
        await context.scrollToBottom()
        nextTick(() => { context.chatInputRef.value?.focus() })
      }
    }
  }

  function restoreMessageImages(index: number) {
    const images = chatHistory.value[index].images || []
    pendingImages.value = images.map((image) => {
      const dataUrl = image.dataUrl!
      const comma = dataUrl.indexOf(',')
      const data = comma >= 0 ? dataUrl.slice(comma + 1) : dataUrl
      return {
        data,
        mimeType: image.mimeType,
        size: Math.floor(data.length * 3 / 4),
      }
    })
  }

  async function retryLastTurn() {
    if (isLlmLoading.value || restoring.value || terminalView.value) return
    const index = lastUserMessageIndex()
    if (index < 0) return
    const text = chatHistory.value[index].content
    if (!text.trim()) return
    run.pendingRewind = { index }
    restoreMessageImages(index)
    userInput.value = text
    await sendChatMessage()
  }

  async function editLastTurn() {
    if (isLlmLoading.value || restoring.value || terminalView.value) return
    const index = lastUserMessageIndex()
    if (index < 0) return
    const text = chatHistory.value[index].content
    if (!text.trim()) return
    run.pendingRewind = { index }
    restoreMessageImages(index)
    userInput.value = text
    await nextTick()
    run.ctx?.chatInputRef.value?.focus()
  }

  const abortAgent = async () => {
    run.abortController?.abort()
    run.turnAttachController?.abort()
    run.turnAttachController = null
    try {
      await agentApi.stopActive(agentSessionId.value)
    } catch (e) {
      console.error('[Stop active work]', e)
    }
  }

  return { sendChatMessage, retryLastTurn, editLastTurn, abortAgent }
}
