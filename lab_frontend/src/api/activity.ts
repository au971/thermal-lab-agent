import axios from 'axios'

import { BACKEND_URL } from './endpoints'

const TIMEOUT = 10000

export interface ActivityItem {
  id: string
  at: string
  source: 'run_event' | 'agent_event' | 'note' | 'measurement'
  kind: string
  title: string
  summary: string
  actor?: string | null
  run_id?: string | null
  run_name?: string | null
  campaign_id?: string | null
  session_id?: string | null
  status?: string
  detail?: Record<string, any>
  /** Compact view: child runs whose start/finish folded into this item. */
  merged?: { run_id: string; label: string }[]
}

export interface ActivityScope {
  campaign_id?: string | null
  run_id?: string | null
  task_id?: string | null
  session_id?: string | null
  started_at?: string | null
  runs?: string[] | null
  name?: string | null
  status?: string | null
  operator_control?: { by: string; at: string } | null
}

export interface ActivityTimeline {
  scope: ActivityScope
  items: ActivityItem[]
  total: number
}

/** A campaign, one run (with its children) or one user request (task). */
export type ActivityKind = 'campaign' | 'run' | 'task'

const SCOPE_PARAM: Record<ActivityKind, string> = { campaign: 'campaign_id', run: 'run_id', task: 'task_id' }

export const getActivity = (kind: ActivityKind, id: string, limit = 300, view: 'raw' | 'compact' = 'compact') =>
  axios.get<ActivityTimeline>(`${BACKEND_URL}/api/activity`, {
    params: { [SCOPE_PARAM[kind]]: id, limit, view },
    timeout: TIMEOUT,
  })

const base = (kind: 'campaign' | 'run', id: string) => kind === 'campaign'
  ? `${BACKEND_URL}/api/campaigns/${encodeURIComponent(id)}`
  : `${BACKEND_URL}/api/experiment-runs/${encodeURIComponent(id)}`

/** Operator takeover: pause it and keep the agent out until handed back. */
export const takeOver = (kind: 'campaign' | 'run', id: string) =>
  axios.post(`${base(kind, id)}/takeover`, null, { timeout: TIMEOUT })

export const handBack = (kind: 'campaign' | 'run', id: string) =>
  axios.post(`${base(kind, id)}/handback`, null, { timeout: TIMEOUT })

/** Pause / resume / stop a protocol run at its checkpoints. */
export const runCommand = (runId: string, action: 'pause' | 'resume' | 'stop') =>
  axios.post(`${BACKEND_URL}/api/protocols/${encodeURIComponent(runId)}/command`, { action }, { timeout: TIMEOUT })
