import axios from 'axios'

import { BACKEND_URL } from './endpoints'

const BASE_URL = BACKEND_URL

export interface ExperimentToggleParams {
  run: boolean
  plan_id: string
  cam_id: string | string[]
  channel?: string
}

export interface ExperimentStartBody {
  heat_duration_sec: number
  cool_duration_sec: number
  sample_interval_sec: number
  start_mode: string
  data_labels: string[]
}

export const toggleExperiment = (params: ExperimentToggleParams, body?: ExperimentStartBody) =>
  axios.post(`${BASE_URL}/api/experiment/toggle`, body, {
    params: {
      run: String(params.run),
      plan_id: String(params.plan_id),
      cam_id: String(params.cam_id),
      channel: params.channel
    }
  })

export const getExperimentStatus = () => axios.get(`${BASE_URL}/api/experiment/status`)
export const stopVlmMonitor = () => axios.post(`${BASE_URL}/api/vlm/monitor/stop`)

export interface EmailSettings {
  provider: 'resend' | 'smtp' | 'webhook'
  defaultTo: string
  recipients: { name: string; email: string }[]
  selectedRecipients: string[]
  resend: { from: string; apiKeyConfigured: boolean; apiKey?: string; clearApiKey?: boolean }
  smtp: {
    host: string; port: number; secure: boolean; user: string; from: string
    passwordConfigured: boolean; pass?: string; clearPass?: boolean
  }
  webhook: { url: string; tokenConfigured: boolean; token?: string; clearToken?: boolean }
  configured: boolean
}

/** What a save sends: any subset, with partial provider blocks. */
export type EmailSettingsUpdate = Partial<Omit<EmailSettings, 'resend' | 'smtp' | 'webhook'>> & {
  resend?: Partial<EmailSettings['resend']>
  smtp?: Partial<EmailSettings['smtp']>
  webhook?: Partial<EmailSettings['webhook']>
}

export const getEmailSettings = () => axios.get<EmailSettings>(`${BASE_URL}/api/email/settings`)
export const saveEmailSettings = (payload: EmailSettingsUpdate) =>
  axios.put<EmailSettings>(`${BASE_URL}/api/email/settings`, payload)
export const testEmailSettings = (to?: string) =>
  axios.post(`${BASE_URL}/api/email/test`, to ? { to } : {}, { timeout: 60000 })

export const getVlmSettings = () => axios.get(`${BASE_URL}/api/experiment/settings/vlm`)

export const getVlmModels = (provider?: string) => axios.get(`${BASE_URL}/api/experiment/vlm/models`, { params: { provider } })

export interface VlmSettingsPayload {
  providers?: { id: string; base_url: string; api: string; api_key?: string }[]
  provider?: string
  model_id?: string
  base_url?: string
  api_key?: string
  api?: string
}

export const setVlmSettings = (payload: VlmSettingsPayload) =>
  axios.post(`${BASE_URL}/api/experiment/settings/vlm`, payload)

export const getTempControlStatus = () => axios.get(`${BASE_URL}/api/temp-control/status`)

export const getLiveTemperatures = () =>
  axios.get<{ temperatures: Record<string, number | null> }>(
    `${BASE_URL}/api/temp-control/live-temperatures`, { timeout: 4000 },
  )

export const stopTempControl = () => axios.post(`${BASE_URL}/api/temp-control/stop`)

export const downloadBatch = (folder: string, planId: string, elapsedMode: string) =>
  axios.get(`${BASE_URL}/api/experiment/batch/${folder}/download`, {
    params: { plan_id: planId, elapsed_mode: elapsedMode },
    responseType: 'blob'
  })

export const getBatchDownloadUrl = (folder: string, planId: string, elapsedMode: string) =>
  `${BASE_URL}/api/experiment/batch/${folder}/download?plan_id=${planId}&elapsed_mode=${elapsedMode}&token=${window.__LAB_OS_TOKEN__ || ''}`

export const deleteBatch = (folder: string, planId: string) =>
  axios.delete(`${BASE_URL}/api/experiment/batch/${folder}`, { params: { plan_id: planId } })

export const getPowerStatus = (channel: string) =>
  axios.get(`${BASE_URL}/api/power/status/${channel}`)

export interface PowerWritePayload {
  channel: string
  voltage: number
  current: number
  is_on: boolean
}

export const writePower = (payload: PowerWritePayload) =>
  axios.post(`${BASE_URL}/api/power/write`, payload)

export interface PowerChannel {
  id: string
  label: string
  max_voltage_v: number
  max_current_a: number
  max_power_w?: number | null
  voltage_step_v: number
  current_step_a: number
  voltage_precision: number
  current_precision: number
  readback: string[]
}

export interface PowerDevice {
  id: string
  device_id?: string
  binding_id?: string
  name: string
  connected: boolean
  is_on: boolean
  active?: boolean
  probed?: boolean
  capabilities: Record<string, any>
  channels?: PowerChannel[]
  nameplate?: { text?: string; source?: string; [key: string]: any }
  control_eligible?: boolean
  runtime?: Record<string, any>
}

export interface PowerBindingCandidate {
  candidate_id: string
  ready: boolean
  reason?: string
  source: string
  display_name: string
  title?: string
  runtime?: Record<string, any>
  channels?: PowerChannel[]
  nameplate?: Record<string, any>
  control_eligible?: boolean
  profile_id?: string
  proposal_id?: string
  kind?: string
  limits?: Record<string, any>
  suggested_binding?: Record<string, any>
}

export const getPowerDevices = () => axios.get<{ active: string; devices: PowerDevice[] }>(`${BASE_URL}/api/power/devices`)

export const selectPowerDevice = (device_id: string) =>
  axios.post(`${BASE_URL}/api/power/device`, { device_id })

export const getPowerBindings = () => axios.get<{
  active: string
  bindings: PowerDevice[]
  available: PowerBindingCandidate[]
}>(`${BASE_URL}/api/power/bindings`)

export const createPowerBinding = (binding: Record<string, any>) =>
  axios.post(`${BASE_URL}/api/power/bindings`, binding)

export const deletePowerBinding = (binding_id: string) =>
  axios.delete(`${BASE_URL}/api/power/bindings/${encodeURIComponent(binding_id)}`)

export const getLaserStatus = () => axios.get(`${BASE_URL}/api/laser/status`)

export const toggleLaser = (state: boolean) =>
  axios.post(`${BASE_URL}/api/laser/toggle`, null, { params: { state } })

export const getJasperStatus = () => axios.get(`${BASE_URL}/api/lasers/jasper/status`)

export const setJasperShutter = (state: 'open' | 'close', confirm = false) =>
  axios.post(`${BASE_URL}/api/lasers/jasper/shutter`, null, { params: { state, confirm } })

export const setJasperPower = (power_w: number) =>
  axios.post(`${BASE_URL}/api/lasers/jasper/power`, { power_w })

export const emergencyStopLasers = () => axios.post(`${BASE_URL}/api/lasers/emergency_stop`)

export const probeVideo = () => axios.get(`${BASE_URL}/api/video/probe`)

export const getVideoStatus = () => axios.get(`${BASE_URL}/api/video/status`)

export interface VideoToggleParams {
  cam_id: string
  run: boolean
}

export const toggleVideo = (params: VideoToggleParams) =>
  axios.get(`${BASE_URL}/api/video/toggle`, { params })

export const getVideoRotations = () => axios.get(`${BASE_URL}/api/video/rotations`)

export const setVideoRotation = (params: { cam_id: string; rotation: number }) =>
  axios.post(`${BASE_URL}/api/video/rotation`, null, { params })

export const getVideoNames = () => axios.get(`${BASE_URL}/api/video/names`)

export const setVideoName = (params: { cam_id: string; name: string }) =>
  axios.post(`${BASE_URL}/api/video/name`, null, { params })

export const getVideoUnits = () => axios.get(`${BASE_URL}/api/video/units`)

export const setVideoUnit = (params: { cam_id: string; unit: string }) =>
  axios.post(`${BASE_URL}/api/video/unit`, null, { params })

export interface VideoFrameParams {
  cam_id: string
  cols: number
}

export const getVideoFrame = (params: VideoFrameParams) =>
  axios.get(`${BASE_URL}/api/video/frame`, { params, responseType: 'blob' })

export const getPlans = () => axios.get(`${BASE_URL}/api/plans`)

export const getPlanData = (id: string) =>
  axios.get(`${BASE_URL}/api/plans/${encodeURIComponent(id)}/data`)

export const getPlanLatestRun = (id: string) =>
  axios.get(`${BASE_URL}/api/plans/${encodeURIComponent(id)}/latest-run`)

export const createPlan = (payload: { name: string }) =>
  axios.post(`${BASE_URL}/api/plans/create`, payload)

export const renamePlan = (id: string, newName: string) =>
  axios.post(`${BASE_URL}/api/plans/${encodeURIComponent(id)}/rename`, null, {
    params: { new_name: newName }
  })

export const deletePlan = (id: string) =>
  axios.delete(`${BASE_URL}/api/plans/${encodeURIComponent(id)}`)

export const exportPlanProject = (id: string, elapsedMode: string) =>
  axios.get(`${BASE_URL}/api/plans/${encodeURIComponent(id)}/export-project`, {
    params: { elapsed_mode: elapsedMode },
    responseType: 'blob'
  })

export const setPlanTags = (id: string, payload: { tags: string[] }) =>
  axios.post(`${BASE_URL}/api/plans/${encodeURIComponent(id)}/tags`, payload)

export const syncPlanLabels = (id: string, payload: Record<string, string>) =>
  axios.post(`${BASE_URL}/api/plans/${encodeURIComponent(id)}/sync-labels`, payload)

export interface PlanDefaultsPayload {
  manual_start_mode?: string
  heat_duration_sec: number
  cool_duration_sec: number
  sample_interval_sec: number
  start_mode: string
}

export const getPlanDefaults = (id: string) =>
  axios.get(`${BASE_URL}/api/plans/${encodeURIComponent(id)}/defaults`)

export const setPlanDefaults = (id: string, payload: PlanDefaultsPayload) =>
  axios.post(`${BASE_URL}/api/plans/${encodeURIComponent(id)}/defaults`, payload)

export const setPlanColumns = (id: string, payload: { columns: string[] }) =>
  axios.post(`${BASE_URL}/api/plans/${encodeURIComponent(id)}/columns`, payload)
