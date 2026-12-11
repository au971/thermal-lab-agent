import axios from 'axios'

import { AGENT_URL } from './endpoints'

const BASE_URL = AGENT_URL

export const getAgentModels = () => axios.get(`${BASE_URL}/api/agent/models`)

export const getAgentProviders = () => axios.get(`${BASE_URL}/api/agent/providers`)

export type ApprovalMode = 'auto' | 'ask'

export const getApprovalMode = (sessionId: string) =>
  axios.get(`${BASE_URL}/api/agent/approval-mode`, { params: { sessionId } })

export const setApprovalMode = (sessionId: string, mode: ApprovalMode) =>
  axios.post(`${BASE_URL}/api/agent/approval-mode`, { sessionId, mode })

export const saveAgentProviders = (providers: unknown[]) =>
  axios.post(`${BASE_URL}/api/agent/providers`, { providers })

export const getActiveTurn = (sessionId: string) =>
  axios.get(`${BASE_URL}/api/agent/turns/active`, { params: { sessionId } })

export const getTurn = (turnId: string) =>
  axios.get(`${BASE_URL}/api/agent/turns/${encodeURIComponent(turnId)}`)

export const stopActive = (sessionId: string, campaignId?: string, runId?: string) =>
  axios.post(`${BASE_URL}/api/agent/stop-active`, { sessionId, campaignId, runId }, { timeout: 20000 })

export const abortAgent = (sessionId: string) =>
  axios.post(`${BASE_URL}/api/agent/abort`, { sessionId })

export interface AgentUiReply {
  value?: string
  other_value?: string
  confirmed?: boolean
  cancelled?: boolean
}

export const respondAgentUi = (sessionId: string, id: string, payload: AgentUiReply) =>
  axios.post(`${BASE_URL}/api/agent/ui-response`, { sessionId, id, ...payload }, { timeout: 8000 })


export const listChatSessions = (limit = 50, offset = 0) =>
  axios.get(BASE_URL + '/api/agent/sessions', { params: { limit, offset } })
export const readChatSession = (id: string) => axios.get(BASE_URL + '/api/agent/sessions/' + encodeURIComponent(id))
export const getSessionImage = (id: string, messageIndex: number, imageIndex: number) =>
  axios.get(BASE_URL + '/api/agent/sessions/' + encodeURIComponent(id)
    + `/images/${messageIndex}/${imageIndex}`, { responseType: 'blob' })
export const exportChatSession = (id: string) =>
  axios.get(BASE_URL + '/api/agent/sessions/' + encodeURIComponent(id) + '/export',
    { responseType: 'blob', timeout: 120000 })
export const deleteChatSession = (id: string) => axios.delete(BASE_URL + '/api/agent/sessions/' + encodeURIComponent(id))
export const renameChatSession = (id: string, name: string) =>
  axios.patch(BASE_URL + '/api/agent/sessions/' + encodeURIComponent(id), { name })
export const rewindChatSession = (id: string) =>
  axios.post(BASE_URL + '/api/agent/sessions/' + encodeURIComponent(id) + '/rewind', {}, { timeout: 20000 })
export const getContextUsage = (sessionId: string) =>
  axios.get(BASE_URL + '/api/agent/context-usage', { params: { sessionId } })
export const compactChatSession = (sessionId: string) =>
  axios.post(BASE_URL + '/api/agent/compact', { sessionId }, { timeout: 180000 })
