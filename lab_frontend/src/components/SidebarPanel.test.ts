import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { afterEach, expect, it, vi } from 'vitest'
import SidebarPanel from './SidebarPanel.vue'
import SidebarCameraCard from './SidebarCameraCard.vue'
import SidebarEnvironmentCard from './SidebarEnvironmentCard.vue'
import SidebarPlanCard from './SidebarPlanCard.vue'
import SidebarPowerLaserCard from './SidebarPowerLaserCard.vue'

enableAutoUnmount(afterEach)

const cams = ['cam1', 'cam2', 'cam3', 'cam4', 'cam5', 'cam6']

function render(listeners: Record<string, any> = {}) {
  return mount(SidebarPanel, {
    attachTo: document.body,
    global: { plugins: [ElementPlus] },
    props: {
      isCollapse: false,
      themeIconName: 'SunOne',
      activeTab: 'power',
      powerForm: { deviceId: 'mp711057', channel: 'CH1', voltage: 0, current: 0 },
      channelsState: { CH1: { is_on: false }, CH2: { is_on: false } },
      powerDevices: [{ id: 'mp711057', name: 'MP711057', connected: true, channels: [] }],
      actualHardware: { voltage: '1.50', current: '0.20', power: 0.3 },
      laserForm: { deviceId: 'hlm3380', isOn: false, connected: false },
      jasperStatus: { connected: false, state: 'DISCONNECTED' },
      isPowerLoading: false,
      isLaserLoading: false,
      planList: [{ id: 'plan_1', name: 'Plate warm-up' }],
      currentPlanId: 'plan_1',
      isPlanRunning: () => false,
      selectedCamera: ['cam2'],
      cameraConfigs: cams.map(id => ({ id, name: id.toUpperCase() })),
      runStream: Object.fromEntries(cams.map(id => [id, false])),
      vlmModelList: [],
      selectedVlmModel: '',
      emailRecipients: ['lab@example.test'],
      selectedEmailRecipients: [],
      ...listeners,
    } as any,
  })
}

it('renders the four cards from the sidebar props without leaking them onto the shell', async () => {
  const page = render()
  await flushPromises()
  for (const card of [SidebarPowerLaserCard, SidebarPlanCard, SidebarCameraCard, SidebarEnvironmentCard]) {
    expect(page.findComponent(card).exists()).toBe(true)
  }
  expect(page.findComponent(SidebarPlanCard).props('planList')).toEqual([{ id: 'plan_1', name: 'Plate warm-up' }])
  expect(page.findComponent(SidebarPowerLaserCard).props('powerForm').deviceId).toBe('mp711057')
  expect(page.findComponent(SidebarCameraCard).props('selectedCamera')).toEqual(['cam2'])
  expect(page.findComponent(SidebarEnvironmentCard).props('emailRecipients')).toEqual(['lab@example.test'])
  expect(page.text()).toContain('Project Planner')
  expect(page.text()).toContain('MP711057')
  const aside = page.get('.lab-aside')
  expect(aside.attributes('plan-list')).toBeUndefined()
  expect(aside.attributes('planlist')).toBeUndefined()
})

it('forwards card events and v-model updates to the sidebar listener', async () => {
  const onCreatePlan = vi.fn()
  const onOpenCamSettings = vi.fn()
  const onOpenEmailSettings = vi.fn()
  const onToggleCollapse = vi.fn()
  const onUpdateTab = vi.fn()
  const page = render({
    onCreatePlan, onOpenCamSettings, onOpenEmailSettings, onToggleCollapse,
    'onUpdate:activeTab': onUpdateTab,
  })
  await flushPromises()

  page.findComponent(SidebarPlanCard).vm.$emit('create-plan')
  page.findComponent(SidebarCameraCard).vm.$emit('open-cam-settings')
  page.findComponent(SidebarEnvironmentCard).vm.$emit('open-email-settings')
  page.findComponent(SidebarPowerLaserCard).vm.$emit('update:activeTab', 'laser')
  await page.get('[aria-label="Collapse sidebar"]').trigger('click')

  expect(onCreatePlan).toHaveBeenCalledTimes(1)
  expect(onOpenCamSettings).toHaveBeenCalledTimes(1)
  expect(onOpenEmailSettings).toHaveBeenCalledTimes(1)
  expect(onUpdateTab).toHaveBeenCalledWith('laser')
  expect(onToggleCollapse).toHaveBeenCalledTimes(1)

})
