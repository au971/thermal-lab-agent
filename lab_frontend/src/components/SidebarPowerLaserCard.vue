<template>
  <!-- Integrated power & laser control card (pinned to top) -->
  <el-tabs type="border-card" :model-value="activeTab" @update:model-value="emit('update:activeTab', $event)" class="custom-border-tabs" style="margin-bottom: 16px;">

    <!-- DC tab -->
    <el-tab-pane name="power">
      <template #label><span class="icon-label"><LabIcon name="EnergySocket" :size="18" />DC</span></template>
      <el-form label-width="80px" size="small">

        <el-form-item label="DC Device">
          <el-select
            ref="dcDeviceSelect"
            :model-value="powerForm.deviceId"
            style="width: 100%;"
            @update:model-value="emit('power-device-change', $event)"
          >
            <template #prefix>
              <span class="status-dot" :class="currentDeviceConnected ? 'dot-on' : 'dot-off'"></span>
            </template>
            <el-option
              v-for="d in powerDevices"
              :key="d.id"
              :label="d.name"
              :value="d.id"
            >
              <div class="plan-option-row">
                <span class="dot-placeholder">
                  <span class="status-dot" :class="d.connected ? 'dot-on' : 'dot-off'"></span>
                </span>
                <span class="plan-name-text">{{ d.name }}</span>
              </div>
            </el-option>
            <template #footer>
              <button type="button" class="device-add-option" @click.stop="openDcManager">
                <span class="device-add-plus">＋</span> Add Device…
              </button>
            </template>
          </el-select>
        </el-form-item>

        <div class="laser-device-card" :class="'state-' + dcStateKey">
          <div class="laser-device-row">
            <div class="laser-device-name">{{ currentDeviceName }}</div>
            <el-switch
              v-model="channelsState[powerForm.channel].is_on"
              size="small"
              class="rect-mini-switch"
              :loading="isPowerLoading"
              :disabled="!currentDeviceConnected"
              @change="emit('power-switch', $event)"
            />
          </div>
          <div class="laser-device-foot">
            <span class="status-dot" :class="dcStateClass"></span>
            <span class="laser-device-state">{{ dcStateText }}</span>
            <span class="laser-device-class">{{ currentNameplate }}</span>
          </div>
        </div>

        <el-form-item v-if="hasMultipleChannels" label="DC Channel">
          <el-select v-model="powerForm.channel" style="width: 100%;">
            <template #prefix>
              <span v-if="channelsState[powerForm.channel]?.is_on" class="running-dot-mini"></span>
            </template>
            <el-option
              v-for="channel in currentDeviceChannels"
              :key="channel.id"
              :label="channel.label || channel.id"
              :value="channel.id"
            />
          </el-select>
        </el-form-item>

        <el-form-item label="Voltage (V)">
          <el-input-number
            v-model="channelsState[powerForm.channel].voltage"
            :precision="currentChannelConfig.voltage_precision"
            :step="currentChannelConfig.voltage_step_v"
            :min="0"
            :max="currentChannelConfig.max_voltage_v"
            style="width: 100%;"
            controls-position="right"
            :disabled="channelsState[powerForm.channel].is_on"
          />
        </el-form-item>

        <el-form-item label="Current (A)">
          <el-input-number
            v-model="channelsState[powerForm.channel].current"
            :precision="currentChannelConfig.current_precision"
            :step="currentChannelConfig.current_step_a"
            :min="0"
            :max="currentChannelConfig.max_current_a"
            style="width: 100%;"
            controls-position="right"
            :disabled="channelsState[powerForm.channel].is_on"
          />
        </el-form-item>

        <div class="jasper-metrics dc-metrics">
          <div class="metric-card metric-power">
            <div class="metric-label">Actual V</div>
            <div class="metric-value">{{ readbackVoltage }}<span class="metric-unit">V</span></div>
          </div>
          <div class="metric-card metric-rep">
            <div class="metric-label">Actual I</div>
            <div class="metric-value">{{ readbackCurrent }}<span class="metric-unit">A</span></div>
          </div>
          <div class="metric-card metric-amod">
            <div class="metric-label">Actual P</div>
            <div class="metric-value">{{ readbackPower }}<span v-if="readbackPower !== '—'" class="metric-unit">W</span></div>
          </div>
          <div class="metric-card metric-temp">
            <div class="metric-label">Load R</div>
            <div class="metric-value">{{ currentLoadR }}<span v-if="currentLoadR !== '—'" class="metric-unit">Ω</span></div>
          </div>
        </div>

      </el-form>
    </el-tab-pane>

    <!-- Laser tab -->
    <el-tab-pane name="laser">
      <template #label><span class="icon-label"><LabIcon name="ChartRing" :size="18" />Laser</span></template>
      <el-form label-width="80px" size="small">

        <el-form-item label="Laser Device">
          <el-select v-model="laserForm.deviceId" style="width: 100%;">
            <template #prefix>
              <span class="status-dot" :class="activeLaserConnected ? 'dot-on' : 'dot-off'"></span>
            </template>
            <el-option label="808 nm" value="hlm3380">
              <div class="plan-option-row">
                <span class="dot-placeholder">
                  <span class="status-dot" :class="laserForm.connected ? 'dot-on' : 'dot-off'"></span>
                </span>
                <span class="plan-name-text">808 nm</span>
              </div>
            </el-option>
            <el-option label="Jasper" value="jasper">
              <div class="plan-option-row">
                <span class="dot-placeholder">
                  <span class="status-dot" :class="jasperStatus.connected ? 'dot-on' : 'dot-off'"></span>
                </span>
                <span class="plan-name-text">Jasper</span>
              </div>
            </el-option>
          </el-select>
        </el-form-item>

        <!-- 808 nm small laser: existing on/off only -->
        <template v-if="laserForm.deviceId === 'hlm3380'">
          <div class="laser-device-card" :class="'state-' + (laserForm.connected ? (laserForm.isOn ? 'on' : 'off') : 'disconnected')">
            <div class="laser-device-row">
              <div class="laser-device-name">808 nm</div>
              <el-switch
                v-model="laserForm.isOn"
                size="small"
                class="rect-mini-switch"
                :loading="isLaserLoading"
                :disabled="!laserForm.connected"
                @change="emit('laser-switch', $event)"
              />
            </div>
            <div class="laser-device-foot">
              <span class="status-dot" :class="hlmStateClass"></span>
              <span class="laser-device-state">{{ hlmStateText }}</span>
              <span class="laser-device-class">Class 3B</span>
            </div>
          </div>
        </template>

        <!-- Jasper X0: monitor + shutter + power setpoint -->
        <template v-else>
          <div class="laser-device-card" :class="'state-' + jasperStateKey">
            <div class="laser-device-row">
              <div class="laser-device-name">Shutter</div>
              <el-switch
                :model-value="jasperStatus.shutter === 'OPEN'"
                size="small"
                class="rect-mini-switch"
                :loading="isJasperShutterLoading"
                :disabled="!jasperStatus.connected || jasperStatus.shutter === 'UNKNOWN'"
                @change="onShutterSwitch"
              />
            </div>
            <div class="laser-device-foot">
              <span class="status-dot" :class="jasperStateClass"></span>
              <span class="laser-device-state">{{ jasperStateText }}</span>
              <span class="laser-device-class">Class 4</span>
            </div>
            <div v-if="jasperStatus.connected" class="jasper-status-grid">
              <div class="status-item">
                <span class="status-label">Emission</span>
                <span class="status-value" :class="{ 'is-on': jasperStatus.emissionEnabled }">{{ jasperStatus.emissionEnabled ? 'On' : 'Off' }}</span>
              </div>
              <div class="status-item">
                <span class="status-label">Shutter</span>
                <span class="status-value" :class="{ 'is-open': jasperStatus.shutter === 'OPEN', 'is-closed': jasperStatus.shutter === 'CLOSED' }">{{ displayState(jasperStatus.shutter) }}</span>
              </div>
            </div>
          </div>

          <div class="laser-note">Emission: Fluence GUI only</div>

          <div class="jasper-power-card">
            <div class="jasper-power-head">
              <span class="jasper-section-label">Power setpoint</span>
              <span class="jasper-power-value">{{ powerDraft.toFixed(1) }}<span class="metric-unit"> W</span></span>
            </div>
            <el-slider
              :model-value="powerDraft"
              :min="0"
              :max="jasperStatus.maxPowerW || 30"
              :step="0.5"
              :disabled="!jasperStatus.connected || jasperStatus.shutter === 'OPEN' || isJasperPowerLoading"
              @update:model-value="markPowerDirty"
            />
            <div class="jasper-power-actions">
              <span class="jasper-applied">Applied: {{ jasperStatus.powerSetpointW != null ? jasperStatus.powerSetpointW.toFixed(1) : '—' }} W</span>
              <el-button
                size="small"
                type="primary"
                :loading="isJasperPowerLoading"
                :disabled="!jasperStatus.connected || jasperStatus.shutter === 'OPEN' || powerDraft === jasperStatus.powerSetpointW"
                @click="applyPower"
              >Apply</el-button>
            </div>
          </div>

          <div class="jasper-metrics">
            <div class="metric-card metric-power">
              <div class="metric-label">Actual P</div>
              <div class="metric-value" :class="{ 'is-empty': jasperStatus.powerOutputW == null }">
                {{ jasperStatus.powerOutputW != null ? jasperStatus.powerOutputW.toFixed(2) : '—' }}<span v-if="jasperStatus.powerOutputW != null" class="metric-unit">W</span>
              </div>
            </div>
            <div class="metric-card metric-rep">
              <div class="metric-label">Rep Rate</div>
              <div class="metric-value" :class="{ 'is-empty': !jasperStatus.repRateHz }">{{ repRateValue }}<span class="metric-unit">{{ repRateUnit }}</span></div>
            </div>
            <div class="metric-card metric-amod">
              <div class="metric-label">AMOD</div>
              <div class="metric-value" :class="{ 'is-empty': jasperStatus.amod == null }">
                {{ jasperStatus.amod != null ? jasperStatus.amod.toFixed(2) : '—' }}
              </div>
            </div>
            <div class="metric-card metric-temp">
              <div class="metric-label">Laser Temp</div>
              <div class="metric-value" :class="{ 'is-empty': jasperStatus.envTempC == null }">
                {{ jasperStatus.envTempC != null ? jasperStatus.envTempC.toFixed(1) : '—' }}<span v-if="jasperStatus.envTempC != null" class="metric-unit">°C</span>
              </div>
            </div>
          </div>

          <div v-if="jasperStatus.hasErrors" class="jasper-error">
            {{ jasperStatus.errors.slice(0, 2).join('; ') }}
          </div>
        </template>

      </el-form>
    </el-tab-pane>

  </el-tabs>
</template>

<script setup lang="ts">
import type { PropType } from 'vue'
import type { Row } from '../types/ui'
import { computed, ref, watch } from 'vue'
import LabIcon from './LabIcon.vue'

// DC supply and laser controls (tabs): device, channel, output and readback.
// Part of SidebarPanel; it receives the sidebar's props and events through $attrs.
defineOptions({ inheritAttrs: false })

const props = defineProps({
  activeTab: { type: String, required: true },
  powerForm: { type: Object as PropType<Row>, required: true },
  channelsState: { type: Object as PropType<Row>, required: true },
  powerDevices: { type: Array as PropType<Row[]>, default: () => [] },
  actualHardware: { type: Object as PropType<Row>, default: () => ({ voltage: '0.00', current: '0.00', power: null }) },
  laserForm: { type: Object as PropType<Row>, required: true },
  isPowerLoading: { type: Boolean, required: true },
  isLaserLoading: { type: Boolean, required: true },
  isJasperShutterLoading: { type: Boolean, default: false },
  isJasperPowerLoading: { type: Boolean, default: false },
  jasperStatus: { type: Object as PropType<Row>, required: true }
})
const emit = defineEmits([
  'power-switch',
  'power-device-change',
  'open-dc-devices',
  'laser-switch',
  'jasper-shutter',
  'jasper-power',
  'update:activeTab'
])

const dcDeviceSelect = ref<any>(null)
const powerDraft = ref(Number(props.jasperStatus?.powerSetpointW) || 0)
const powerDirty = ref(false)

watch(() => props.jasperStatus?.powerSetpointW, (value) => {
  if (!powerDirty.value && typeof value === 'number') powerDraft.value = value
})

const markPowerDirty = (value: any) => {
  powerDraft.value = Number(value)
  powerDirty.value = true
}

function openDcManager() {
  dcDeviceSelect.value?.blur?.()
  emit('open-dc-devices')
}

function displayState(value: any) {
  const text = String(value || '').replaceAll('_', ' ').toLowerCase()
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : text
}

const jasperStateText = computed(() => displayState(props.jasperStatus?.state || 'DISCONNECTED'))

const jasperStateClass = computed(() => {
  const state = String(props.jasperStatus?.state || '').toUpperCase()
  if (props.jasperStatus?.hasErrors) return 'dot-fault'
  if (state === 'ON') return 'dot-on'
  if (state === 'STANDBY' || state === 'ENABLED') return 'dot-standby'
  if (state === 'FAULT' || state === 'SHUTTER_OPEN') return 'dot-fault'
  return 'dot-off'
})

const jasperStateKey = computed(() => {
  const state = String(props.jasperStatus?.state || '').toUpperCase()
  if (props.jasperStatus?.hasErrors || state === 'FAULT' || state === 'SHUTTER_OPEN') return 'fault'
  if (state === 'ON') return 'on'
  if (state === 'STANDBY' || state === 'ENABLED') return 'standby'
  if (state === 'DISCONNECTED') return 'disconnected'
  return 'off'
})

const hlmStateClass = computed(() => {
  if (!props.laserForm?.connected) return 'dot-off'
  return props.laserForm?.isOn ? 'dot-on' : 'dot-off'
})

const hlmStateText = computed(() => {
  if (!props.laserForm?.connected) return 'Disconnected'
  return props.laserForm?.isOn ? 'On' : 'Off'
})

const repRateValue = computed(() => {
  const hz = props.jasperStatus?.repRateHz
  if (typeof hz !== 'number' || hz <= 0) return '—'
  return hz >= 1e6 ? (hz / 1e6).toFixed(2) : (hz / 1e3).toFixed(1)
})

const repRateUnit = computed(() => {
  const hz = props.jasperStatus?.repRateHz
  if (typeof hz !== 'number' || hz <= 0) return ''
  return hz >= 1e6 ? 'MHz' : 'kHz'
})

const applyPower = () => {
  powerDirty.value = false
  emit('jasper-power', Number(powerDraft.value))
}

const onShutterSwitch = (value: any) => {
  emit('jasper-shutter', value ? 'open' : 'close')
}

const currentDevice = computed(() => {
  const list = props.powerDevices || []
  return list.find(d => d.id === props.powerForm.deviceId) || {
    id: props.powerForm.deviceId,
    name: props.powerForm.deviceId === 'mp711057' ? 'MP711057' : 'SPD3303C',
    connected: false,
    is_on: false,
    channels: [],
    nameplate: {}
  }
})
const currentDeviceName = computed(() => currentDevice.value.name)
const currentDeviceConnected = computed(() => !!currentDevice.value.connected)
const fallbackChannels = computed(() => props.powerForm.deviceId === 'mp711057'
  ? [{
      id: 'CH1', label: 'Main', max_voltage_v: 30, max_current_a: 10, max_power_w: 300,
      voltage_step_v: 0.01, current_step_a: 0.001,
      voltage_precision: 3, current_precision: 3, readback: ['voltage', 'current', 'power']
    }]
  : [
      {
        id: 'CH1', label: 'CH1', max_voltage_v: 32, max_current_a: 3.2,
        voltage_step_v: 0.1, current_step_a: 0.01,
        voltage_precision: 2, current_precision: 2, readback: ['voltage', 'current']
      },
      {
        id: 'CH2', label: 'CH2', max_voltage_v: 32, max_current_a: 3.2,
        voltage_step_v: 0.1, current_step_a: 0.01,
        voltage_precision: 2, current_precision: 2, readback: ['voltage', 'current']
      }
    ])
const currentDeviceChannels = computed(() => {
  const channels = currentDevice.value?.channels
  return Array.isArray(channels) && channels.length ? channels : fallbackChannels.value
})
const hasMultipleChannels = computed(() => currentDeviceChannels.value.length > 1)
const currentChannelConfig = computed(() => currentDeviceChannels.value
  .find(channel => channel.id === props.powerForm.channel) || currentDeviceChannels.value[0])
const currentNameplate = computed(() => currentDevice.value?.nameplate?.text
  || (props.powerForm.deviceId === 'mp711057' ? '30V/10A/300W' : '32V/3.2A'))
const activeLaserConnected = computed(() =>
  props.laserForm.deviceId === 'jasper' ? !!props.jasperStatus.connected : !!props.laserForm.connected
)
const dcChannelOn = computed(() => !!props.channelsState[props.powerForm.channel]?.is_on)
const dcStateKey = computed(() => !currentDeviceConnected.value ? 'disconnected' : (dcChannelOn.value ? 'on' : 'off'))
const dcStateClass = computed(() => !currentDeviceConnected.value ? 'dot-off' : (dcChannelOn.value ? 'dot-on' : 'dot-off'))
const dcStateText = computed(() => !currentDeviceConnected.value ? 'Disconnected' : (dcChannelOn.value ? 'On' : 'Off'))

function readbackValue(value: any, precision: number) {
  const number = Number(value)
  return Number.isFinite(number) ? number.toFixed(precision) : (0).toFixed(precision)
}

const readbackVoltage = computed(() => readbackValue(
  props.actualHardware?.voltage, currentChannelConfig.value?.voltage_precision ?? 2))
const readbackCurrent = computed(() => readbackValue(
  props.actualHardware?.current, currentChannelConfig.value?.current_precision ?? 2))
const readbackPower = computed(() => {
  const value = Number(props.actualHardware?.power)
  return Number.isFinite(value) ? value.toFixed(3) : '—'
})
const currentLoadR = computed(() => {
  const v = Number(props.actualHardware?.voltage) || 0
  const i = Number(props.actualHardware?.current) || 0
  if (v < 0.05 || i < 0.01) return '—'
  const r = v / i
  return r >= 100 ? r.toFixed(1) : r >= 10 ? r.toFixed(2) : r.toFixed(3)
})
</script>

<style scoped>
.icon-label {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.custom-border-tabs {
  width: 100%;
}
.custom-border-tabs :deep(.el-tabs__header) {
  margin: 0;
}
.custom-border-tabs :deep(.el-tabs__nav) {
  display: flex;
  width: 100%;
}
.custom-border-tabs :deep(.el-tabs__item) {
  flex: 1;
  text-align: center;
  height: 40px;
  line-height: 40px;
  padding: 0 !important;
}
.rect-mini-switch {
  height: 20px !important;
}
.rect-mini-switch :deep(.el-switch__core) {
  border-radius: 4px !important;
  min-width: 36px !important;
  height: 20px !important;
  border: 1px solid var(--el-border-color-darker, #dcdfe6);
}
.rect-mini-switch :deep(.el-switch__core .el-switch__action) {
  border-radius: 3px !important;
  width: 16px !important;
  height: 16px !important;
  left: 1px !important;
}
.rect-mini-switch.is-checked :deep(.el-switch__core .el-switch__action) {
  left: calc(100% - 17px) !important;
}
.plan-option-row {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
}
.dot-placeholder {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 7px;
  height: 7px;
  flex-shrink: 0;
}
.plan-name-text {
  font-size: 13px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.running-dot-mini,
.running-dot-option {
  display: inline-block;
  width: 7px;
  height: 7px;
  flex-shrink: 0;
  border-radius: 50%;
  background-color: #67c23a;
  box-shadow: 0 0 6px #67c23a;
  animation: pulse-green 1.5s infinite ease-in-out;
}
.running-dot-mini {
  margin-right: 2px;
}
html.dark .custom-border-tabs {
  background-color: #1a1a1a !important;
  border: 1px solid #282828 !important;
}
html.dark .custom-border-tabs :deep(.el-tabs__content) {
  background-color: #1a1a1a !important;
}
html.dark .custom-border-tabs :deep(.el-tabs__header) {
  background-color: #141414 !important;
  border-bottom: 1px solid #282828 !important;
}
html.dark .custom-border-tabs :deep(.el-tabs__item.is-active) {
  background-color: #1a1a1a !important;
  border-right-color: #282828 !important;
  border-left-color: #282828 !important;
  border-bottom-color: #1a1a1a !important;
}
/* Jasper laser tab */
.laser-device-card {
  padding: 12px;
  margin-bottom: 8px;
  border-radius: 8px;
  background: var(--el-fill-color-lighter, #f5f7fa);
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-left: 3px solid var(--el-border-color, #dcdfe6);
}
.laser-device-card.state-on { border-left-color: #67C23A; }
.laser-device-card.state-standby { border-left-color: #E6A23C; }
.laser-device-card.state-fault { border-left-color: #F56C6C; }
.laser-device-card.state-off,
.laser-device-card.state-disconnected { border-left-color: #C0C4CC; }
.laser-device-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.laser-device-name {
  font-size: 14px;
  font-weight: 700;
}
.laser-device-foot {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 10px;
}
.laser-device-state {
  font-size: 11px;
  font-weight: 600;
  color: var(--el-text-color-secondary, #909399);
}
.device-add-option {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  border: 0;
  border-top: 1px solid var(--el-border-color-lighter);
  background: transparent;
  color: var(--el-color-primary);
  padding: 8px 12px;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}
.device-add-option:hover { background: var(--el-fill-color-light); }
.device-add-plus { font-size: 14px; line-height: 1; }
.laser-device-class {
  margin-left: auto;
  font-size: 10px;
  color: var(--el-text-color-placeholder, #a8abb2);
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 10px;
  padding: 1px 6px;
}
.jasper-status-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
  margin-top: 10px;
}
.status-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.status-label {
  font-size: 10px;
  letter-spacing: .02em;
  color: var(--el-text-color-secondary, #909399);
}
.status-value {
  font-size: 13px;
  font-weight: 700;
  color: var(--el-text-color-secondary, #909399);
}
.status-value.is-on,
.status-value.is-closed { color: #67C23A; }
.status-value.is-open { color: #F56C6C; }
.laser-note {
  margin: 0 0 10px 2px;
  font-size: 11px;
  line-height: 1.45;
  color: var(--el-text-color-secondary, #909399);
}
.jasper-section-label {
  font-size: 10px;
  letter-spacing: .02em;
  color: var(--el-text-color-secondary, #909399);
  font-weight: 600;
}
.jasper-power-card {
  padding: 12px;
  margin-bottom: 8px;
  border-radius: 8px;
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-left: 3px solid #409EFF;
  background: var(--el-fill-color-lighter, #f5f7fa);
}
.jasper-power-card :deep(.el-slider__button) {
  width: 18px;
  height: 18px;
}
.jasper-power-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
}
.jasper-power-value {
  font-family: 'Consolas', 'Courier New', monospace;
  font-size: 20px;
  font-weight: 700;
  color: var(--el-color-primary, #409EFF);
  line-height: 1.1;
}
.jasper-power-actions {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-top: 2px;
}
.jasper-applied {
  font-size: 10px;
  color: var(--el-text-color-secondary, #909399);
}
.jasper-metrics {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
  margin: 4px 0 8px;
}
.metric-card {
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--el-fill-color-lighter, #f5f7fa);
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-left: 3px solid var(--metric-accent, var(--el-border-color, #dcdfe6));
  min-width: 0;
}
.metric-power { --metric-accent: #00B8D9; }
.metric-rep { --metric-accent: #7C4DFF; }
.metric-amod { --metric-accent: #E6A23C; }
.metric-temp { --metric-accent: #67C23A; }
.metric-label {
  font-size: 10px;
  letter-spacing: .02em;
  color: var(--el-text-color-secondary, #909399);
  font-weight: 600;
  white-space: nowrap;
}
.metric-value {
  margin-top: 2px;
  font-family: 'Consolas', 'Courier New', monospace;
  font-size: 18px;
  font-weight: 700;
  line-height: 1.2;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  color: var(--el-text-color-primary, #303133);
}
.metric-unit {
  font-size: 11px;
  font-weight: 500;
  color: var(--el-text-color-secondary, #909399);
  margin-left: 2px;
}
.metric-value.is-empty {
  color: var(--el-text-color-placeholder, #a8abb2);
}
.status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  display: inline-block;
  flex-shrink: 0;
}
.dot-on { background: #67C23A; }
.dot-standby { background: #E6A23C; }
.dot-fault { background: #F56C6C; }
.dot-off { background: #C0C4CC; }
.jasper-error {
  font-size: 11px;
  color: #F56C6C;
  margin: 4px 0;
}
/* DC tab additions */
.dc-metrics { margin-top: 10px; }
@keyframes pulse-green {
  0% {
    transform: scale(0.9);
    opacity: 0.6;
    box-shadow: 0 0 0 0 rgba(103, 194, 58, 0.7);
  }
  70% {
    transform: scale(1.1);
    opacity: 1;
    box-shadow: 0 0 0 4px rgba(103, 194, 58, 0);
  }
  100% {
    transform: scale(0.9);
    opacity: 0.6;
    box-shadow: 0 0 0 0 rgba(103, 194, 58, 0);
  }
}
</style>
