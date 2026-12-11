import { createChatState, type ChatStreamContext } from './chat/chatState'
import { useChatSend } from './chat/useChatSend'
import { useChatSession } from './chat/useChatSession'
import { useChatUiRequest } from './chat/useChatUiRequest'

export type { ChatImage, ChatMessage, ChatStreamContext, ChatToolCall } from './chat/chatState'

// The chat panel's state and actions. It is assembled from three parts that
// share one state (chat/chatState.ts): the session (open / restore / follow a
// running turn), sending and streaming a turn, and answering a tool's question.
export function useChatStream() {
  const state = createChatState()
  const session = useChatSession(state)
  const send = useChatSend(state, session)
  const ui = useChatUiRequest(state)

  const setChatContext = (c: ChatStreamContext) => { state.run.ctx = c }

  session.fetchApprovalMode()

  return {
    userInput: state.userInput,
    isLlmLoading: state.isLlmLoading,
    chatHistory: state.chatHistory,
    agentSessionId: state.agentSessionId,
    terminalView: state.terminalView,
    restoring: state.restoring,
    approvalMode: state.approvalMode,
    fetchApprovalMode: session.fetchApprovalMode,
    setApprovalMode: session.setApprovalMode,
    newChat: session.newChat,
    openChat: session.openChat,
    pendingImages: state.pendingImages,
    pendingTextFiles: state.pendingTextFiles,
    uiRequest: state.uiRequest,
    uiResponsePending: state.uiResponsePending,
    uiResponseError: state.uiResponseError,
    sendChatMessage: send.sendChatMessage,
    abortAgent: send.abortAgent,
    respondToUi: ui.respondToUi,
    setChatContext,
    compacting: state.compacting,
    contextUsage: state.contextUsage,
    compactSession: session.compactSession,
    retryLastTurn: send.retryLastTurn,
    editLastTurn: send.editLastTurn,
    refreshContextUsage: session.refreshContextUsage,
    refreshChatSession: session.refreshChatSession,
    startTurnWatch: session.startTurnWatch,
    stopTurnWatch: session.stopTurnWatch,
    checkActiveTurn: session.checkActiveTurn,
  }
}
