<template>
  <div v-if="events.length" class="agent-inbox">
    <button type="button" class="toolbar-btn inbox-trigger" :aria-expanded="open"
      :title="`${events.length} event(s) no agent session picked up`" @click="open = !open">
      Inbox <span class="inbox-count">{{ events.length }}</span>
    </button>
    <div v-if="open" class="inbox-panel" role="dialog" aria-label="Agent inbox">
      <p class="inbox-hint">Events that no chat session picked up. Send one to this chat to let the agent handle it.</p>
      <p v-if="error" class="inbox-error" role="alert">{{ error }}</p>
      <ul>
        <li v-for="event in events" :key="event.id" class="inbox-item">
          <div class="inbox-line">
            <strong>{{ label(event) }}</strong>
            <time>{{ when(event.created_at) }}</time>
          </div>
          <div class="inbox-summary">{{ summary(event) }}</div>
          <div class="inbox-actions">
            <button type="button" class="route" :disabled="!currentSessionId || busy === event.id"
              :title="currentSessionId ? 'Let the agent in this chat handle it' : 'Open or start a chat first'"
              @click="route(event)">Send to this chat</button>
            <button type="button" class="dismiss" :disabled="busy === event.id" @click="dismiss(event)">Dismiss</button>
          </div>
        </li>
      </ul>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'

import {
  dismissAgentEvent, INBOX_CHANGED_EVENT, listInboxEvents, routeAgentEvent, type AgentEvent,
} from '../api/agentEvents'

const props = defineProps<{ currentSessionId?: string }>()

const events = ref<AgentEvent[]>([])
const open = ref(false)
const busy = ref<number | null>(null)
const error = ref('')

const LABELS: Record<string, string> = {
  safety_trip: 'Safety trip',
  lease_expired: 'Lease ended',
  device_offline: 'Device offline',
  device_online: 'Device back online',
  run_event: 'Run event',
}

function label(event: AgentEvent) {
  return LABELS[event.kind] || event.kind
}

function summary(event: AgentEvent) {
  const p = event.payload || {}
  if (event.kind === 'safety_trip') return `${p.cam_id || 'camera'} read ${p.temp_c} °C (limit ${p.limit_c} °C); outputs off.`
  if (event.kind === 'lease_expired') return `${p.resource || 'device'} (${p.owner || 'owner'}): ${p.reason || 'expired'}`
  if (event.kind === 'device_offline' || event.kind === 'device_online') return String(p.device_id || 'device')
  const run = p.links?.run_id || p.run_id
  return [run ? `run ${run}` : '', p.status || p.event || '', p.reason || ''].filter(Boolean).join(' · ')
}

function when(value: string) {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString()
}

async function refresh() {
  try {
    const { data } = await listInboxEvents()
    events.value = data?.events || []
    if (!events.value.length) open.value = false
  } catch {
    // The inbox is a fallback view; a failed refresh keeps the last list.
  }
}

async function act(event: AgentEvent, call: () => Promise<unknown>) {
  busy.value = event.id
  error.value = ''
  try {
    await call()
    events.value = events.value.filter(item => item.id !== event.id)
    if (!events.value.length) open.value = false
  } catch (exc: any) {
    error.value = exc?.response?.data?.detail || exc?.message || 'Request failed'
  } finally {
    busy.value = null
  }
}

const route = (event: AgentEvent) => props.currentSessionId
  && act(event, () => routeAgentEvent(event.id, props.currentSessionId as string))
const dismiss = (event: AgentEvent) => act(event, () => dismissAgentEvent(event.id))

onMounted(() => {
  void refresh()
  window.addEventListener(INBOX_CHANGED_EVENT, refresh)
})
onBeforeUnmount(() => window.removeEventListener(INBOX_CHANGED_EVENT, refresh))

defineExpose({ refresh })
</script>

<style scoped>
.agent-inbox { position: relative; }
.inbox-trigger { gap: 6px; }
.inbox-count {
  min-width: 18px; padding: 0 5px; border-radius: 9px;
  background: var(--el-color-warning); color: #fff; font-size: 12px; line-height: 18px;
}
.inbox-panel {
  position: absolute; bottom: calc(100% + 8px); left: 0; z-index: 20;
  width: 340px; max-height: 360px; overflow: auto; padding: 10px;
  background: var(--el-bg-color-overlay, #fff); border: 1px solid var(--el-border-color);
  border-radius: 8px; box-shadow: var(--el-box-shadow-light);
}
.inbox-panel ul { list-style: none; margin: 0; padding: 0; }
.inbox-hint { margin: 0 0 8px; font-size: 12px; color: var(--el-text-color-secondary); }
.inbox-error { margin: 0 0 8px; font-size: 12px; color: var(--el-color-danger); }
.inbox-item { padding: 8px 0; border-top: 1px solid var(--el-border-color-lighter); }
.inbox-line { display: flex; justify-content: space-between; gap: 8px; font-size: 13px; }
.inbox-line time { color: var(--el-text-color-secondary); font-size: 12px; }
.inbox-summary { margin: 4px 0 6px; font-size: 12px; color: var(--el-text-color-regular); }
.inbox-actions { display: flex; gap: 8px; }
.inbox-actions button {
  padding: 2px 8px; font-size: 12px; border-radius: 4px; cursor: pointer;
  border: 1px solid var(--el-border-color); background: transparent;
}
.inbox-actions .route:not(:disabled) { border-color: var(--el-color-primary); color: var(--el-color-primary); }
.inbox-actions button:disabled { opacity: 0.5; cursor: not-allowed; }
</style>
