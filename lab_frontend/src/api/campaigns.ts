import axios from 'axios'

import { BACKEND_URL } from './endpoints'

const BASE_URL = `${BACKEND_URL}/api/campaigns`
const TIMEOUT = 15000

export type CampaignStatus =
  | 'draft' | 'approved' | 'running' | 'paused' | 'completed' | 'stopped' | 'failed'

export interface CampaignSummary {
  campaign_id: string
  name: string
  status: CampaignStatus
  best?: { value: number; candidate_id?: string } | null
  candidate_count?: number
  manual?: boolean
  objective_metric?: string
  budget?: { max_runs?: number; max_total_sec?: number }
  parent_campaign_id?: string | null
  created_at?: string
  updated_at?: string
}

export interface CampaignDetail extends CampaignSummary {
  description?: string | null
  manifest: {
    objective: { metric?: string; direction?: string; terms?: unknown[]; [key: string]: unknown }
    variables?: { name: string; type?: string; lower?: number; upper?: number; unit?: string }[]
    constraints?: Record<string, unknown>[]
    budget: { max_runs: number; max_total_sec?: number; used_runs?: number; remaining_runs?: number; elapsed_sec?: number; remaining_sec?: number | null; skipped_proposals?: number }
    template?: { kind?: string; safety?: Record<string, number>; [key: string]: unknown }
    autonomy?: { approval?: string; agent_wait_timeout_sec?: number }
    [key: string]: unknown
  }
  candidates?: {
    candidate_id: string
    status: string
    parameters: Record<string, unknown>
    run_id?: string | null
    observation?: {
      valid?: boolean
      metrics?: Record<string, number>
      run_status?: string | null
      failure_class?: string | null
      failure_detail?: unknown
      reason?: string | null
      predicted?: Record<string, unknown> | null
    } | null
    updated_at?: string
  }[]
  counters?: { runs_started?: number; runs_completed?: number; runs_failed?: number }
  failure_kind?: string | null
  failure_reason?: string | null
  completion_reason?: string | null
  replan?: { status?: string; campaign_id?: string; reason?: string; rationale?: string[]; warnings?: string[] } | null
  events?: { at: string; type: string; detail?: Record<string, unknown> }[]
  created_at?: string
  updated_at?: string
}

export interface CampaignReport {
  campaign_id: string
  status: CampaignStatus
  best?: { value: number; candidate_id?: string } | null
  budget: {
    max_runs: number
    max_total_sec?: number
    used_runs: number
    skipped_proposals: number
    remaining_runs: number
    elapsed_sec?: number
    remaining_sec?: number | null
  }
  candidate_status?: Record<string, number>
  ranked_candidates?: {
    candidate_id: string
    value: number
    parameters: Record<string, unknown>
    run_id?: string | null
  }[]
  failures?: { candidate_id: string; failure_class?: string | null; parameters?: Record<string, unknown> }[]
  skipped?: { candidate_id: string; reason?: string; predicted?: Record<string, unknown> }[]
  replan?: CampaignDetail['replan']
  audit?: { passed?: boolean; issues?: string[]; checks?: Record<string, unknown> }
  failure_kind?: string | null
  failure_reason?: string | null
  recent_events?: { at: string; type: string; detail?: Record<string, unknown> }[]
}

export const listCampaigns = (params?: { status?: string; limit?: number }) =>
  axios.get<{ campaigns: CampaignSummary[] }>(BASE_URL, { params, timeout: TIMEOUT })

export const getCampaign = (campaignId: string) =>
  axios.get<CampaignDetail>(`${BASE_URL}/${encodeURIComponent(campaignId)}`, { timeout: TIMEOUT })

export const getCampaignReport = (campaignId: string) =>
  axios.get<CampaignReport>(`${BASE_URL}/${encodeURIComponent(campaignId)}/report`, { timeout: TIMEOUT })

export const campaignAction = (campaignId: string, action: 'approve' | 'start' | 'pause' | 'resume' | 'stop') =>
  axios.post<CampaignDetail>(`${BASE_URL}/${encodeURIComponent(campaignId)}/${action}`, null, { timeout: TIMEOUT })

export const getCampaignBundle = (campaignId: string) =>
  axios.get(`${BASE_URL}/${encodeURIComponent(campaignId)}/bundle`, {
    responseType: 'blob', timeout: 120000,
  })

export const deleteCampaign = (campaignId: string) =>
  axios.delete(`${BASE_URL}/${encodeURIComponent(campaignId)}`, { timeout: TIMEOUT })
