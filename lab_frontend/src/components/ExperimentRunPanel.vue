<template>
  <!-- Only the approval step remains. Run progress and results are reported in
       the agent conversation; downloads/deletion live in History. -->
  <ChatPrompt v-if="run && awaitingApproval && !approvalBlocked" title="Confirm experiment">
    <p class="run-summary"><strong>{{ title }}</strong></p>
    <dl class="run-values">
      <div v-if="run.plan.kind !== 'protocol'"><dt>Estimated duration</dt><dd>{{ duration(plannedDuration) }}</dd></div>
      <div v-if="run.plan.cam_id"><dt>Camera</dt><dd>{{ run.plan.cam_id }}</dd></div>
      <div v-if="run.plan.target_c != null"><dt>Target</dt><dd>{{ number(run.plan.target_c, '°C') }}</dd></div>
      <div v-if="powerSupplyLabel"><dt>Power supply</dt><dd>{{ powerSupplyLabel }}</dd></div>
      <div v-if="run.plan.max_power_w != null || run.plan.max_temp_c != null"><dt>Power / temperature limits</dt><dd>{{ number(run.plan.max_power_w, 'W') }} / {{ number(run.plan.max_temp_c, '°C') }}</dd></div>
      <div v-if="run.plan.trip_power_w != null"><dt>Power trip</dt><dd>{{ number(run.plan.trip_power_w, 'W') }}</dd></div>
    </dl>
    <template v-if="run.plan.kind === 'protocol'">
      <p class="run-note">
        Agent protocol using {{ protocolDevices }}.
        <template v-if="Object.keys(run.plan.safety || {}).length">
          Safety {{ JSON.stringify(run.plan.safety) }}.
        </template>
        The full source is recorded with the run and shown in History.
        <template v-if="run.plan.max_duration_sec">
          Time budget ≤ {{ duration(run.plan.max_duration_sec) }}.
        </template>
      </p>
    </template>
    <template v-if="run.plan.spec">
      <ol><li v-for="(step, i) in run.plan.spec.steps" :key="i">{{ stepLabel(step) }}</li></ol>
      <p>{{ criterionLabel }}. Chart sample every {{ chartSampleSec }} s.</p>
      <p>Supply limits {{ number(run.plan.spec.safety.max_voltage_v, 'V') }} / {{ number(run.plan.spec.safety.max_current_a, 'A', 3) }}.
        Resistance probe {{ run.plan.expected_resistance_ohm?.join(' to ') }} ohms.</p>
      <p>Up to {{ run.plan.max_attempts }} attempt(s) within {{ duration(run.plan.max_total_sec) }}.
        <template v-if="(run.plan.max_attempts || 1) > 1">Approval includes reheating for a longer hold if the steady-state check fails.</template></p>
    </template>
    <p v-if="readError" class="run-note" role="alert">Could not refresh the plan. Waiting for the server to reconnect.</p>
    <p v-if="actionError" class="run-note" role="alert">{{ actionError }}</p>
    <template #actions>
      <el-button
        size="small"
        :disabled="!!pendingAction"
        :loading="pendingAction === 'modify'"
        @click="modifyRun"
      >Modify</el-button>
      <el-button
        size="small"
        :disabled="!!pendingAction"
        :loading="pendingAction === 'cancel'"
        @click="submitDecision('cancel')"
      >Cancel</el-button>
      <el-button
        size="small"
        type="primary"
        :disabled="!!pendingAction || readError"
        :loading="pendingAction === 'approve'"
        @click="submitDecision('approve')"
      >Confirm and run</el-button>
    </template>
  </ChatPrompt>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { ElMessageBox } from 'element-plus'
import ChatPrompt from './ChatPrompt.vue'
import {
  approveExperimentRun,
  cancelExperimentRun,
  getExperimentRun,
  type ExperimentRun,
  type ExperimentStep,
} from '../api/experimentRuns'

const props = defineProps<{
  runId: string
  recoveryOnly?: boolean
  approvalTarget?: HTMLElement | null
  approvalBlocked?: boolean
}>()
const emit = defineEmits<{
  (event: 'modify', payload: { runId: string; changes: string }): void
}>()

const run = ref<ExperimentRun | null>(null)
const readError = ref(false)
const pendingAction = ref<'approve' | 'cancel' | 'modify' | null>(null)
const actionError = ref('')
let timer: ReturnType<typeof setInterval>
let reading = false
let mounted = false
let revision = 0

const readable = (value: string) => value.replace(/_/g, ' ').replace(/^./, char => char.toUpperCase())
const number = (value: number | null | undefined, unit: string, digits = 2) =>
  value == null || !Number.isFinite(value) ? 'Unavailable' : `${Number(value.toFixed(digits))} ${unit}`
const duration = (value: number | null | undefined) => {
  if (value == null || !Number.isFinite(value) || value < 0) return 'Unavailable'
  const seconds = Math.floor(value)
  const minutes = Math.floor(seconds / 60)
  return minutes ? `${minutes}m ${seconds % 60}s` : `${seconds}s`
}
const awaitingApproval = computed(() => run.value?.status === 'awaiting_approval')
const title = computed(() => run.value?.plan.name?.trim() || 'Experiment')
const powerSupplyLabel = computed(() => {
  const plan = run.value?.plan
  const device = plan?.device_id?.toUpperCase()
  return device === 'SPD3303C' && plan?.channel ? `${device} · ${plan.channel}` : device
})
const protocolDevices = computed(() => {
  const devices = run.value?.plan.devices ?? []
  return devices.length ? devices.join(', ') : 'no bound devices'
})
const criterionLabel = computed(() => run.value?.plan.criterion === 'steady_holds' ? 'Verify two adjacent 120 s windows for each hold' : 'Complete the approved steps')
const chartSampleSec = computed(() => run.value?.plan.sample_sec ?? run.value?.plan.spec?.sample_sec ?? null)
const plannedDuration = computed(() => {
  const plan = run.value?.plan
  if (plan?.planned_sec != null) return plan.planned_sec
  return plan && (plan.baseline_sec || 0) + plan.ramp_sec + plan.hold_sec + (plan.cool_sec || 0)
})

function stepLabel(step: ExperimentStep) {
  const parts = [step.title || readable(step.type)]
  if (step.target_c != null) parts.push(number(step.target_c, '°C'))
  if (step.power_w != null) parts.push(number(step.power_w, 'W'))
  if (step.duration_sec && step.type === 'ramp_temp') parts.push('ramp ' + duration(step.duration_sec))
  if (step.until.temp_stable) parts.push('until stable')
  if (step.until.temp_below != null) parts.push('at or below ' + number(step.until.temp_below, '°C'))
  if (step.until.temp_at_least != null) parts.push('at or above ' + number(step.until.temp_at_least, '°C'))
  parts.push('up to ' + duration(step.until.max_sec))
  return parts.join(' · ')
}

async function refresh() {
  if (!mounted || !props.runId || reading || pendingAction.value) return
  if (run.value && run.value.status !== 'awaiting_approval') return
  reading = true
  const requestRevision = revision
  try {
    const { data } = await getExperimentRun(props.runId)
    if (mounted && requestRevision === revision) {
      if (run.value?.run_id !== data?.run_id) actionError.value = ''
      run.value = data
      readError.value = false
    }
  } catch {
    if (mounted && requestRevision === revision) readError.value = true
  } finally {
    reading = false
  }
}

watch(() => props.runId, () => {
  revision++
  run.value = null
  readError.value = false
  void refresh()
})

async function modifyRun() {
  if (!run.value || pendingAction.value) return
  let changes = ''
  try {
    const result = await ElMessageBox.prompt(
      'What should change?', 'Modify experiment',
      { inputPlaceholder: 'e.g. lower the target or shorten the hold',
        confirmButtonText: 'Submit', cancelButtonText: 'Cancel' },
    )
    changes = String(result.value || '').trim()
  } catch (error) {
    return
  }
  if (!changes) return
  const id = run.value.run_id
  revision++
  pendingAction.value = 'modify'
  actionError.value = ''
  try {
    await cancelExperimentRun(id)
    emit('modify', { runId: id, changes })
  } catch (error) {
    const detail = (error as { response?: { data?: { detail?: unknown } } }).response?.data?.detail
    actionError.value = typeof detail === 'string' ? detail
      : 'The server did not confirm the withdraw request.'
  } finally {
    pendingAction.value = null
    void refresh()
  }
}

async function submitDecision(action: 'approve' | 'cancel') {
  if (!run.value || pendingAction.value) return
  const id = run.value.run_id
  revision++
  pendingAction.value = action
  actionError.value = ''
  try {
    const { data } = await (action === 'approve' ? approveExperimentRun(id) : cancelExperimentRun(id))
    if (mounted) {
      run.value = data
      readError.value = false
    }
  } catch (error) {
    const detail = (error as { response?: { data?: { detail?: unknown } } }).response?.data?.detail
    actionError.value = typeof detail === 'string' ? detail
      : 'The server did not confirm the request. Refreshing the run state.'
  } finally {
    pendingAction.value = null
    void refresh()
  }
}

onMounted(() => {
  mounted = true
  void refresh()
  timer = setInterval(refresh, 2000)
  window.addEventListener('online', refresh)
  window.addEventListener('focus', refresh)
})

onUnmounted(() => {
  mounted = false
  clearInterval(timer)
  window.removeEventListener('online', refresh)
  window.removeEventListener('focus', refresh)
})
</script>

<style scoped>
.run-summary { margin: 0; min-width: 0; line-height: 1.4; }
.run-values {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(125px, 1fr));
  gap: 8px 12px;
  margin: 10px 0 0;
}
.run-values dt { color: var(--el-text-color-secondary); }
.run-values dd { margin: 2px 0 0; }
.run-note { margin: 6px 0 0; line-height: 1.4; }
</style>
