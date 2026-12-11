import axios from 'axios'

import { BACKEND_URL } from './endpoints'

const BASE_URL = `${BACKEND_URL}/api/agent-events`

export interface AgentEvent {
  id: number
  kind: string
  session_id: string | null
  status: string
  handled: boolean
  created_at: string
  payload: Record<string, any>
  note?: string | null
}

/** Events that found no chat session to wake (the UI fallback). */
export const listInboxEvents = () =>
  axios.get<{ events: AgentEvent[] }>(BASE_URL, { params: { status: 'inbox', limit: 50 } })

export const routeAgentEvent = (id: number, sessionId: string) =>
  axios.post<AgentEvent>(`${BASE_URL}/${id}/route`, { session_id: sessionId })

export const dismissAgentEvent = (id: number) =>
  axios.post<AgentEvent>(`${BASE_URL}/${id}/dismiss`, {})

/** Window event the UI bridge fires when the backend reports an inbox change. */
export const INBOX_CHANGED_EVENT = 'lab-agent-inbox'
