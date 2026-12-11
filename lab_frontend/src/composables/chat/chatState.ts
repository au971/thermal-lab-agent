import { ref, type Ref } from 'vue'

// Shared state of one chat: the reactive values every part reads, and the
// mutable run handles (abort controllers, pending rewind, page context) that
// the session and send parts hand to each other.

export interface ChatStreamContext {
  scrollToBottom: (force?: boolean) => Promise<void>
  selectedModel: Ref<any>
  currentPlanId: Ref<string>
  planList: Ref<any[]>
  chatInputRef: Ref<any>
  AGENT_API_URL: string
}

export interface ChatImage {
  mimeType: string
  dataUrl?: string
  messageIndex?: number
  imageIndex?: number
}

export interface ChatToolCall {
  id: string
  name: string
  command?: string
  status: 'running' | 'ok' | 'error' | 'unknown' | 'cancelled' | 'approved' | 'modified' | 'success'
  contentOffset?: number
  durationMs?: number
  result?: string
  error?: string
  imageUrl?: string
}

export interface ChatMessage {
  role: string
  content: string
  hardwareStatus?: { power: string; laser: string; cameraIds: string[] | null; cameraMode: string }
  thinking?: string
  isThinking?: boolean
  modelLabel?: string
  experimentRunId?: string
  livePlaceholder?: boolean
  startsTurn?: boolean
  images?: ChatImage[]
  tools?: ChatToolCall[]
}

export function addToolCall(message: ChatMessage, data: any) {
  if (!message.tools) message.tools = []
  const id = data.id || `tool_${Date.now()}`
  if (message.tools.some(tool => tool.id === id)) return
  message.tools.push({
    id, name: data.toolName || 'tool', command: data.command || '',
    status: 'running', contentOffset: message.content.length,
  })
}

export function finishToolCall(message: ChatMessage, data: any) {
  const tool = message.tools?.find(item => item.id === data.id)
  if (!tool) return
  tool.status = data.error ? 'error' : (data.status ?? 'ok')
  tool.durationMs = typeof data.durationMs === 'number' ? data.durationMs : undefined
  tool.result = typeof data.result === 'string' ? data.result : undefined
  tool.error = typeof data.error === 'string' ? data.error : undefined
  tool.imageUrl = typeof data.imageUrl === 'string' ? data.imageUrl : undefined
}

export interface AgentUiRequest {
  id: string
  method: 'select' | 'confirm' | 'input'
  title?: string
  options?: string[]
  message?: string
  placeholder?: string
  question_options?: { label: string; description: string }[]
  other_label?: string
  other_placeholder?: string
  submit_label?: string
}


export interface ChatRun {
  resumeSession: boolean
  turnAttachController: AbortController | null
  remoteAttachedTurn: boolean
  abortController: AbortController | null
  pendingRewind: { index: number } | null
  ctx: ChatStreamContext | null
}

export const SESSION_STORAGE_KEY = 'lab-os.pi.session'
export const makeSessionId = () => 'web-' + Array.from(crypto.getRandomValues(new Uint32Array(4)), n => n.toString(16).padStart(8, '0')).join('')

export function createChatState() {
  return {
    userInput: ref(''),
    isLlmLoading: ref(false),
    chatHistory: ref<ChatMessage[]>([
      { role: 'hardware', content: 'Detecting hardware…' }
    ]),
    agentSessionId: ref(globalThis.localStorage?.getItem(SESSION_STORAGE_KEY) || makeSessionId()),
    terminalView: ref(false),
    restoring: ref(false),
    approvalMode: ref<'auto' | 'ask'>('ask'),
    compacting: ref(false),
    contextUsage: ref<{ tokens: number | null; contextWindow: number; percent: number | null } | null>(null),
    pendingImages: ref<{ data: string; mimeType: string; size?: number }[]>([]),
    pendingTextFiles: ref<{ name: string; content: string; size?: number }[]>([]),
    uiRequest: ref<AgentUiRequest | null>(null),
    uiResponsePending: ref(false),
    uiResponseError: ref(''),
    run: {
      resumeSession: false, turnAttachController: null, remoteAttachedTurn: false,
      abortController: null, pendingRewind: null, ctx: null,
    } as ChatRun,
  }
}

export type ChatState = ReturnType<typeof createChatState>
