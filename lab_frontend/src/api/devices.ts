import axios from 'axios'

import { BACKEND_URL } from './endpoints'

const TIMEOUT = 10000

export interface DeviceLease {
  resource: string
  owner: string
  kind: string
  run_id?: string | null
  acquired_at?: string
  expires_at?: string
  note?: string | null
}

export interface DeviceRow {
  device_id: string
  kind: string
  name: string
  connected: boolean | null
  state_label: string
  is_on?: boolean | null
  /** DC only: bound (true). null = view-only (lasers, cameras, instruments). */
  enabled: boolean | null
  active: boolean
  control_eligible?: boolean
  binding_id?: string
  detail?: string
  lease_resource: string
  lease: DeviceLease | null
}

export interface DcCandidate {
  candidate_id: string
  display_name?: string
  profile_id?: string
  kind?: string
  source?: string
  ready: boolean
  reason?: string
  control_eligible?: boolean
  channels?: { id: string; max_voltage_v: number; max_current_a: number }[]
  nameplate?: { text?: string }
  suggested_binding?: Record<string, any>
}

export interface DeviceOverview {
  active_dc: string
  devices: DeviceRow[]
  available: DcCandidate[]
  other_leases: DeviceLease[]
}

export const getDeviceOverview = () =>
  axios.get<DeviceOverview>(`${BACKEND_URL}/api/devices/overview`, { timeout: TIMEOUT })

/** Operator override: release a lease and put the device in its safe state. */
export const releaseLease = (resource: string) =>
  axios.post(`${BACKEND_URL}/api/leases/${encodeURIComponent(resource)}/release`, null, {
    timeout: TIMEOUT, headers: { 'X-Lab-Actor': 'operator' },
  })
