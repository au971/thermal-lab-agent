<template>
  <div class="activity-timeline">
    <div class="timeline-controls">
      <span v-if="scope?.operator_control" class="takeover-badge" :title="'Since ' + when(scope.operator_control.at)">
        Operator in control
      </span>
      <span v-else-if="running && kind !== 'task'" class="agent-badge">Agent driving</span>
      <div class="control-buttons">
        <button v-if="canPause" type="button" class="action-btn" :disabled="!!busy" @click="act('pause')">Pause</button>
        <button v-if="canResume" type="button" class="action-btn" :disabled="!!busy" @click="act('resume')">Resume</button>
        <button v-if="canStop" type="button" class="action-btn danger" :disabled="!!busy" @click="act('stop')">Stop</button>
        <button v-if="scope?.operator_control" type="button" class="action-btn primary" :disabled="!!busy"
          title="Clear the takeover and let the agent continue" @click="act('handback')">Hand back</button>
        <button v-else-if="canTakeOver" type="button" class="action-btn" :disabled="!!busy"
          title="Pause and keep the agent from steering this until you hand it back" @click="act('takeover')">Take over</button>
      </div>
    </div>
    <p v-if="error" class="timeline-error" role="alert">{{ error }}</p>
    <p v-if="loading && !items.length" class="timeline-empty">Loading activity…</p>
    <p v-else-if="!items.length" class="timeline-empty">No activity recorded yet.</p>
    <template v-else>
      <p v-if="origin" class="timeline-origin">Started {{ when(origin) }} · times are from the start</p>
      <ol class="timeline-list">
        <li v-for="item in items" :key="item.id" class="timeline-item" :class="'source-' + item.source">
          <span class="timeline-dot" aria-hidden="true" />
          <div class="timeline-head">
            <span class="timeline-title">{{ item.title }}</span>
            <time class="timeline-time" :datetime="item.at" :title="when(item.at)">{{ offset(item.at) }}</time>
          </div>
          <div v-if="runChips(item).length" class="timeline-run">
            <button
              v-for="chip in runChips(item)"
              :key="chip.run_id"
              type="button"
              class="run-chip"
              @click="$emit('select-run', chip.run_id)"
            >{{ chip.label }}</button>
          </div>
          <p v-if="item.summary" class="timeline-summary">{{ item.summary }}</p>
        </li>
        <li v-if="running && origin" class="timeline-item live-item" aria-live="polite">
          <span class="timeline-dot" aria-hidden="true" />
          <div class="timeline-head">
            <span class="timeline-title">{{ scope?.operator_control ? 'Paused by the operator' : 'Running' }}</span>
            <time class="timeline-time">{{ offset(nowIso) }}</time>
          </div>
          <p class="timeline-summary">Last update {{ ago(items[items.length - 1]?.at) }}</p>
        </li>
      </ol>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import { campaignAction } from '../api/campaigns'
import {
  getActivity, handBack, runCommand, takeOver,
  type ActivityItem, type ActivityKind, type ActivityScope,
} from '../api/activity'
import { formatLocalTime } from '../utils/time'

const props = withDefaults(defineProps<{
  kind: ActivityKind
  id: string
  status?: string
  pollMs?: number
}>(), { status: '', pollMs: 5000 })

const emit = defineEmits<{
  (e: 'select-run', runId: string): void
  (e: 'changed'): void
}>()

const items = ref<ActivityItem[]>([])
const scope = ref<ActivityScope | null>(null)
const loading = ref(false)
const busy = ref('')
const error = ref('')
let timer: ReturnType<typeof setInterval> | null = null
let revision = 0

const status = computed(() => String(scope.value?.status || props.status || ''))
const running = computed(() => ['running', 'queued'].includes(status.value))
// A request spans several runs; it is steered from each run, not as a whole.
const steerable = computed(() => props.kind !== 'task')
const canPause = computed(() => steerable.value && running.value)
const canResume = computed(() => steerable.value && status.value === 'paused' && !scope.value?.operator_control)
const canStop = computed(() => steerable.value && ['running', 'paused', 'queued', 'approved', 'draft', 'awaiting_approval'].includes(status.value))
const canTakeOver = computed(() => steerable.value && ['running', 'paused', 'queued'].includes(status.value))

const now = ref(Date.now())
const nowIso = computed(() => new Date(now.value).toISOString())
let clock: ReturnType<typeof setInterval> | null = null

const when = (value: string) => formatLocalTime(value)
// Times read from the first item: "+3m 12s" says more than a wall clock.
const origin = computed(() => items.value[0]?.at || scope.value?.started_at || '')
const span = (ms: number) => {
  const seconds = Math.max(0, Math.round(ms / 1000))
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  if (hours) return `${hours}h ${minutes}m`
  return minutes ? `${minutes}m ${String(seconds % 60).padStart(2, "0")}s` : `${seconds}s`
}
const offset = (value: string) => {
  const start = Date.parse(origin.value)
  const at = Date.parse(value)
  if (!Number.isFinite(start) || !Number.isFinite(at)) return when(value)
  return `+${span(at - start)}`
}
const ago = (value?: string) => {
  const at = Date.parse(value || '')
  return Number.isFinite(at) ? `${span(now.value - at)} ago` : '—'
}
// Which run an item belongs to, when that is not already the page's run.
function runChips(item: ActivityItem) {
  const chips = (item.merged || []).map(part => ({ run_id: part.run_id, label: part.label }))
  if (item.run_id && (props.kind !== 'run' || item.run_id !== props.id)) {
    chips.unshift({ run_id: item.run_id, label: item.run_name || item.run_id })
  }
  return chips
}

async function refresh() {
  if (!props.id) return
  const current = ++revision
  loading.value = true
  try {
    const { data } = await getActivity(props.kind, props.id)
    if (current !== revision) return
    items.value = data.items || []
    scope.value = data.scope || null
    error.value = ''
  } catch (exc: any) {
    if (current === revision) error.value = exc?.response?.data?.detail || 'Could not load the activity.'
  } finally {
    if (current === revision) loading.value = false
  }
}

async function act(action: 'pause' | 'resume' | 'stop' | 'takeover' | 'handback') {
  busy.value = action
  error.value = ''
  try {
    if (props.kind === 'task') return  // a request is steered run by run
    if (action === 'takeover') await takeOver(props.kind, props.id)
    else if (action === 'handback') await handBack(props.kind, props.id)
    else if (props.kind === 'campaign') await campaignAction(props.id, action)
    else await runCommand(props.id, action)
    emit('changed')
    await refresh()
  } catch (exc: any) {
    error.value = exc?.response?.data?.detail || `Could not ${action}.`
  } finally {
    busy.value = ''
  }
}

function startPolling() {
  stopPolling()
  void refresh()
  if (props.pollMs > 0) timer = setInterval(() => { void refresh() }, props.pollMs)
}
function stopPolling() {
  if (timer) clearInterval(timer)
  timer = null
}
// The live row ticks every second only while something runs.
watch(running, value => {
  if (clock) clearInterval(clock)
  clock = value ? setInterval(() => { now.value = Date.now() }, 1000) : null
  now.value = Date.now()
}, { immediate: true })

watch(() => [props.kind, props.id], () => {
  items.value = []
  scope.value = null
  startPolling()
}, { immediate: true })
onBeforeUnmount(() => {
  stopPolling()
  if (clock) clearInterval(clock)
})

defineExpose({ refresh })
</script>

<style scoped>
.activity-timeline { display: flex; flex-direction: column; gap: 10px; }
.timeline-controls { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
.control-buttons { display: flex; flex-wrap: wrap; gap: 6px; margin-left: auto; }
.takeover-badge, .agent-badge { font-size: 11px; padding: 2px 8px; border-radius: 999px; }
.takeover-badge { background: var(--el-color-warning-light-9); color: var(--el-color-warning); }
.agent-badge { background: var(--el-color-primary-light-9); color: var(--el-color-primary); }
.action-btn { border: 1px solid var(--el-border-color); background: var(--el-fill-color-blank); border-radius: 6px; padding: 5px 10px; font-size: 12px; cursor: pointer; }
.action-btn:hover { border-color: var(--el-color-primary-light-5); }
.action-btn.primary { border-color: var(--el-color-primary); color: var(--el-color-primary); }
.action-btn.danger { border-color: var(--el-color-danger-light-5); color: var(--el-color-danger); }
.action-btn:disabled { opacity: .6; cursor: default; }
.timeline-error { margin: 0; font-size: 12px; color: var(--el-color-danger); }
.timeline-empty { margin: 0; font-size: 12px; color: var(--el-text-color-secondary); }
.timeline-list { list-style: none; margin: 0; padding: 0 0 0 14px; border-left: 2px solid var(--el-border-color-lighter); display: flex; flex-direction: column; gap: 10px; }
.timeline-item { position: relative; padding-left: 8px; }
.timeline-dot { position: absolute; left: -20px; top: 4px; width: 10px; height: 10px; border-radius: 50%; background: var(--el-color-info-light-5); }
.source-agent_event .timeline-dot { background: var(--el-color-primary); }
.source-note .timeline-dot { background: var(--el-color-success); }
.source-measurement .timeline-dot { background: var(--el-color-warning); }
.live-item .timeline-dot { background: var(--el-color-primary); animation: live-pulse 1.4s ease-in-out infinite; }
.live-item .timeline-title { color: var(--el-color-primary); }
@keyframes live-pulse { 50% { opacity: .35; } }
@media (prefers-reduced-motion: reduce) { .live-item .timeline-dot { animation: none; } }
.timeline-origin { margin: 0; font-size: 11px; color: var(--el-text-color-secondary); }
.timeline-head { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; }
.timeline-title { font-size: 12px; font-weight: 600; }
.timeline-time { flex: none; font-size: 11px; color: var(--el-text-color-secondary); font-variant-numeric: tabular-nums; }
.timeline-run { margin-top: 2px; display: flex; flex-wrap: wrap; gap: 4px; }
.run-chip { border: 0; background: var(--el-fill-color); border-radius: 4px; padding: 1px 6px; font-size: 11px; color: var(--el-color-primary); cursor: pointer; }
.timeline-summary { margin: 3px 0 0; font-size: 12px; color: var(--el-text-color-regular); overflow-wrap: anywhere; }
</style>
