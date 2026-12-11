<template>
  <div v-click-outside="close">
    <button v-show="!hideTrigger" ref="trigger" type="button" class="toolbar-btn" :aria-expanded="visible"
      :aria-controls="visible ? listId : undefined" @click="toggle()">
      <ChatActionIcon name="Clock" aria-hidden="true" /> History
    </button>
    <section v-if="visible" :id="listId" class="history-menu" aria-label="Conversation history"
      :style="{ maxHeight: availableHeight + 'px' }">
      <p v-if="error" role="alert">{{ error }}</p>
      <el-input v-model="query" class="history-search" size="small" clearable
        placeholder="Search conversations" aria-label="Search conversations" />
      <p v-if="loading" role="status">Loading conversations…</p>
      <p v-else-if="!filteredItems.length && !error">
        {{ items.length ? 'No matching conversations' : 'No saved conversations' }}
      </p>
      <ul v-if="filteredItems.length && !loading" aria-label="Saved conversations">
        <li v-for="item in filteredItems" :key="item.id" :class="{ current: item.id === currentId }">
          <div v-if="renamingId === item.id" class="rename-row">
            <el-input v-model="renameValue" size="small" maxlength="80"
              placeholder="Conversation name" aria-label="Conversation name"
              @keyup.enter="saveRename(item)" @keyup.esc="cancelRename" />
            <button class="row-action" :disabled="renaming" @click="saveRename(item)">Save</button>
            <button class="row-action" :disabled="renaming" @click="cancelRename">Cancel</button>
          </div>
          <template v-else>
            <button type="button" class="conversation" :title="item.title" :aria-current="item.id === currentId || undefined"
              :disabled="chatBusy || !!deleting || confirmId === item.id" @click="openItem(item.id)">
              <span class="title">{{ item.title }}</span>
              <span class="meta">
                <ChatActionIcon v-if="item.id === currentId" name="Check" :size="14" aria-label="Current conversation" />
                <time :datetime="item.modified">{{ formatLocalTime(item.modified) }}</time>
                <span v-if="item.source === 'terminal'">Terminal</span>
                <span v-else-if="item.busy || (item.id === currentId && chatBusy)">Busy</span>
              </span>
            </button>
            <button v-if="!item.busy && !(item.id === currentId && chatBusy) && confirmId !== item.id"
              class="row-action download" :aria-label="'Download conversation and run data: ' + item.title"
              title="Download conversation + sample data" :disabled="!!deleting || !!downloading"
              @click="download(item.id)">
              <ChatActionIcon name="Download" aria-hidden="true" />
            </button>
            <template v-if="item.source === 'web' && !item.busy && !(item.id === currentId && chatBusy)">
              <button v-if="confirmId !== item.id" class="row-action rename"
                :aria-label="'Rename conversation: ' + item.title" title="Rename conversation"
                :disabled="!!deleting" @click="startRename(item)">
                <ChatActionIcon name="EditPen" aria-hidden="true" />
              </button>
              <template v-if="confirmId === item.id">
                <button class="row-action" :disabled="!!deleting" @click="confirmId = ''">Cancel</button>
                <button class="row-action danger" :disabled="!!deleting" @click="remove(item.id)">Delete</button>
              </template>
              <button v-else class="row-action trash" :aria-label="'Delete conversation: ' + item.title"
                title="Delete conversation" :disabled="!!deleting" @click="confirmId = item.id">
                <ChatActionIcon name="Delete" aria-hidden="true" />
              </button>
            </template>
          </template>
        </li>
      </ul>
      <button v-if="hasMore && !loading" type="button" class="load-more"
        :disabled="loadingMore" @click="loadMore">
        {{ loadingMore ? 'Loading…' : 'Load more' }}
      </button>
    </section>
  </div>
</template>

<script setup lang="ts">
import type { Row } from '../types/ui'
import { computed, nextTick, onBeforeUnmount, ref, useId } from 'vue'
import { ClickOutside as vClickOutside } from 'element-plus'
import { formatLocalTime } from '../utils/time'
import ChatActionIcon from './ChatActionIcon.vue'
import {
  listChatSessions, deleteChatSession, exportChatSession, renameChatSession,
} from '../api/agent'

defineProps({ currentId: String, chatBusy: Boolean, hideTrigger: Boolean })
defineExpose({ toggle })
const emit = defineEmits(['open', 'deleted'])
const listId = useId()
const trigger = ref<HTMLElement | null>(null)
const visible = ref(false)
const items = ref<Row[]>([])
const loading = ref(false)
const loadingMore = ref(false)
const hasMore = ref(false)
const PAGE_SIZE = 50
const deleting = ref('')
const downloading = ref('')
const confirmId = ref('')
const error = ref('')
const availableHeight = ref(320)
const query = ref('')
const renamingId = ref('')
const renameValue = ref('')
const renaming = ref(false)
const filteredItems = computed(() => {
  const needle = query.value.trim().toLowerCase()
  if (!needle) return items.value
  return items.value.filter(item => String(item.title || item.id).toLowerCase().includes(needle))
})
let request = 0
let observer: ResizeObserver | MutationObserver | undefined
let returnFocus: HTMLElement | null | undefined

function measure() {
  const toolbar = trigger.value?.closest('.chat-input-area')
  const panel = trigger.value?.closest('.chat-window')
  if (toolbar && panel) {
    availableHeight.value = Math.max(0, Math.min(320, toolbar.getBoundingClientRect().top - Math.max(0, panel.getBoundingClientRect().top) - 12))
  }
}
function close() {
  visible.value = false
  confirmId.value = ''
  cancelRename()
  request++
  observer?.disconnect()
  document.removeEventListener('keydown', onKey)
}
function startRename(item: Row) {
  confirmId.value = ''
  renamingId.value = item.id
  renameValue.value = item.title || ''
  error.value = ''
}
function cancelRename() {
  renamingId.value = ''
  renameValue.value = ''
  renaming.value = false
}
async function saveRename(item: Row) {
  const name = renameValue.value.trim()
  if (!name) {
    error.value = 'Conversation name cannot be empty.'
    return
  }
  renaming.value = true
  error.value = ''
  try {
    await renameChatSession(item.id, name)
    item.title = name
    cancelRename()
  } catch (e: any) {
    error.value = e.response?.data?.error || 'Could not rename the conversation.'
  } finally {
    renaming.value = false
  }
}
function onKey(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    close()
    returnFocus?.focus({ preventScroll: true })
  }
}
function openItem(id: string) {
  close()
  emit('open', id)
}
async function load({ append = false } = {}) {
  const ticket = ++request
  if (append) loadingMore.value = true
  else loading.value = true
  try {
    const offset = append ? items.value.length : 0
    const { data } = await listChatSessions(PAGE_SIZE, offset)
    if (ticket !== request) return
    if (append) items.value = items.value.concat(data)
    else items.value = data
    hasMore.value = data.length === PAGE_SIZE
  } catch {
    if (ticket === request) error.value = 'Could not load conversation history.'
  } finally {
    if (ticket === request) {
      loading.value = false
      loadingMore.value = false
    }
  }
}

function loadMore() {
  if (loading.value || loadingMore.value || !hasMore.value) return
  load({ append: true })
}
function toggle(opener = trigger.value) {
  if (visible.value) return close()
  returnFocus = opener
  visible.value = true
  items.value = []
  error.value = ''
  measure()
  if (typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver(measure)
    for (const selector of ['.chat-window', '.chat-input-area']) {
      const element = trigger.value?.closest(selector)
      if (element) observer.observe(element)
    }
  }
  document.addEventListener('keydown', onKey)
  load()
}
async function download(id: string) {
  if (downloading.value || deleting.value) return
  downloading.value = id
  error.value = ''
  try {
    const { data } = await exportChatSession(id)
    const url = URL.createObjectURL(data)
    const link = document.createElement('a')
    link.href = url
    link.download = `lab-agent-${id}.zip`
    document.body.appendChild(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (err: any) {
    error.value = err.response?.data?.error || 'Could not download the conversation.'
  } finally {
    downloading.value = ''
  }
}

async function remove(id: string) {
  if (deleting.value) return
  deleting.value = id
  error.value = ''
  try {
    await deleteChatSession(id)
  } catch (err: any) {
    const alreadyGone = err.response?.status === 404 && err.response.data?.error === 'Session not found'
    if (!alreadyGone) {
      error.value = err.response?.data?.error || 'Could not delete the conversation.'
      confirmId.value = ''
      if (visible.value) await load()
      return
    }
  } finally {
    deleting.value = ''
  }
  confirmId.value = ''
  items.value = items.value.filter(item => item.id !== id)
  emit('deleted', id)
  if (visible.value) {
    await load()
    await nextTick()
    trigger.value?.focus({ preventScroll: true })
  }
}
onBeforeUnmount(close)
</script>

<style scoped>
.history-menu {
  position: absolute;
  inset: auto auto calc(100% + 6px) 0;
  width: min(100%, 400px);
  box-sizing: border-box;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-width: thin;
  z-index: 5;
  padding: 4px;
  color: var(--el-text-color-primary);
  background: var(--el-bg-color-overlay);
  border: 1px solid var(--el-border-color);
  border-radius: 6px;
  box-shadow: var(--el-box-shadow-light);
}
.history-search { width: calc(100% - 16px); margin: 6px 8px; }
.load-more {
  display: block;
  width: calc(100% - 16px);
  margin: 6px 8px;
  padding: 5px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
  background: transparent;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 4px;
  cursor: pointer;
}
.load-more:disabled { cursor: default; opacity: 0.6; }
.rename-row { display: flex; align-items: center; gap: 4px; flex: 1; min-width: 0; padding: 2px 0; }
.rename-row :deep(.el-input) { flex: 1; min-width: 0; }
.history-menu ul { margin: 0; padding: 0; list-style: none; }
.history-menu p { margin: 8px; font-size: 12px; }
.history-menu [role="alert"], .history-menu .danger { color: var(--el-color-danger); }
.history-menu li { display: flex; align-items: center; gap: 4px; padding: 2px 6px; border-radius: 4px; }
.history-menu li:hover, .history-menu li:focus-within { background: var(--el-fill-color-light); }
.history-menu li.current { background: var(--el-color-primary-light-9); }
.history-menu button {
  color: inherit; background: transparent; border: 0; font: inherit; cursor: pointer;
}
.history-menu button:disabled { cursor: default; }
.history-menu .conversation { flex: 1; min-width: 0; padding: 5px 2px; text-align: left; }
.title { display: block; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; font-size: 13px; }
.meta { display: flex; align-items: center; gap: 7px; font-size: 11px; color: var(--el-text-color-secondary); }
.history-menu .row-action { font-size: 12px; padding: 5px; border-radius: 3px; }
.history-menu .row-action:enabled:is(:hover, :focus-visible) { background: var(--el-fill-color); }
.history-menu :is(.download, .rename, .trash) {
  display: grid;
  place-items: center;
  box-sizing: border-box;
  width: 28px;
  height: 28px;
  flex: none;
  color: var(--el-text-color-secondary);
}
.history-menu :is(.download, .rename):enabled:is(:hover, :focus-visible) { color: var(--el-text-color-primary); }
.history-menu .trash:enabled:is(:hover, :focus-visible) { color: var(--el-color-danger); }
</style>
