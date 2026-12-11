import axios from 'axios'

import { BACKEND_URL } from './endpoints'

const BASE_URL = `${BACKEND_URL}/api/experiment-runs`
const REQUEST_TIMEOUT_MS = 5000

export type ExperimentRunStatus =
  | 'awaiting_approval'
  | 'queued'
  | 'running'
  | 'succeeded'
  | 'incomplete'
  | 'interrupted'
  | 'cancelled'

export interface ExperimentStep {
  type: string
  title: string
  target_c?: number
  power_w?: number
  duration_sec?: number
  until: { max_sec: number; temp_stable?: boolean; temp_below?: number; temp_at_least?: number }
}

export interface ThermalSpec {
  steps: ExperimentStep[]
  safety: { max_voltage_v: number; max_current_a: number }
  sample_sec?: number
}

export interface ExperimentRun {
  kind?: string
  batch_id?: string
  current_spec?: ThermalSpec
  adjustment?: string
  attempts?: { batch_id: string; reason: string; has_samples?: boolean; adjustment?: string }[]
  run_id: string
  status: ExperimentRunStatus
  phase: string
  plan: {
    kind?: string
    name?: string
    spec?: ThermalSpec
    planned_sec?: number
    criterion?: string
    max_total_sec?: number
    max_attempts?: number
    expected_resistance_ohm?: number[]
    target_c?: number
    max_power_w: number
    max_temp_c: number
    trip_power_w?: number
    device_id?: string
    cam_id: string
    channel: string
    baseline_sec?: number
    ramp_sec: number
    hold_sec: number
    cool_sec?: number
    sample_sec?: number
    criteria?: Record<string, string | number | boolean> | string[]
    devices?: string[]
    safety?: Record<string, number>
    max_duration_sec?: number
    source?: string
  }
  latest?: {
    elapsed_sec: number
    temp_c: number | null
    power_w: number | null
    voltage_v: number | null
    current_a: number | null
    phase: string
    sampled_at?: string
  } | null
  outcome?: {
    holds?: {step: number; target_c: number; steady: boolean; mean_temp_c?: number; mean_power_w?: number; loss_w_per_k?: number; reason: string}[]
    steady?: boolean
    mean_temp_c?: number | null
    mean_power_w?: number | null
    loss_w_per_k?: number | null
    criteria?: Record<string, string | number | boolean> | string[]
    metrics?: Record<string, string | number | boolean | null>
  } | null
  reason?: string | null
  approved_at?: string | null
  output?: {
    state: 'on' | 'off' | 'unknown'
    voltage_v?: number | null
    current_a?: number | null
    observed_at?: string | null
  } | null
  data_url?: string | null
  updated_at: string
}

export interface ExperimentRunSummary {
  run_id: string
  name: string
  status: ExperimentRunStatus | string
  kind: string
  created_at?: string | null
  updated_at?: string | null
  plan_id?: string | null
  campaign_id?: string | null
  candidate_id?: string | null
  outcome?: ExperimentRun['outcome'] & Record<string, unknown>
  reason?: string | null
}

const runUrl = (id: string) => `${BASE_URL}/${encodeURIComponent(id)}`

export const listExperimentRuns = (params: {
  limit?: number
  kind?: string
  status?: string
  plan_id?: string
} = {}) =>
  axios.get<ExperimentRunSummary[]>(BASE_URL, { params, timeout: REQUEST_TIMEOUT_MS })

export const getLatestExperimentRun = () =>
  axios.get<ExperimentRun | null>(`${BASE_URL}/latest`, { timeout: REQUEST_TIMEOUT_MS })

export const getExperimentRun = (id: string) =>
  axios.get<ExperimentRun>(runUrl(id), { timeout: REQUEST_TIMEOUT_MS })

export const approveExperimentRun = (id: string) =>
  axios.post<ExperimentRun>(`${runUrl(id)}/approve`, null, { timeout: REQUEST_TIMEOUT_MS })

export const cancelExperimentRun = (id: string) =>
  axios.post<ExperimentRun>(`${runUrl(id)}/cancel`, null, { timeout: REQUEST_TIMEOUT_MS })

export const retryExperimentRun = (id: string) =>
  axios.post<ExperimentRun>(`${runUrl(id)}/retry`, null, { timeout: REQUEST_TIMEOUT_MS })

export const deleteExperimentRun = (id: string) =>
  axios.delete<{ status: string; run_id: string }>(runUrl(id), { timeout: REQUEST_TIMEOUT_MS })

export const downloadExperimentRunSamples = (id: string, batchId?: string) =>
  axios.get<Blob>(`${runUrl(id)}/samples.csv`, { params: {batch_id: batchId}, responseType: 'blob', timeout: 15000 })

export const listProjectBatches = (planId?: string) =>
  axios.get<{run_id: string; name: string; status: string}[]>(BASE_URL, { params: {plan_id: planId}, timeout: REQUEST_TIMEOUT_MS })

export const getBatchMeasurements = (id: string, batchId?: string) =>
  axios.get<{batch_id: string; points: [number, number | null, number][]}>(runUrl(id) + '/measurements',
    { params: {batch_id: batchId}, timeout: REQUEST_TIMEOUT_MS })
