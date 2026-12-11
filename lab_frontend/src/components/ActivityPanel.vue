<template>
  <el-drawer
    :model-value="modelValue"
    direction="rtl"
    size="min(900px, 96vw)"
    :with-header="false"
    class="runs-drawer activity-drawer"
    @update:model-value="$emit('update:modelValue', $event)"
  >
    <div class="runs-shell">
      <LabDrawerHeader
        title="Activity"
        description="What the agent ran for each request, and what it measured."
        :busy="loading || refreshing"
        @refresh="refreshAll()"
        @close="$emit('update:modelValue', false)"
      />

      <div v-if="error" class="runs-error">{{ error }}</div>

      <div class="runs-body">
        <aside class="runs-list">
          <div v-if="sessionId" class="list-filter" role="group" aria-label="Which runs to show">
            <button type="button" class="filter-btn" :class="{ active: scope === 'chat' }" @click="scope = 'chat'">This chat</button>
            <button type="button" class="filter-btn" :class="{ active: scope === 'all' }" @click="scope = 'all'">All</button>
          </div>
          <div v-if="loading && !runs.length" class="runs-empty">Loading…</div>
          <div v-else-if="!runs.length" class="runs-empty">Nothing recorded yet.</div>
          <div v-else-if="!listedRuns.length" class="runs-empty">
            No runs in this chat yet.
            <button type="button" class="link-btn" @click="scope = 'all'">Show all</button>
          </div>
          <template v-for="item in listedRuns" :key="'group-' + item.run_id">
            <div class="run-entry" :class="{ active: item.synthetic ? selectedId === 'task:' + item.task_id : item.run_id === selectedId, 'group-entry': item.synthetic }">
              <button
                type="button"
                class="run-row"
                :class="{ 'task-row': item.synthetic }"
                :title="item.name"
                @click="item.synthetic ? selectTask(item) : selectRun(item.run_id)"
              >
                <span class="status-dot" :class="'status-' + item.status" :title="statusLabel(item.status)" aria-hidden="true" />
                <span class="run-name">{{ item.name }}</span>
                <span class="run-meta">
                  <span v-if="item.synthetic" class="run-meta-text">{{ item.children.length }} runs</span>
                  <span v-else-if="item.kind === 'campaign'" class="run-meta-text">Campaign</span>
                  <span v-if="showStatus(item.status)" class="run-status" :class="'status-' + item.status">{{ statusLabel(item.status) }}</span>
                  <span v-if="item.created_at" class="run-meta-time">{{ formatLocalTime(item.created_at) }}</span>
                </span>
              </button>
              <div class="item-row-actions">
                <button
                  type="button"
                  class="row-action trash"
                  :aria-label="'Delete ' + item.name"
                  :title="item.synthetic ? deleteGroupTitle(item) : deleteTitle(item)"
                  :disabled="(item.synthetic ? !canDeleteGroup(item) : !canDelete(item)) || deletingId === item.run_id"
                  @click.stop="item.synthetic ? deleteGroup(item) : deleteRunRow(item)"
                >
                  <ChatActionIcon name="Delete" aria-hidden="true" />
                </button>
              </div>
            </div>
            <div
              v-for="child in item.children"
              :key="child.run_id"
              class="run-entry child-entry"
              :class="{ active: child.run_id === selectedId }"
            >
              <button type="button" class="run-row child-run" :title="child.name" @click="selectRun(child.run_id)">
                <span class="status-dot" :class="'status-' + child.status" :title="statusLabel(child.status)" aria-hidden="true" />
                <span class="run-name">{{ child.name }}</span>
                <span class="run-meta">
                  <span v-if="showStatus(child.status)" class="run-status" :class="'status-' + child.status">{{ statusLabel(child.status) }}</span>
                  <span v-if="child.created_at" class="run-meta-time">{{ formatLocalTime(child.created_at) }}</span>
                </span>
              </button>
              <div class="item-row-actions">
                <button
                  type="button"
                  class="row-action trash"
                  :aria-label="'Delete ' + child.run_id"
                  :title="deleteTitle(child)"
                  :disabled="!canDelete(child) || deletingId === child.run_id"
                  @click.stop="deleteRunRow(child)"
                >
                  <ChatActionIcon name="Delete" aria-hidden="true" />
                </button>
              </div>
            </div>
          </template>
        </aside>


        <section class="runs-detail">
          <div v-if="!selected" class="runs-empty detail-empty">
            Select a campaign or run to follow what the agent did and why.
          </div>
          <RunDetail
            v-else
            ref="detailRef"
            :entry="selected"
            :runs="runs"
            @select-run="selectRun"
            @changed="refreshAll()"
            @error="message => (error = message)"
          >
            <template #after-title>
              <section class="detail-card timeline-card">
                <div class="card-title">Timeline</div>
                <ActivityTimeline
                  :kind="selected.synthetic ? 'task' : selected.kind === 'campaign' ? 'campaign' : 'run'"
                  :id="selected.synthetic ? selected.task_id : selected.run_id"
                  :status="selected.status"
                  @select-run="selectRun"
                  @changed="refreshAll()"
                />
              </section>
            </template>
          </RunDetail>
        </section>
      </div>
    </div>
  </el-drawer>
</template>

<script setup lang="ts">
import type { Row } from '../types/ui'
import { computed, onUnmounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import ActivityTimeline from './ActivityTimeline.vue'
import ChatActionIcon from './ChatActionIcon.vue'
import LabDrawerHeader from './LabDrawerHeader.vue'
import RunDetail from './RunDetail.vue'
import { formatLocalTime } from '../utils/time'
import { deleteExperimentRun, listExperimentRuns } from '../api/experimentRuns'
import { deleteCampaign } from '../api/campaigns'

// The agent activity view: campaigns (with their candidate runs) and
// standalone runs on the left; the selected entry's timeline (what the agent
// did, why, what came of it; pause / stop / take over) and detail on the right.
const props = defineProps({
  modelValue: { type: Boolean, default: false },
  // The open chat: "This chat" shows only what it started.
  sessionId: { type: String, default: '' },
  // Opened from a chat link: select this run.
  focusRunId: { type: String, default: '' },
})
defineEmits(['update:modelValue'])

const runs = ref<Row[]>([])
const selectedId = ref('')
const scope = ref('chat')
const loading = ref(false)
const refreshing = ref(false)
const deletingId = ref('')
const error = ref('')
const detailRef = ref<any>(null)
let poll: ReturnType<typeof setTimeout> | null = null
let reading = false

// A campaign's list status is its run status, not its own state (draft shows as
// awaiting_approval), so only truly active states block deletion. The backend
// still rejects anything it considers unfinished.
const CAMPAIGN_ACTIVE = new Set(['running', 'paused', 'queued', 'approved'])
const RUN_ACTIVE = new Set(['awaiting_approval', 'queued', 'running', 'paused'])
const isRealEntry = (item: Row) => !!item && !item.synthetic && item.kind !== 'task'
const canDelete = (item: Row) => {
  if (!isRealEntry(item)) return false
  const active = item.kind === 'campaign' ? CAMPAIGN_ACTIVE : RUN_ACTIVE
  return !active.has(item.status)
}
const deleteTitle = (item: Row) => {
  if (canDelete(item)) return 'Delete'
  return item.kind === 'campaign'
    ? 'Stop this campaign before deleting it'
    : 'Wait for this run to finish before deleting it'
}
const canDeleteGroup = (item: Row) => (item?.children || []).length > 0 && item.children.every(canDelete)
const deleteGroupTitle = (item: Row) => canDeleteGroup(item)
  ? `Delete all ${item.children.length} runs`
  : 'Wait for every run to finish before deleting'


const treeRuns = computed(() => {
  // Execution records (protocol children) are details, not list rows.
  const visible = runs.value.filter(run => run.role !== 'execution')
  const ids = new Set(visible.map(run => run.run_id))
  const childrenByParent = new Map()
  const taskGroups = new Map()
  const roots = []
  for (const run of visible) {
    if (run.parent_run_id && ids.has(run.parent_run_id)) {
      const list = childrenByParent.get(run.parent_run_id) || []
      list.push(run)
      childrenByParent.set(run.parent_run_id, list)
    } else if (run.task_id && !run.campaign_id && run.role === 'experiment') {
      const list = taskGroups.get(run.task_id) || []
      list.push(run)
      taskGroups.set(run.task_id, list)
    } else {
      roots.push(run)
    }
  }
  const taskNodes = []
  for (const [taskId, list] of taskGroups.entries()) {
    if (list.length === 1) {
      roots.push(list[0])
      continue
    }
    const ordered = [...list].sort((a, b) =>
      String(a.created_at || '').localeCompare(String(b.created_at || '')))
    taskNodes.push({
      run_id: `task:${taskId}`, task_id: taskId, kind: 'task',
      // Named after the user's request that started these runs.
      name: ordered.find(run => run.task_title)?.task_title || taskId,
      status: groupStatus(ordered), synthetic: true,
      session_id: ordered.find(run => run.session_id)?.session_id || null,
      created_at: ordered[ordered.length - 1]?.created_at,
      children: ordered,
    })
  }
  const all = [...roots, ...taskNodes]
  all.sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')))
  return all.map(run => ({
    ...run,
    children: run.children || childrenByParent.get(run.run_id) || [],
  }))
})
// One status for a request's runs: active beats failed beats done.
function groupStatus(list: Row) {
  const statuses = list.map((run: Row) => run.status)
  for (const status of ['running', 'paused', 'queued', 'awaiting_approval', 'failed', 'interrupted']) {
    if (statuses.includes(status)) return status
  }
  return statuses.every((status: string) => status === 'succeeded') ? 'succeeded' : (statuses.at(-1) || '')
}
const listedRuns = computed(() => {
  if (scope.value !== 'chat' || !props.sessionId) return treeRuns.value
  return treeRuns.value.filter(item => item.session_id === props.sessionId)
})
// A finished run needs no label: its dot says it. Anything else is spelled out.
const showStatus = (status: string) => !!status && status !== 'succeeded' && status !== 'completed'
const selected = computed(() => {
  const id = selectedId.value
  if (!id) return null
  if (id.startsWith('task:')) return treeRuns.value.find(item => item.run_id === id) || null
  return runs.value.find(run => run.run_id === id) || { run_id: id, kind: '', status: '' }
})

const statusLabel = (value: any) => String(value || '').replace(/_/g, ' ').replace(/^./, c => c.toUpperCase())

async function refreshAll() {
  if (reading) return
  reading = true
  refreshing.value = true
  try {
    const { data } = await listExperimentRuns({ limit: 100 })
    runs.value = Array.isArray(data) ? data : []
    error.value = ''
    await detailRef.value?.refresh?.()
  } catch (exc: any) {
    error.value = 'Could not load activity. Waiting for the server to reconnect.'
  } finally {
    reading = false
    refreshing.value = false
  }
}

function selectRun(runId: string) {
  selectedId.value = runId
}

function selectTask(item: Row) {
  selectedId.value = `task:${item.task_id}`
}

async function deleteGroup(item: Row) {
  const children = item.children || []
  if (!children.length || !canDeleteGroup(item)) return
  try {
    await ElMessageBox.confirm(
      `Delete all ${children.length} runs of "${item.name}"? Their records and samples are removed. This cannot be undone.`,
      'Delete runs',
      { type: 'warning', confirmButtonText: 'Delete', cancelButtonText: 'Cancel' },
    )
  } catch { return }
  deletingId.value = item.run_id
  const failed = []
  for (const child of children) {
    try {
      await deleteExperimentRun(child.run_id)
    } catch (exc: any) {
      failed.push(child.run_id)
    }
  }
  deletingId.value = ''
  if (selectedId.value === 'task:' + item.task_id) selectedId.value = ''
  if (failed.length) ElMessage.error(`Could not delete ${failed.join(', ')}`)
  else ElMessage.success('Runs deleted')
  await refreshAll()
}

async function deleteRunRow(item: Row) {
  const isCampaign = item.kind === 'campaign'
  try {
    await ElMessageBox.confirm(
      isCampaign
        ? `Delete campaign ${item.run_id}? Its candidates and report are removed. This cannot be undone.`
        : `Delete run ${item.run_id}? Its record and stored samples are removed. This cannot be undone.`,
      isCampaign ? 'Delete campaign' : 'Delete run',
      { type: 'warning', confirmButtonText: 'Delete', cancelButtonText: 'Cancel' },
    )
  } catch { return }
  deletingId.value = item.run_id
  try {
    if (isCampaign) await deleteCampaign(item.run_id)
    else await deleteExperimentRun(item.run_id)
    ElMessage.success(isCampaign ? 'Campaign deleted' : 'Run deleted')
    if (selectedId.value === item.run_id) selectedId.value = ''
    await refreshAll()
  } catch (exc: any) {
    ElMessage.error(exc?.response?.data?.detail || exc?.message || 'Could not delete this entry')
  } finally {
    deletingId.value = ''
  }
}

function startPolling() {
  stopPolling()
  void refreshAll()
  poll = setInterval(() => { if (!reading) void refreshAll() }, 5000)
}
function stopPolling() {
  if (poll) clearInterval(poll)
  poll = null
}

watch(() => props.modelValue, open => {
  if (open && props.focusRunId) selectedId.value = props.focusRunId
  if (open) startPolling()
  else {
    stopPolling()
    selectedId.value = ''
  }
}, { immediate: true })

onUnmounted(stopPolling)
</script>

<style scoped>
.timeline-card { background: var(--el-fill-color-blank); }
:global(.runs-drawer .el-drawer__body) { padding: 0; }
.runs-shell { display: flex; flex-direction: column; height: 100%; background: var(--el-bg-color); }
.runs-error { margin: 10px 18px 0; padding: 8px 10px; border-radius: 6px; background: var(--el-color-danger-light-9); color: var(--el-color-danger); font-size: 12px; }
.runs-body { display: flex; min-height: 0; flex: 1; }
.runs-list { box-sizing: border-box; width: clamp(230px, 30%, 280px); flex: none; border-right: 1px solid var(--el-border-color-lighter); overflow-y: auto; padding: 10px; }
.run-entry { position: relative; border: 1px solid transparent; border-radius: 7px; margin-bottom: 2px; }
.run-entry:hover { background: var(--el-fill-color-light); }
.run-entry.active { background: var(--el-color-primary-light-9); border-color: var(--el-color-primary-light-7); }
.run-row { width: 100%; text-align: left; border: 0; background: none; color: inherit; cursor: pointer; display: grid; grid-template-columns: auto minmax(0, 1fr); align-items: center; gap: 3px 7px; padding: 8px 10px; }
.child-entry { margin-left: 14px; border-left: 2px solid var(--el-color-primary-light-8); border-radius: 0 7px 7px 0; }
.run-name { font-size: 12px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.run-meta { grid-column: 2 / -1; display: flex; justify-content: space-between; align-items: baseline; gap: 8px; min-height: 19px; padding-right: 32px; font-size: 11px; color: var(--el-text-color-secondary); }
.run-meta-text { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.run-meta-time { flex: none; white-space: nowrap; font-variant-numeric: tabular-nums; }
.item-row-actions { display: flex; justify-content: flex-end; gap: 1px; position: absolute; right: 5px; bottom: 2px; }
.row-action { display: grid; place-items: center; box-sizing: border-box; width: 24px; height: 24px; border: 0; border-radius: 3px; background: none; padding: 0; color: var(--el-text-color-secondary); cursor: pointer; }
.row-action:enabled:is(:hover, :focus-visible) { background: var(--el-fill-color); color: var(--el-color-danger); }
.row-action:disabled { opacity: .55; cursor: default; }
@media (hover: hover) and (pointer: fine) {
  .run-entry:not(:hover):not(:focus-within) .item-row-actions { opacity: 0; pointer-events: none; }
}
.run-status { font-size: 10px; padding: 2px 6px; border-radius: 999px; background: var(--el-fill-color); color: var(--el-text-color-secondary); width: fit-content; }
.status-running { background: var(--el-color-primary-light-9); color: var(--el-color-primary); }
.status-succeeded { background: var(--el-color-success-light-9); color: var(--el-color-success); }
.status-incomplete { background: var(--el-color-warning-light-9); color: var(--el-color-warning); }
.status-failed, .status-interrupted { background: var(--el-color-danger-light-9); color: var(--el-color-danger); }
.status-cancelled { background: var(--el-fill-color); color: var(--el-text-color-secondary); }
.status-draft { background: var(--el-fill-color); color: var(--el-text-color-secondary); }
.status-awaiting_approval { background: var(--el-color-warning-light-9); color: var(--el-color-warning); }
.status-queued { background: var(--el-color-primary-light-9); color: var(--el-color-primary); }
.status-approved { background: var(--el-color-primary-light-9); color: var(--el-color-primary); }
.status-paused { background: var(--el-color-warning-light-9); color: var(--el-color-warning); }
.status-completed { background: var(--el-color-success-light-9); color: var(--el-color-success); }
.status-stopped { background: var(--el-fill-color); color: var(--el-text-color-secondary); }
.group-entry { margin-top: 6px; }
.list-filter { display: flex; gap: 2px; padding: 2px; margin-bottom: 8px; border-radius: 6px; background: var(--el-fill-color-light); }
.filter-btn { flex: 1; border: 0; border-radius: 4px; padding: 4px 0; background: none; color: var(--el-text-color-secondary); font-size: 11px; cursor: pointer; }
.filter-btn.active { background: var(--el-bg-color); color: var(--el-text-color-primary); box-shadow: 0 0 0 1px var(--el-border-color-lighter); }
.link-btn { border: 0; background: none; padding: 0; color: var(--el-color-primary); font-size: 12px; cursor: pointer; }
.status-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--el-text-color-placeholder); padding: 0; }
.status-dot.status-succeeded, .status-dot.status-completed { background: var(--el-color-success); }
.status-dot.status-running, .status-dot.status-queued, .status-dot.status-approved { background: var(--el-color-primary); }
.status-dot.status-paused, .status-dot.status-awaiting_approval, .status-dot.status-incomplete { background: var(--el-color-warning); }
.status-dot.status-failed, .status-dot.status-interrupted { background: var(--el-color-danger); }
.task-row { padding-top: 8px; padding-bottom: 8px; }
.task-row .run-name { font-weight: 600; }
.runs-detail { flex: 1; min-width: 0; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; padding: 16px 18px 28px; }
.runs-empty { color: var(--el-text-color-secondary); font-size: 12px; padding: 14px 6px; }
.detail-empty { align-self: center; margin: auto; }
.detail-card { border: 1px solid var(--el-border-color-lighter); border-radius: 8px; padding: 10px 12px; }
.card-title { font-size: 12px; font-weight: 600; margin-bottom: 7px; }
@media (max-width: 720px) {
  .runs-body { flex-direction: column; }
  .runs-list { width: auto; max-height: 34vh; border-right: 0; border-bottom: 1px solid var(--el-border-color-lighter); }
}
</style>
