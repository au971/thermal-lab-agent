<template>
  <div class="tool-group">
    <component :is="single ? 'div' : 'details'">
      <summary v-if="!single" class="group-summary">
        {{ tools.length }} tool calls<span v-if="cancelled"> · {{ cancelled }} cancelled</span><span v-if="running" class="running"> · Running {{ displayName(running.name) }}</span>
      </summary>
      <div class="tool-calls" :class="{ grouped: !single }">
        <details v-for="(tool, i) in tools" :key="i + '-' + tool.id" :class="['tool-call', tool.status]">
          <summary class="tool-line" :title="tool.name + ' · ' + statusLabel(tool)">
            <span class="tool-dot" :class="tool.status" aria-hidden="true"></span>
            <span class="tool-label">
              <span class="tool-name">{{ displayName(tool.name) }}</span>
              <span v-if="outcomeLabels[tool.status]" class="outcome">{{ outcomeLabels[tool.status] }}</span>
              <span v-else class="visually-hidden">{{ statusLabel(tool) }}</span>
            </span>
            <span class="tool-command">{{ tool.command }}</span>
            <button
              v-if="runIdOf(tool)"
              type="button"
              class="activity-link"
              :title="'Show ' + runIdOf(tool) + ' in Activity'"
              @click.prevent.stop="emit('open-run', runIdOf(tool))"
            >Activity</button>
            <span class="tool-duration">{{ tool.status === 'running' ? 'Running' : tool.durationMs != null ? (tool.durationMs / 1000).toFixed(1) + 's' : '' }}</span>
          </summary>
          <div class="tool-detail">
            <code>{{ tool.name }}</code> · {{ statusLabel(tool) }}
            <pre v-if="tool.command">{{ tool.command }}</pre>
            <pre v-if="tool.error" class="tool-error">{{ tool.error }}</pre>
            <pre v-else-if="tool.result">{{ tool.result }}</pre>
          </div>
        </details>
      </div>
    </component>
  </div>
</template>

<script setup lang="ts">
import type { Row } from '../types/ui'
import { computed, type PropType } from 'vue'
const props = defineProps({ tools: { type: Array as PropType<Row[]>, required: true } })
const emit = defineEmits(['open-run'])
// tool_run starts a protocol run and names it in its result; link to it.
const RUN_TOOLS = new Set(['tool_run'])
const RUN_ID = /\bprotocol_\d{8}_\d{6}(?:_\d{3})?\b/
function runIdOf(tool: Row) {
  if (!RUN_TOOLS.has(tool?.name) || tool.status === 'error') return ''
  return String(tool.result || '').match(RUN_ID)?.[0] || ''
}
const single = computed(() => props.tools.length === 1)
const running = computed(() => props.tools.find(tool => tool.status === 'running'))
const cancelled = computed(() => props.tools.filter(tool => tool.status === 'cancelled').length)
const outcomeLabels: Record<string, string> = { approved: 'Approved', modified: 'Revision requested', cancelled: 'Cancelled' }
const statuses: Record<string, string> = { running: 'Running', ok: 'Returned', success: 'Succeeded', error: 'Failed', unknown: 'Outcome unavailable' }

function statusLabel(tool: Row) {
  return outcomeLabels[tool.status] || statuses[tool.status] || statuses.unknown
}

function displayName(name: string) {
  const label = (name || 'Tool').replace(/^tool_/, '').replaceAll('_', ' ')
  return label.charAt(0).toUpperCase() + label.slice(1)
}

</script>

<style scoped>
.tool-group { container-type: inline-size; margin: 5px 0; max-width: 100%; font-size: 12px; color: var(--el-text-color-regular); }
summary { cursor: pointer; }
.group-summary { padding: 2px 0; width: fit-content; }
.running { color: var(--el-color-primary); }
.tool-calls { display: grid; gap: 3px; min-width: 0; }
.tool-calls.grouped { margin: 4px 0 6px 5px; border-left: 1px solid var(--el-border-color); padding-left: 8px; }
.tool-call { min-width: 0; border-radius: 5px; background: var(--el-fill-color-light); font-size: 11px; }
.tool-line {
  display: grid; grid-template-columns: 6px minmax(0, 35%) minmax(0, 1fr) auto 6.5ch;
  align-items: center; gap: 6px; padding: 4px 7px; line-height: 1.5;
}
.tool-line::-webkit-details-marker { display: none; }
.tool-line:focus-visible { outline: 2px solid var(--el-color-primary); outline-offset: -2px; }
.tool-dot { width: 5px; height: 5px; border-radius: 50%; background: var(--el-text-color-secondary); }
.tool-dot.ok, .tool-dot.approved, .tool-dot.success { background: var(--el-color-success); }
.tool-dot.cancelled, .tool-dot.modified { background: var(--el-color-warning); }
.tool-dot.running { background: var(--el-color-primary); }
.tool-dot.error { background: var(--el-color-danger); }
.tool-label { display: flex; align-items: baseline; gap: 4px; min-width: 0; }
.tool-name, .tool-command, .outcome { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tool-name { font-weight: 550; }
.outcome { flex-shrink: 0; max-width: 65%; color: var(--el-text-color-secondary); font-size: 0.95em; }
.tool-command { color: var(--el-text-color-secondary); }
.activity-link { border: 0; background: none; padding: 0; font-size: 11px; color: var(--el-color-primary); cursor: pointer; }
.activity-link:hover { text-decoration: underline; }
.tool-duration { grid-column: -2; text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
.tool-detail { padding: 3px 8px 7px; overflow-wrap: anywhere; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 14em; overflow: auto; margin: 4px 0; }
.tool-error { color: var(--el-color-danger); }
.visually-hidden { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
@container (max-width: 330px) {
  .tool-line { grid-template-columns: 6px minmax(0, 1fr) auto 6.5ch; }
  .tool-command { display: none; }
}
</style>
