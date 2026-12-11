<template>
  <section class="experiment-toolbar" aria-label="Experiment controls">
    <div class="toolbar-row">
      <div class="data-tools">
        <div class="view-switch" role="group" aria-label="Data view">
          <button
            v-for="mode in ['chart', 'table']" :key="mode" type="button"
            :aria-pressed="viewMode === mode"
            @click="$emit('update:viewMode', mode)"
          >{{ mode === 'chart' ? 'Chart' : 'Table' }}</button>
        </div>

        <el-popover placement="bottom-start" trigger="click">
          <template #reference>
            <button class="menu-button" type="button">Columns <el-icon><ArrowDown /></el-icon></button>
          </template>
          <el-checkbox-group
            class="column-list" aria-label="Visible columns" size="small"
            :model-value="selectedColumns" @update:model-value="$emit('update:selectedColumns', $event)"
            @change="$emit('columns-change')"
          >
            <el-checkbox value="time">Time</el-checkbox>
            <el-checkbox value="elapsed">Elapsed</el-checkbox>
            <template v-for="(label, idx) in chartConfig.data_labels" :key="idx">
              <el-checkbox v-if="isDataIndexVisible(Number(idx) + 1)" :value="'data' + (Number(idx) + 1)">
                {{ label }}
              </el-checkbox>
            </template>
            <el-checkbox value="voltage">{{ chartConfig.voltage_label }}</el-checkbox>
            <el-checkbox value="current">{{ chartConfig.current_label }}</el-checkbox>
          </el-checkbox-group>
        </el-popover>

        <el-dropdown trigger="click" @command="$emit('export-command', $event)">
          <button class="menu-button" type="button">Export <el-icon><ArrowDown /></el-icon></button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="csv">Merge CSVs</el-dropdown-item>
              <el-dropdown-item command="image">Save Images</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>

      <div
        v-click-outside="dismissTiming" class="timing" @keydown.esc="closeTiming"
        @focusout="leaveTiming"
      >
        <button
          ref="timingTrigger" class="menu-button timing-trigger" type="button"
          :aria-expanded="timingOpen" :aria-controls="timingId"
          @click="timingOpen = !timingOpen"
        >Timing <el-icon><ArrowDown /></el-icon></button>
        <div :id="timingId" :class="['timing-fields', { 'is-open': timingOpen }]" role="group" aria-label="Experiment timing">
          <div v-for="group in timingGroups" :key="group.label" class="timing-group">
            <span class="timing-label">{{ group.label }}</span>
            <label v-for="field in group.fields" :key="field.key" class="timing-field">
              <input
                type="number" :aria-label="field.label" :disabled="isRecording" :value="(props as Row)[field.key]"
                :style="{ width: Math.max(2, String((props as Row)[field.key]).length) + 'ch' }"
                @input="($emit as Callback)('update:' + field.key, ($event.target as HTMLInputElement).value); $emit('timing-change')"
              />
              <span>{{ field.unit }}</span>
            </label>
          </div>
        </div>
      </div>

      <div class="run-actions">
        <span v-if="isRecording" class="run-label" role="status" :title="runLabel">{{ runLabel }}</span>
        <div v-else class="device-options" role="group" aria-label="Heating devices">
          <el-checkbox v-for="device in ['DC', 'Laser']" :key="device" :model-value="devices[device]"
            :disabled="pending" @change="$emit('start-mode-change', toggleDevice(startMode, device))"
          >{{ device }}</el-checkbox>
        </div>
        <button v-if="isRecording" class="run-button stop" type="button" :disabled="pending"
          @click="$emit('stop-experiment')">Stop</button>
        <button v-else class="run-button start" type="button" :disabled="pending"
          :title="monitorOnly ? 'Start temperature monitoring only' : undefined"
          @click="$emit('start-experiment')">{{ monitorOnly ? 'Monitor' : 'Start' }}</button>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import type { PropType } from 'vue'
import type { Callback, Row } from '../types/ui'
import { isDataIndexVisible } from '../composables/cameraList'
import { computed, ref, useId } from 'vue'
import { selectedDevices, toggleDevice } from '../utils/startModes'
import { ClickOutside as vClickOutside } from 'element-plus'
import { ArrowDown } from '@element-plus/icons-vue'

const props = defineProps({
  chartConfig: { type: Object as PropType<Row>, required: true },
  selectedColumns: { type: Array as PropType<string[]>, required: true },
  viewMode: { type: String, required: true },
  isRecording: { type: Boolean, required: true },
  heatMin: { type: [Number, String], required: true },
  heatSec: { type: [Number, String], required: true },
  coolMin: { type: [Number, String], required: true },
  coolSec: { type: [Number, String], required: true },
  sampleSec: { type: [Number, String], required: true },
  startMode: { type: String, required: true },
  runLabel: String,
  pending: Boolean
})

defineEmits([
  'update:viewMode', 'update:selectedColumns', 'columns-change', 'export-command',
  'update:heatMin', 'update:heatSec', 'update:coolMin', 'update:coolSec', 'update:sampleSec',
  'start-experiment', 'stop-experiment', 'start-mode-change', 'timing-change'
])

const devices = computed(() => selectedDevices(props.startMode))
const monitorOnly = computed(() => !devices.value.DC && !devices.value.Laser)
const timingGroups = [
  { label: 'Heat', fields: [
    { key: 'heatMin', label: 'Heating minutes', unit: 'm' }, { key: 'heatSec', label: 'Heating seconds', unit: 's' }
  ] },
  { label: 'Cool', fields: [
    { key: 'coolMin', label: 'Cooling minutes', unit: 'm' }, { key: 'coolSec', label: 'Cooling seconds', unit: 's' }
  ] },
  { label: 'Sample', fields: [{ key: 'sampleSec', label: 'Sample interval in seconds', unit: 's' }] }
]
const timingOpen = ref(false)
const timingTrigger = ref<HTMLElement | null>(null)
const timingId = useId()

function dismissTiming() {
  timingOpen.value = false
}

function closeTiming() {
  if (timingOpen.value) {
    dismissTiming()
    timingTrigger.value?.focus()
  }
}

function leaveTiming(event: FocusEvent) {
  if (!(event.currentTarget as HTMLElement).contains(event.relatedTarget as Node | null)) dismissTiming()
}
</script>

<style scoped>
.experiment-toolbar {
  container: experiment-tools / inline-size;
  position: relative;
  z-index: 1;
  margin-bottom: 10px;
  flex: none;
  min-width: 0;
  border: 1px solid var(--el-border-color-light);
  border-radius: 6px;
  background: var(--el-bg-color);
  color: var(--el-text-color-primary);
  font-size: 12px;
  line-height: 1.25;
}
.toolbar-row, .data-tools, .view-switch, .timing-fields, .timing-group,
.timing-field, .menu-button {
  display: flex;
  align-items: center;
}
/* Three equal tracks keep the timing capsule on the true center line. The
   side groups wrap internally instead of switching layout at a breakpoint. */
.toolbar-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
  align-items: center;
  gap: 6px 10px;
  padding: 7px 9px;
}
.data-tools { justify-self: start; gap: 4px; flex-wrap: wrap; min-width: 0; }
.timing { justify-self: center; }
.run-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 6px 12px;
  min-width: 0;
  justify-self: end;
}
.run-label { max-width: 10em; text-align: end; color: var(--el-text-color-regular); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.device-options { display: flex; align-items: center; justify-content: flex-end; gap: 10px; }
.device-options .el-checkbox {
  --el-checkbox-font-size: 12px;
  --el-checkbox-font-weight: 400;
  height: 32px;
  margin: 0;
}
.device-options :deep(.el-checkbox__label) { padding-inline-start: 5px; }
button {
  box-sizing: border-box;
  border: none;
  font: inherit;
  cursor: pointer;
  white-space: nowrap;
  color: inherit;
}
button:focus-visible, input:focus-visible { outline: 2px solid var(--el-color-primary); outline-offset: -2px; }
.view-switch, .timing-fields, .timing-trigger {
  box-sizing: border-box;
  height: 32px;
  border: 1px solid var(--el-border-color-light);
  border-radius: 6px;
  background: var(--el-fill-color-light);
}
.view-switch { padding: 2px; gap: 2px; }
.view-switch button {
  height: 100%;
  padding: 0 8px;
  border-radius: 4px;
  background: transparent;
  color: var(--el-text-color-regular);
}
.view-switch button[aria-pressed="true"] {
  font-weight: 600;
  color: var(--el-text-color-primary);
  background: var(--el-bg-color-overlay);
  box-shadow: 0 1px 3px #0002;
}
.menu-button {
  gap: 4px;
  height: 32px;
  padding: 0 6px;
  border-radius: 6px;
  color: var(--el-text-color-regular);
  background: transparent;
  font-size: 12px;
}
.menu-button:hover, .view-switch button[aria-pressed="false"]:hover { background: var(--el-fill-color); }
.menu-button .el-icon { font-size: 11px; }
.column-list { display: grid; }
.timing { position: relative; }
.timing-trigger { display: none; padding: 0 9px; background: var(--el-fill-color-light); }
.timing-fields { padding: 0 2px; }
.timing-group { gap: 2px; padding: 0 6px; }
.timing-group + .timing-group { border-left: 1px solid var(--el-border-color); }
.timing-label { color: var(--el-text-color-regular); padding-right: 2px; }
.timing-field { color: var(--el-text-color-secondary); white-space: nowrap; }
.timing-field input {
  appearance: textfield;
  -moz-appearance: textfield;
  font: inherit;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  text-align: right;
  border: 0;
  border-radius: 2px;
  padding: 2px;
  color: var(--el-text-color-primary);
  background: transparent;
}
.timing-field input::-webkit-inner-spin-button, .timing-field input::-webkit-outer-spin-button { appearance: none; margin: 0; }
.timing-field input:enabled:hover, .timing-field input:focus-visible { background: var(--el-bg-color-overlay); }
.run-button { height: 32px; color: white; font-weight: 600; padding: 0 10px; border-radius: 6px; }
.start { background: #397442; }
.stop { background: #a3433c; }
.run-button:enabled:hover { filter: brightness(1.1); }
.run-button:focus-visible { outline-color: white; outline-offset: -3px; }
.run-actions button:disabled { opacity: .65; cursor: default; }

@container experiment-tools (max-width: 780px) {
  .timing-trigger { display: flex; }
  .timing-fields {
    position: absolute;
    z-index: 10;
    top: calc(100% + 5px);
    left: 0;
    display: none;
    height: auto;
    min-width: max-content;
    padding: 5px 8px;
    background: var(--el-bg-color-overlay);
    box-shadow: var(--el-box-shadow-light);
  }
  .timing-fields.is-open { display: grid; }
  .timing-group { padding: 5px 0; }
  .timing-label { flex: 1; padding-right: 12px; }
  .timing-group + .timing-group { border-left: none; border-top: 1px solid var(--el-border-color-lighter); }
}
</style>
