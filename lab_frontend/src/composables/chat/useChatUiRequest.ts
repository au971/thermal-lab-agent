import * as agentApi from '../../api/agent'
import type { ChatState } from './chatState'

// Human-in-the-loop questions (select / confirm / input) a tool raises via
// ctx.ui.*: shown as a card in the chat until the user answers.
export function useChatUiRequest(state: ChatState) {
  const { agentSessionId, uiRequest, uiResponsePending, uiResponseError } = state

  const respondToUi = async (payload: agentApi.AgentUiReply) => {
    const req = uiRequest.value
    if (!req || uiResponsePending.value) return
    const id = req.id
    uiResponsePending.value = true
    uiResponseError.value = ''
    try {
      const response = await agentApi.respondAgentUi(agentSessionId.value, id, payload)
      if (response.data?.status !== 'ok') throw new Error('The question is no longer waiting for an answer.')
      if (uiRequest.value?.id === id) uiRequest.value = null
    } catch (e: any) {
      if (uiRequest.value?.id === id) {
        const detail = e.response?.data?.detail ?? e.response?.data?.error
        uiResponseError.value = typeof detail === 'string' ? detail : e.message || 'Could not submit your answer.'
      }
    } finally {
      uiResponsePending.value = false
    }
  }

  return { respondToUi }
}
