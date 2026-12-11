import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import ElementPlus, { ElMessageBox } from 'element-plus'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import DevicesPanel from './DevicesPanel.vue'
import { createPowerBinding, deletePowerBinding, selectPowerDevice } from '../api/backend'
import { getDeviceOverview, releaseLease } from '../api/devices'

vi.mock('../api/backend', () => ({
  createPowerBinding: vi.fn(async () => ({ data: {} })),
  deletePowerBinding: vi.fn(async () => ({ data: {} })),
  selectPowerDevice: vi.fn(async () => ({ data: {} })),
}))
vi.mock('../api/devices', () => ({
  getDeviceOverview: vi.fn(),
  releaseLease: vi.fn(async () => ({ data: {} })),
}))

enableAutoUnmount(afterEach)
afterEach(() => vi.restoreAllMocks())

const RUN_LEASE = {
  resource: 'dc:mp711057:CH1', owner: 'run:protocol_20261209_100000', kind: 'protocol',
  run_id: 'protocol_20261209_100000', expires_at: '2026-12-09T10:05:00Z',
}
const ROWS = [
  { device_id: 'mp711057', kind: 'dc', name: 'MP711057', connected: true, state_label: 'Connected',
    is_on: true, enabled: true, active: true, control_eligible: true, binding_id: 'dc_mp711057',
    detail: 'CH1: 30 V / 10 A', lease_resource: 'dc:mp711057:*', lease: RUN_LEASE },
  { device_id: 'spd3303c', kind: 'dc', name: 'SPD3303C', connected: true, state_label: 'Connected',
    is_on: false, enabled: true, active: false, binding_id: 'dc_spd3303c', detail: '',
    lease_resource: 'dc:spd3303c:*', lease: null },
  { device_id: 'laser808', kind: 'laser', name: 'laser808', connected: false, state_label: 'Disconnected',
    enabled: null, active: false, lease_resource: 'laser:808', lease: null },
  { device_id: 'jasper', kind: 'laser', name: 'jasper', connected: true, state_label: 'Connected',
    enabled: null, active: false, lease_resource: 'laser:jasper',
    lease: { resource: 'laser:jasper', owner: 'session:web-1', kind: 'manual', run_id: null } },
  { device_id: 'cam2', kind: 'camera', name: 'cam2', connected: true, state_label: 'Streaming',
    enabled: null, active: false, lease_resource: 'camera:cam2', lease: null },
]
const CANDIDATE = {
  candidate_id: 'driver:psu_x', display_name: 'PSU X', ready: true, source: 'driver',
  channels: [{ id: 'CH1', max_voltage_v: 32, max_current_a: 3 }],
  suggested_binding: { display_name: 'PSU X', channels: [{ id: 'CH1', max_voltage_v: 32, max_current_a: 3 }], control_eligible: true },
}

beforeEach(() => {
  vi.mocked(getDeviceOverview).mockResolvedValue({
    data: { active_dc: 'mp711057', devices: ROWS, available: [CANDIDATE],
      other_leases: [{ resource: 'device:sila_pump', owner: 'run:other', kind: 'protocol', run_id: 'other' }] },
  } as never)
})

function render() {
  return mount(DevicesPanel, {
    attachTo: document.body,
    props: { modelValue: true, pollMs: 0 },
    global: { plugins: [ElementPlus] },
  })
}

const row = (id: string) => document.body.querySelector(`[data-device="${id}"]`) as HTMLElement
const button = (scope: Element, label: string) => Array.from(scope.querySelectorAll('button'))
  .find(node => node.textContent?.trim() === label) as HTMLButtonElement | undefined

it('lists every device with its online state, enabled state and lease holder', async () => {
  render()
  await flushPromises()
  const text = document.body.textContent || ''
  expect(text).toContain('Devices')
  expect(text).not.toContain('Instruments ·')
  for (const title of ['DC power supplies', 'Lasers', 'Cameras', 'DC supplies that can be enabled', 'Other leases']) {
    expect(text).toContain(title)
  }
  expect(document.body.querySelector('.device-row:not(.candidate-row)')).not.toBeNull()
  expect(document.body.textContent).not.toContain('Hardware validation')

  const mp = row('mp711057')
  expect(mp.textContent).toContain('Active')
  expect(mp.textContent).toContain('Enabled')
  expect(mp.textContent).toContain('Output on')
  expect(mp.textContent).toContain('Controlled by run protocol_20261209_100000')
  expect(button(mp, 'Disable')!.disabled).toBe(true)      // active and on
  expect(button(mp, 'Make active')).toBeUndefined()

  expect(row('laser808').textContent).toContain('View only')
  expect(row('laser808').textContent).toContain('Disconnected')
  expect(row('laser808').textContent).toContain('Free')
  expect(button(row('laser808'), 'Disable')).toBeUndefined()
  expect(row('jasper').textContent).toContain('Controlled by chat web-1')
  expect(row('cam2').textContent).toContain('Streaming')
})

it('enables, disables and activates DC supplies', async () => {
  const confirm = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as never)
  const page = render()
  await flushPromises()

  button(row('spd3303c'), 'Make active')!.click()
  await flushPromises()
  expect(selectPowerDevice).toHaveBeenCalledWith('spd3303c')
  expect(page.emitted('changed')).toHaveLength(1)

  button(row('spd3303c'), 'Disable')!.click()
  await flushPromises()
  expect(deletePowerBinding).toHaveBeenCalledWith('dc_spd3303c')

  const candidate = document.body.querySelector('.candidate-row') as HTMLElement
  button(candidate, 'Enable')!.click()
  await flushPromises()
  expect(createPowerBinding).toHaveBeenCalledWith(CANDIDATE.suggested_binding)
  expect(confirm).toHaveBeenCalledTimes(2)   // disable and enable ask first
  expect(page.emitted('changed')).toHaveLength(3)
})

it('force-releases a lease only after confirmation', async () => {
  const confirm = vi.spyOn(ElMessageBox, 'confirm').mockRejectedValueOnce('cancel' as never)
  render()
  await flushPromises()

  button(row('mp711057'), 'Release')!.click()
  await flushPromises()
  expect(releaseLease).not.toHaveBeenCalled()

  confirm.mockResolvedValue('confirm' as never)
  button(row('mp711057'), 'Release')!.click()
  await flushPromises()
  expect(releaseLease).toHaveBeenCalledWith('dc:mp711057:CH1')
  expect(String(confirm.mock.calls.at(-1)?.[0])).toContain('safe state')
})

it('shows a load error', async () => {
  vi.mocked(getDeviceOverview).mockRejectedValue({ response: { data: { detail: 'backend offline' } } })
  render()
  await flushPromises()
  expect(document.body.querySelector('.devices-error')?.textContent).toContain('backend offline')
})
