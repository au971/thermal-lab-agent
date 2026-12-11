<template>
  <el-drawer
    :model-value="modelValue"
    direction="rtl"
    size="min(640px, 96vw)"
    :with-header="false"
    class="devices-drawer"
    @update:model-value="$emit('update:modelValue', $event)"
  >
    <div class="devices-shell">
      <LabDrawerHeader
        title="Devices"
        description="Online state, what is enabled, and who controls each device. The agent commissions new instruments."
        :busy="loading"
        @refresh="load()"
        @close="$emit('update:modelValue', false)"
      />

      <div v-if="error" class="devices-error" role="alert">{{ error }}</div>

      <section class="devices-body">
        <div v-if="loading && !devices.length" class="empty">Loading devices…</div>
        <template v-for="group in groups" :key="group.kind">
          <div class="section-head">
            <div class="section-title">{{ group.title }}</div>
            <span class="section-count">{{ group.rows.length }}</span>
          </div>
          <div v-if="!group.rows.length" class="empty">{{ group.empty }}</div>
          <div v-for="device in group.rows" :key="device.device_id" class="device-row" :data-device="device.device_id">
            <div class="device-main">
              <div class="device-title">
                {{ device.name }}
                <span v-if="device.active" class="badge badge-active">Active</span>
                <span v-if="device.enabled === true" class="badge badge-enabled">Enabled</span>
                <span v-else-if="device.enabled === null" class="badge badge-view" title="Shown for its state; not enabled or disabled here">View only</span>
                <span v-if="device.control_eligible === false" class="badge badge-warn">Manual only</span>
              </div>
              <div class="device-meta">
                <span class="status-dot" :class="dotClass(device)"></span>
                <span class="device-state">{{ device.state_label }}</span>
                <span v-if="device.is_on" class="badge badge-on">Output on</span>
                <span v-if="device.detail">· {{ device.detail }}</span>
              </div>
              <div class="device-lease">
                <template v-if="device.lease">
                  Controlled by
                  <strong>{{ holderLabel(device.lease) }}</strong>
                  <span class="lease-kind">({{ device.lease.kind }})</span>
                  <span v-if="device.lease.expires_at" class="lease-expiry">· lease until {{ formatLocalTime(device.lease.expires_at) }}</span>
                </template>
                <template v-else>Free</template>
              </div>
            </div>
            <div class="device-actions">
              <button
                v-if="device.lease"
                type="button" class="row-action danger"
                :disabled="busyKey === 'release:' + device.lease.resource"
                title="Release the lease and put the device in its safe state"
                @click="release(device.lease)"
              >Release</button>
              <button
                v-if="device.kind === 'dc' && !device.active"
                type="button" class="row-action"
                :disabled="!!busyKey || device.connected === false"
                :title="device.connected === false ? 'Connect the device before making it active' : 'Use this supply for power control'"
                @click="makeActive(device)"
              >Make active</button>
              <button
                v-if="device.kind === 'dc'"
                type="button" class="row-action danger"
                :disabled="device.active || !!device.is_on || !!busyKey"
                :title="disableHint(device)"
                @click="disable(device)"
              >Disable</button>
            </div>
          </div>
        </template>

        <div class="section-head available-head">
          <div class="section-title">DC supplies that can be enabled</div>
          <span class="section-count">{{ available.length }}</span>
        </div>
        <div v-if="!available.length" class="empty">
          None. Ask the agent to identify and validate a new power supply.
        </div>
        <div v-for="candidate in available" :key="candidate.candidate_id" class="device-row candidate-row">
          <div class="device-main">
            <div class="device-title">
              {{ candidate.display_name || candidate.profile_id || candidate.candidate_id }}
              <span v-if="candidate.ready" class="badge badge-enabled">Ready</span>
              <span v-else class="badge badge-warn">Not ready</span>
            </div>
            <div class="device-meta">
              <span v-if="candidate.source">{{ candidate.source }}</span>
              <span v-if="candidate.channels?.length">· {{ candidate.channels.length }} channel{{ candidate.channels.length === 1 ? '' : 's' }}</span>
              <span v-if="candidate.nameplate?.text">· {{ candidate.nameplate.text }}</span>
            </div>
            <div v-if="candidate.reason" class="candidate-reason">{{ candidate.reason }}</div>
          </div>
          <div class="device-actions">
            <button
              v-if="candidate.ready"
              type="button" class="row-action primary"
              :disabled="!!busyKey"
              @click="enable(candidate)"
            >Enable</button>
          </div>
        </div>

        <template v-if="otherLeases.length">
          <div class="section-head available-head">
            <div class="section-title">Other leases</div>
            <span class="section-count">{{ otherLeases.length }}</span>
          </div>
          <div v-for="lease in otherLeases" :key="lease.resource" class="device-row">
            <div class="device-main">
              <div class="device-title">{{ lease.resource }}</div>
              <div class="device-lease">Controlled by <strong>{{ holderLabel(lease) }}</strong> <span class="lease-kind">({{ lease.kind }})</span></div>
            </div>
            <div class="device-actions">
              <button type="button" class="row-action danger" :disabled="!!busyKey" @click="release(lease)">Release</button>
            </div>
          </div>
        </template>
      </section>
    </div>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import LabDrawerHeader from './LabDrawerHeader.vue'
import { createPowerBinding, deletePowerBinding, selectPowerDevice } from '../api/backend'
import {
  getDeviceOverview, releaseLease,
  type DcCandidate, type DeviceLease, type DeviceRow,
} from '../api/devices'
import { formatLocalTime } from '../utils/time'

// The operator's device view. Enabling and disabling applies to DC supplies
// (binding / unbinding, and which one is active); lasers and cameras are shown
// for their state. A lease names the run or session controlling a device; the
// operator can force-release it. Commissioning new instruments is the agent's
// job (instrument profile, driver, hardware validation tools).
const props = withDefaults(defineProps<{ modelValue?: boolean; pollMs?: number }>(), {
  modelValue: false, pollMs: 5000,
})
const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
  (e: 'changed'): void
}>()

const devices = ref<DeviceRow[]>([])
const available = ref<DcCandidate[]>([])
const otherLeases = ref<DeviceLease[]>([])
const loading = ref(false)
const busyKey = ref('')
const error = ref('')
let timer: ReturnType<typeof setInterval> | null = null

const GROUPS = [
  { kind: 'dc', title: 'DC power supplies', empty: 'No DC supply is enabled.' },
  { kind: 'laser', title: 'Lasers', empty: 'No lasers registered.' },
  { kind: 'camera', title: 'Cameras', empty: 'No cameras registered.' },
  { kind: 'other', title: 'Instruments', empty: '' },
]
const groups = computed(() => GROUPS
  .map(group => ({
    ...group,
    rows: devices.value.filter(row => group.kind === 'other'
      ? !['dc', 'laser', 'camera'].includes(row.kind)
      : row.kind === group.kind),
  }))
  .filter(group => group.rows.length || group.kind !== 'other'))

const dotClass = (device: DeviceRow) => device.connected === null
  ? 'dot-unknown' : (device.connected ? 'dot-on' : 'dot-off')

function holderLabel(lease: DeviceLease) {
  if (lease.run_id) return `run ${lease.run_id}`
  const owner = String(lease.owner || '')
  if (owner.startsWith('session:')) return `chat ${owner.slice('session:'.length)}`
  return owner || 'unknown'
}

function disableHint(device: DeviceRow) {
  if (device.active) return 'Make another supply active before disabling this one'
  if (device.is_on) return 'Turn the output off before disabling this supply'
  return 'Unbind this supply (its instrument profile is kept)'
}

const detailOf = (exc: any, fallback: string) => exc?.response?.data?.detail || exc?.message || fallback

async function load() {
  if (loading.value) return
  loading.value = true
  try {
    const { data } = await getDeviceOverview()
    devices.value = data.devices || []
    available.value = data.available || []
    otherLeases.value = data.other_leases || []
    error.value = ''
  } catch (exc) {
    error.value = detailOf(exc, 'Could not load devices')
  } finally {
    loading.value = false
  }
}

async function confirm(message: string, title: string, button: string, type: 'warning' | 'info' = 'warning') {
  try {
    await ElMessageBox.confirm(message, title, { confirmButtonText: button, cancelButtonText: 'Cancel', type })
    return true
  } catch {
    return false
  }
}

async function act(key: string, work: () => Promise<unknown>, done: string, failed: string) {
  busyKey.value = key
  try {
    await work()
    ElMessage.success(done)
    emit('changed')
    await load()
  } catch (exc) {
    ElMessage.error(detailOf(exc, failed))
  } finally {
    busyKey.value = ''
  }
}

async function release(lease: DeviceLease) {
  const ok = await confirm(
    `Release ${lease.resource} from ${holderLabel(lease)}?\n\n`
    + 'The device is put in its safe state (DC output off, laser off) and the holder loses control.',
    'Release lease', 'Release')
  if (!ok) return
  await act(`release:${lease.resource}`, () => releaseLease(lease.resource),
    `${lease.resource} released`, 'Could not release the lease')
}

async function makeActive(device: DeviceRow) {
  await act(`active:${device.device_id}`, () => selectPowerDevice(device.device_id),
    `${device.name} is the active DC supply`, 'Could not switch the active supply')
}

async function disable(device: DeviceRow) {
  if (device.active || device.is_on || !device.binding_id) return
  const ok = await confirm(
    `Disable ${device.name}?\n\nIt is unbound from DC control; its instrument profile is kept and it can be enabled again.`,
    `Disable ${device.name}`, 'Disable')
  if (!ok) return
  await act(`disable:${device.device_id}`, () => deletePowerBinding(device.binding_id!),
    `${device.name} disabled`, 'Could not disable the supply')
}

async function enable(candidate: DcCandidate) {
  const binding = candidate.suggested_binding
  if (!candidate.ready || !binding) return
  const name = candidate.display_name || candidate.candidate_id
  const channels = (binding.channels || [])
    .map((channel: any) => `${channel.id} ${channel.max_voltage_v}V/${channel.max_current_a}A`).join(', ')
  const ok = await confirm(
    `Enable ${name} for DC control?\n\nNameplate: ${binding.nameplate?.text || '—'}\nChannels: ${channels || '—'}\n`
    + `Control loop: ${binding.control_eligible ? 'eligible' : 'manual only'}`,
    'Enable DC supply', 'Enable', 'info')
  if (!ok) return
  await act(`enable:${candidate.candidate_id}`, () => createPowerBinding(binding),
    `${name} enabled`, 'Could not enable the supply')
}

function stopPolling() {
  if (timer) clearInterval(timer)
  timer = null
}

watch(() => props.modelValue, open => {
  stopPolling()
  if (!open) return
  void load()
  if (props.pollMs > 0) timer = setInterval(() => { if (!busyKey.value) void load() }, props.pollMs)
}, { immediate: true })

onBeforeUnmount(stopPolling)

defineExpose({ load })
</script>

<style scoped>
:global(.devices-drawer .el-drawer__body) { padding: 0; }
.devices-shell { display: flex; flex-direction: column; height: 100%; background: var(--el-bg-color); }
.devices-error { margin: 10px 18px 0; padding: 8px 10px; border-radius: 6px; background: var(--el-color-danger-light-9); color: var(--el-color-danger); font-size: 12px; }
.devices-body { flex: 1; overflow-y: auto; padding: 16px 18px 28px; }
.section-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin: 14px 0 8px; }
.section-head:first-child { margin-top: 0; }
.available-head { margin-top: 22px; }
.section-title { font-size: 12px; font-weight: 600; }
.section-count { font-size: 11px; color: var(--el-text-color-secondary); }
.device-row { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; border: 1px solid var(--el-border-color-lighter); border-radius: 8px; padding: 10px 12px; margin-bottom: 8px; }
.device-main { min-width: 0; }
.device-title { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; font-size: 13px; font-weight: 600; }
.device-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 5px; margin-top: 4px; font-size: 11px; color: var(--el-text-color-secondary); }
.device-lease { margin-top: 5px; font-size: 11px; color: var(--el-text-color-regular); overflow-wrap: anywhere; }
.lease-kind, .lease-expiry { color: var(--el-text-color-secondary); }
.candidate-reason { margin-top: 5px; font-size: 10px; color: var(--el-color-warning); }
.device-actions { display: flex; flex-direction: column; gap: 5px; flex: none; }
.badge { font-size: 9px; font-weight: 600; padding: 1px 5px; border-radius: 999px; }
.badge-active { background: var(--el-color-primary-light-9); color: var(--el-color-primary); }
.badge-enabled, .badge-on { background: var(--el-color-success-light-9); color: var(--el-color-success); }
.badge-view { background: var(--el-fill-color); color: var(--el-text-color-secondary); }
.badge-warn { background: var(--el-color-warning-light-9); color: var(--el-color-warning); }
.row-action { border: 1px solid var(--el-border-color); background: var(--el-fill-color-blank); color: var(--el-text-color-regular); border-radius: 6px; padding: 4px 9px; font-size: 11px; cursor: pointer; }
.row-action.primary { border-color: var(--el-color-primary); color: var(--el-color-primary); }
.row-action.danger { border-color: var(--el-color-danger-light-5); color: var(--el-color-danger); }
.row-action:disabled { opacity: .5; cursor: default; }
.empty { padding: 6px 2px 10px; font-size: 12px; color: var(--el-text-color-secondary); }
.status-dot { width: 6px; height: 6px; border-radius: 50%; display: inline-block; }
.dot-on { background: var(--el-color-success); }
.dot-off { background: var(--el-text-color-placeholder); }
.dot-unknown { background: var(--el-color-warning-light-5); }
</style>
