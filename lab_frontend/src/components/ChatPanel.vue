<template>
  <el-col :span="8" class="main-column" style="height: 100%;">
    <div ref="chatWindow" class="chat-window">
      <div class="window-title">
        <div class="chat-identity">
          <button type="button" class="hardware-refresh" title="Refresh hardware status"
            aria-label="Refresh hardware status" @click="$emit('refresh-status')">
            <svg aria-hidden="true" width="16" height="16" viewBox="165 165 470 470">
              <path fill="#F09082" d="M165.29 165.29H517.36V400H400V282.65H165.29Z"/>
              <path fill="#4D9ABF" d="M165.29 282.65H282.65V400H400V517.36H282.65V634.72H165.29Z"/>
              <path fill="#F1BE58" d="M517.36 400H634.72V634.72H517.36Z"/>
            </svg>
          </button>
          <div class="agent-title">
            Lab Agent
            <small v-if="piVersion" :title="`Pi Coding Agent v${piVersion}`">
              {{ piVersion }}
            </small>
          </div>
        </div>
        <el-dropdown
          class="chat-model-dropdown"
          trigger="click"
          placement="bottom-end"
          :append-to="chatWindow || undefined"
          popper-class="chat-model-menu-popper"
          :popper-options="modelMenuPosition"
          @command="onModelCommand"
        >
          <span
            class="chat-model-trigger"
            :title="selectedModel?.name || 'Agent model'"
          >
            <span class="chat-model-name">{{ selectedModel?.name || 'Agent model' }}</span>
            <LabIcon name="Down" :size="12" />
          </span>
          <template #dropdown>
            <el-dropdown-menu class="model-menu">
              <el-dropdown-item v-for="m in modelList" :key="m.key" :command="m"
                :disabled="isLlmLoading || restoring || terminalView">
                <span class="model-option" :title="[m.name, modelSources.get(m.key)].filter(Boolean).join(' · ')">
                  <span class="model-option-label">{{ m.name }} <small v-if="modelSources.has(m.key)" class="model-source">{{ modelSources.get(m.key) }}</small></span>
                  <el-icon v-if="m.key === selectedModel?.key" class="model-check"><Check /></el-icon>
                </span>
              </el-dropdown-item>
              <el-dropdown-item command="model-settings" divided>
                <span class="model-settings-option">
                  <span class="model-add-plus" aria-hidden="true">＋</span>
                  <span>Add Provider…</span>
                </span>
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>

      <div class="chat-messages" ref="chatScroll" @scroll="onChatScroll">
        <div
          v-for="msg in displayRows"
          :key="(currentSessionId || '') + ':' + msg.first + ':' + msg.role + ':' + (msg.modelLabel || '')"
          :class="['chat-row', msg.role === 'user' ? 'row-user' : msg.role === 'event' ? 'row-event' : 'row-ai']"
        >
          <div v-if="msg.role === 'event'" class="event-marker" role="note" :title="msg.kind === 'model' ? undefined : msg.content">
            <span>{{ msg.kind === 'model' ? msg.content : 'Automatic follow-up' }}</span>
          </div>
          <div v-else class="content" :class="{ 'hardware-summary': msg.role === 'hardware' }">

            <details v-if="msg.thinking || msg.isThinking" class="thinking-block">
              <summary :class="{ 'is-thinking': msg.isThinking }"><span v-if="msg.isThinking" class="pi-thinking-spinner" aria-hidden="true"></span>Thinking</summary>
              <pre class="thinking-text">{{ msg.thinking }}</pre>
            </details>

            <template v-if="msg.role === 'hardware'">
              <strong>{{ msg.hardwareStatus ? 'Lab OS Ready' : 'Detecting hardware…' }}</strong>
              <div v-if="msg.hardwareStatus" class="hardware-states">
                <span class="device-state" :data-state="msg.hardwareStatus.power">DC {{ msg.hardwareStatus.power }}</span>
                <span class="device-state" :data-state="msg.hardwareStatus.laser">Laser {{ msg.hardwareStatus.laser }}</span>
                <details v-if="msg.hardwareStatus.cameraIds?.length" class="camera-disclosure">
                  <summary class="device-state" data-state="connected">Cameras {{ msg.hardwareStatus.cameraIds.length }}/{{ msg.hardwareStatus.cameraTotal ?? 6 }} {{ msg.hardwareStatus.cameraMode }}</summary>
                  <span>{{ msg.hardwareStatus.cameraIds.join(', ') }}</span>
                </details>
                <span v-else class="device-state">Cameras {{ msg.hardwareStatus.cameraIds ? `0/${msg.hardwareStatus.cameraTotal ?? 6} ` + msg.hardwareStatus.cameraMode : 'unknown' }}</span>
              </div>
              <div v-if="msg.hardwareError" class="hardware-error">{{ msg.hardwareError }}</div>
            </template>
            <template v-else-if="msg.role === 'ai'">
              <template v-for="(block, index) in msg.blocks" :key="index + '-' + block.kind">
                <div v-if="block.kind === 'text'" class="text-body markdown-body" v-html="renderFormattedContent(block.text, true)"></div>
                <ChatToolGroup v-else-if="block.kind === 'tools'" :tools="block.tools" @open-run="runId => emit('open-activity', runId)" />
                <slot v-else-if="block.kind === 'run'" name="experiment-run" :run-id="block.id" :approval-target="approvalTarget" />
                <div v-else-if="block.kind === 'images'" class="msg-images">
                  <img v-for="(image, i) in block.images" :key="i" :src="image.dataUrl" :alt="'Attachment ' + (Number(i) + 1)" loading="lazy">
                </div>
              </template>
            </template>
            <div v-else class="text-body markdown-body" v-html="renderFormattedContent(msg.content, false)"></div>

            <div v-if="msg.images?.length" class="msg-images">
              <template v-for="(image, imageIndex) in msg.images" :key="imageIndex">
                <img v-if="image.dataUrl" :src="image.dataUrl"
                  :alt="`Attachment ${Number(imageIndex) + 1}`" loading="lazy">
                <span v-else class="image-loading">Loading image…</span>
              </template>
            </div>

            <span
              v-if="isLlmLoading && !uiRequest && msg.last === chatHistory.length - 1 && msg.role === 'ai'"
              class="typing-cursor"
            >▋</span>

            <div v-if="msg.content || msg.images?.length" class="msg-actions">
              <button v-if="msg.content" class="msg-copy-btn" title="Copy" @click="$emit('copy', msg)">
                <el-icon><CopyDocument /></el-icon>
              </button>
              <button v-if="msg.last === lastUserIndex && !isLlmLoading && !restoring && !terminalView"
                class="msg-copy-btn" title="Edit this message"
                @click="$emit('edit-last')">
                <el-icon><EditPen /></el-icon>
              </button>
              <button v-if="msg.last === lastAiIndex && msg.content && !isLlmLoading && !restoring && !terminalView"
                class="msg-copy-btn" title="Retry this answer"
                @click="$emit('retry')">
                <el-icon><RefreshRight /></el-icon>
              </button>
            </div>
          </div>
        </div>
        <slot v-if="recoveryId && !hasAttachedExperiment" name="experiment-run" :run-id="recoveryId" :recovery="!pinnedRunId" :approval-target="approvalTarget" />
      </div>

      <div ref="approvalTarget" class="chat-prompts">
        <ChatPrompt
          v-if="uiRequest"
          :key="uiRequest.id"
          :title="(uiRequest.method === 'select' ? uiTitleParts.header : uiRequest.title) || 'Please choose'"
        >
          <template v-if="uiRequest.method === 'select'">
            <div v-if="uiTitleParts.body" class="ui-request-message">{{ uiTitleParts.body }}</div>
            <el-radio-group v-model="uiSelectValue" :disabled="uiResponsePending" class="ui-radio-group" :aria-label="uiTitleParts.header || 'Options'">
              <el-radio v-for="opt in uiRequest.options" :key="opt" :value="opt">
                <span>{{ opt }}</span>
                <span v-if="optionDescriptions.get(opt)" class="ui-option-description">{{ optionDescriptions.get(opt) }}</span>
              </el-radio>
            </el-radio-group>
            <el-input
              v-if="otherSelected"
              v-model="uiInputValue"
              class="ui-other-answer"
              :aria-label="uiRequest.other_label"
              :placeholder="uiRequest.other_placeholder || 'Type your answer'"
              :disabled="uiResponsePending"
              :maxlength="1000"
              size="small"
              @keyup.enter.stop="submitUi"
            />
          </template>

          <div v-else-if="uiRequest.method === 'confirm'" class="ui-request-message">{{ uiRequest.message }}</div>

          <el-input
            v-else-if="uiRequest.method === 'input'"
            v-model="uiInputValue"
            :placeholder="uiRequest.placeholder"
            :disabled="uiResponsePending"
            size="small"
            @keyup.enter.stop="submitUi"
          />

          <p v-if="uiResponseError" role="alert" class="ui-request-error">{{ uiResponseError }}</p>
          <template #actions>
            <el-button size="small" :disabled="uiResponsePending" @click="cancelUi">Cancel</el-button>
            <el-button size="small" type="primary" :loading="uiResponsePending" :disabled="!canSubmitUi" @click="submitUi">{{ uiSubmitLabel }}</el-button>
          </template>
        </ChatPrompt>
      </div>

      <div ref="composerRef" class="chat-input-area">
        <div class="chat-input-row">
          <input ref="fileInputRef" type="file" multiple class="hidden-file-input" @change="(e) => $emit('files-changed', e)" />
          <el-input
            ref="chatInputRef"
            class="chat-textarea" aria-label="Message Lab Agent"
            type="textarea"
            resize="none"
            :autosize="{ minRows: 1, maxRows: 6 }"
            :model-value="userInput"
            @update:model-value="(v: any) => $emit('update:userInput', v)"
            :disabled="terminalView || restoring" :placeholder="terminalView ? 'Following terminal session' : 'Message Lab Agent…'"
            @keydown="onComposerKeydown"
          />
        </div>

        <div class="chat-attachments" v-if="pendingImages.length || pendingTextFiles.length">
          <div v-for="(f, idx) in pendingTextFiles" :key="'t' + idx" class="attach-chip">
            <span class="attach-chip-name">{{ formatFileName(f.name) }}</span>
            <button type="button" class="chip-x" :aria-label="'Remove ' + f.name" @click="$emit('remove-text-file', idx)"><ChatActionIcon name="Close" :size="12" aria-hidden="true" /></button>
          </div>
          <div v-for="(img, idx) in pendingImages" :key="'i' + idx" class="attach-chip">
            <span class="attach-chip-name">{{ img.name ? formatFileName(img.name) : 'Image ' + (idx + 1) }}</span>
            <button type="button" class="chip-x" :aria-label="'Remove ' + (img.name || 'image')" @click="$emit('remove-image', idx)"><ChatActionIcon name="Close" :size="12" aria-hidden="true" /></button>
          </div>
        </div>

        <div class="chat-controls">
          <el-tooltip content="Attach files" placement="top" :show-after="300">
            <button type="button" class="toolbar-btn icon-only" :disabled="terminalView || restoring"
              aria-label="Attach files" @click="$emit('trigger-file-input')">
              <ChatActionIcon name="Paperclip" aria-hidden="true" />
            </button>
          </el-tooltip>
          <button type="button" class="toolbar-btn new-chat" aria-label="New chat" title="New chat"
            @click="$emit('clear')" :disabled="isLlmLoading || restoring">
            <ChatActionIcon name="EditPen" aria-hidden="true" /><span class="new-chat-label">New chat</span>
          </button>
          <ChatHistoryMenu ref="historyMenu" :hide-trigger="narrowComposer" :current-id="currentSessionId"
            :chat-busy="isLlmLoading || restoring"
            @open="id => $emit('open-session', id)" @deleted="id => $emit('deleted-session', id)" />
          <AgentInbox :current-session-id="currentSessionId" />
          <el-dropdown trigger="click" placement="top-start" @command="onMoreCommand">
            <button ref="moreTrigger" type="button" class="toolbar-btn icon-only" aria-label="More actions" title="More actions">
              <ChatActionIcon name="MoreFilled" aria-hidden="true" />
            </button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item v-if="narrowComposer" command="history"><ChatActionIcon name="Clock" :gap="8" aria-hidden="true" />History</el-dropdown-item>
                <el-dropdown-item command="activity"><ChatActionIcon name="Document" :gap="8" aria-hidden="true" />Activity</el-dropdown-item>
                <el-dropdown-item command="devices"><ChatActionIcon name="Cpu" :gap="8" aria-hidden="true" />Devices</el-dropdown-item>
                <el-dropdown-item v-if="contextUsage?.percent != null || compacting" command="compact" divided
                  :disabled="isLlmLoading || restoring || terminalView || compacting" :title="contextTitle">
                  <ChatActionIcon name="Compact" :gap="8" aria-hidden="true" />
                  <span class="compact-caption">
                    <span>{{ compacting ? 'Compacting…' : 'Compact' }}</span>
                    <small v-if="contextUsage?.percent != null" class="compact-usage">{{ Math.round(contextUsage.percent) }}%</small>
                  </span>
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
          <div class="composer-actions">
            <el-dropdown
              class="chat-approval-dropdown"
              popper-class="approval-mode-popper"
              placement="top-end"
              :popper-options="{ modifiers: [{ name: 'flip', options: { fallbackPlacements: ['bottom-end'] } }] }"
              trigger="click"
              :disabled="isLlmLoading || restoring || terminalView"
              @command="(mode: string) => $emit('update:approval-mode', mode)"
            >
              <button type="button" class="chat-approval-trigger" :title="selectedApproval.description" :disabled="isLlmLoading || restoring || terminalView">
                <ChatActionIcon :name="selectedApproval.icon" aria-hidden="true" />
                {{ selectedApproval.label }}
                <ChatActionIcon name="ArrowDown" :size="10" aria-hidden="true" />
              </button>
              <template #dropdown>
                <el-dropdown-menu :style="approvalMenuStyle">
                  <el-dropdown-item v-for="option in approvalOptions" :key="option.value" :command="option.value"
                    role="menuitemradio" :aria-checked="option.value === selectedApproval.value">
                    <span class="approval-option">
                      <ChatActionIcon :name="option.icon" class="mode-icon" :class="{ selected: option.value === selectedApproval.value }" aria-hidden="true" />
                      <span>{{ option.label }}</span>
                      <small>{{ option.description }}</small>
                      <ChatActionIcon v-if="option.value === selectedApproval.value" name="Check" :size="14" class="model-check" aria-hidden="true" />
                    </span>
                  </el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
            <el-button v-if="!isLlmLoading" class="send-btn" :disabled="!canSend" @click="$emit('send')" aria-label="Send message" title="Send message">
              <ChatActionIcon name="Promotion" aria-hidden="true" />
            </el-button>
            <el-tooltip v-else content="Stop" placement="top" :show-after="300">
              <el-button class="send-btn stop-btn" @click="$emit('abort')" aria-label="Stop">
                <span class="stop-symbol" aria-hidden="true"></span>
              </el-button>
            </el-tooltip>
          </div>
        </div>
      </div>

    </div>
  </el-col>
</template>

<script setup lang="ts">
import type { PropType } from 'vue'
import type { Row, Callback } from '../types/ui'
import { ref, watch, computed, onMounted, onBeforeUnmount } from 'vue'
import { chatRows } from '../utils/chatRows'
import ChatToolGroup from './ChatToolGroup.vue'
import ChatPrompt from './ChatPrompt.vue'
import ChatHistoryMenu from './ChatHistoryMenu.vue'
import AgentInbox from './AgentInbox.vue'
import LabIcon from './LabIcon.vue'
import ChatActionIcon from './ChatActionIcon.vue'
import { CopyDocument, EditPen, Check, RefreshRight } from '@element-plus/icons-vue'

const props = defineProps({
  currentSessionId: String,
  terminalView: Boolean,
  restoring: Boolean,
  globalRunId: String,
  pinnedRunId: String,
  chatHistory: { type: Array as PropType<Row[]>, required: true },
  modelList: { type: Array as PropType<Row[]>, default: () => [] },
  piVersion: { type: String, default: '' },
  selectedModel: { type: Object as PropType<Row | null>, default: null },
  approvalMode: { type: String, default: 'ask' },
  userInput: { type: String, default: '' },
  isLlmLoading: { type: Boolean, required: true },
  pendingImages: { type: Array as PropType<Row[]>, required: true },
  pendingTextFiles: { type: Array as PropType<Row[]>, required: true },
  uiRequest: { type: Object as PropType<Row | null>, default: null },
  uiResponsePending: { type: Boolean, default: false },
  uiResponseError: { type: String, default: '' },
  compacting: { type: Boolean, default: false },
  contextUsage: { type: Object as PropType<Row | null>, default: null },
  renderFormattedContent: { type: Function as PropType<Callback>, required: true },
  formatFileName: { type: Function as PropType<Callback>, required: true }
})

const emit = defineEmits([
  'deleted-session', 'open-session',
  'send',
  'abort',
  'copy',
  'compact',
  'retry',
  'edit-last',
  'refresh-status',
  'files-changed',
  'trigger-file-input',
  'remove-image',
  'remove-text-file',
  'clear',
  'respond-ui',
  'update:userInput',
  'update:selectedModel',
  'update:approval-mode',
  'scroll-state',
  'open-model-settings',
  'open-activity',
  'open-devices',
])

// The label replies carry (useChatSend: modelId, else name), so a pending switch compares like for like.
const displayRows = computed(() =>
  chatRows(props.chatHistory, props.selectedModel?.modelId || props.selectedModel?.name || ''))
const chatScroll = ref<HTMLElement | null>(null)
const modelSources = computed(() => {
  const sources = new Map()
  for (const model of props.modelList) {
    const others = props.modelList.filter(m => m.key !== model.key && m.name === model.name)
    if (!others.length) continue
    const sameLabel = others.some(m => m.providerName === model.providerName)
    sources.set(model.key, sameLabel ? model.key : model.providerName || model.provider)
  }
  return sources
})
const NEAR_BOTTOM_PX = 80
function onChatScroll() {
  const el = chatScroll.value
  if (!el) return
  const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight <= NEAR_BOTTOM_PX
  emit('scroll-state', nearBottom)
}

const approvalOptions = [
  { value: 'ask', label: 'Ask', icon: 'Palm', description: 'Ask before acting' },
  { value: 'auto', label: 'Auto', icon: 'Bolt', description: 'Approve automatically' },
]
const selectedApproval = computed(() =>
  approvalOptions.find(option => option.value === props.approvalMode) || approvalOptions[0])
const approvalTarget = ref<HTMLElement | null>(null)
const chatInputRef = ref<any>(null)
const fileInputRef = ref<HTMLInputElement | null>(null)
const lastUserIndex = computed(() => {
  for (let index = props.chatHistory.length - 1; index >= 0; index -= 1) {
    if (props.chatHistory[index].role === 'user') return index
  }
  return -1
})
const lastAiIndex = computed(() => {
  for (let index = props.chatHistory.length - 1; index >= 0; index -= 1) {
    if (props.chatHistory[index].role === 'ai') return index
  }
  return -1
})
const contextTitle = computed(() => {
  const usage = props.contextUsage
  if (!usage) return 'Context usage'
  const tokens = usage.tokens == null ? '?' : Math.round(usage.tokens).toLocaleString()
  const window = usage.contextWindow ? Math.round(usage.contextWindow).toLocaleString() : '?'
  return `Context used: ${Math.round(usage.percent)}% (${tokens} / ${window} tokens)`
})
const composerRef = ref<HTMLElement | null>(null)
const historyMenu = ref<any>(null)
const moreTrigger = ref<HTMLElement | null>(null)
const composerWidth = ref<number | null>(null)
const chatWindow = ref<HTMLElement | null>(null)
const modelMenuPosition = computed(() => ({
  modifiers: [
    { name: 'flip', options: { fallbackPlacements: ['top-end'] } },
    { name: 'preventOverflow', options: { boundary: chatWindow.value, padding: 8, tether: false } },
  ],
}))
const narrowComposer = computed(() => composerWidth.value != null && composerWidth.value < 315)
// The menu ends at the mode trigger. Reserve space for Send and the panel inset.
const approvalMenuStyle = computed(() => composerWidth.value != null && composerWidth.value > 48
  ? { maxWidth: `${composerWidth.value - 48}px` } : undefined)
let composerObserver: ResizeObserver | undefined
onMounted(() => {
  if (typeof ResizeObserver === 'undefined') return
  composerObserver = new ResizeObserver(([entry]) => { composerWidth.value = entry.contentRect.width })
  if (composerRef.value) composerObserver.observe(composerRef.value)
})
onBeforeUnmount(() => composerObserver?.disconnect())

function onMoreCommand(command: string) {
  if (command === 'history') historyMenu.value?.toggle(moreTrigger.value)
  else if (command === 'compact') emit('compact')
  else if (command === 'activity') emit('open-activity')
  else if (command === 'devices') emit('open-devices')
}
function onModelCommand(command: string) {
  if (command === 'model-settings') emit('open-model-settings')
  else emit('update:selectedModel', command)
}

const canSend = computed(() => !props.terminalView && !props.restoring &&
  Boolean(props.userInput.trim() || props.pendingImages.length || props.pendingTextFiles.length))
function onComposerKeydown(event: KeyboardEvent) {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  if (canSend.value) emit('send')
}
defineExpose({ chatScroll, chatInputRef, fileInputRef })

const uiSelectValue = ref('')
const uiInputValue = ref('')
const recoveryId = computed(() => props.pinnedRunId || props.globalRunId)
const hasAttachedExperiment = computed(() => props.chatHistory.some(message => message.experimentRunId === recoveryId.value))
const optionDescriptions = computed(() => new Map(
  (props.uiRequest?.question_options || []).map((option: Row) => [option.label, option.description])
))
const otherSelected = computed(() => !!props.uiRequest?.other_label && uiSelectValue.value === props.uiRequest.other_label)
const uiSubmitLabel = computed(() => props.uiRequest?.submit_label || (props.uiRequest?.method === 'input' ? 'Submit' : 'Confirm'))
const canSubmitUi = computed(() => {
  if (props.uiResponsePending || !props.uiRequest) return false
  if (props.uiRequest.method !== 'select') return true
  return otherSelected.value ? !!uiInputValue.value.trim() : !!uiSelectValue.value
})

// Pi can send the full plan in a selector title. Use its first line as the dialog heading.
const uiTitleParts = computed(() => {
  const title = String(props.uiRequest?.title || '')
  const idx = title.indexOf('\n')
  if (idx < 0) return { header: title, body: '' }
  return { header: title.slice(0, idx).trim(), body: title.slice(idx + 1).trim() }
})

watch(() => props.uiRequest, (req) => {
  uiSelectValue.value = req?.method === 'select' && !req.question_options ? req.options?.[0] || '' : ''
  uiInputValue.value = ''
}, { immediate: true })

const submitUi = () => {
  if (!canSubmitUi.value) return
  if (props.uiRequest?.method === 'confirm') {
    emit('respond-ui', { confirmed: true })
  } else if (props.uiRequest?.method === 'input') {
    emit('respond-ui', { value: uiInputValue.value })
  } else if (otherSelected.value) {
    emit('respond-ui', { other_value: uiInputValue.value.trim() })
  } else if (props.uiRequest?.method === 'select') {
    emit('respond-ui', { value: uiSelectValue.value })
  }
}

const cancelUi = () => emit('respond-ui', { cancelled: true })
</script>

<style scoped>

.chat-identity, .agent-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
}
.agent-title {
  align-items: flex-start;
  gap: 4px;
}
.agent-title small {
  transform: translateY(-1px);
  font-size: 11px;
  line-height: 1;
  font-weight: 400;
  letter-spacing: normal;
  color: var(--el-text-color-secondary);
}
.hardware-refresh {
  display: inline-grid;
  place-items: center;
  width: 26px;
  height: 22px;
  padding: 0;
  border: 0;
  border-radius: 4px;
  background: transparent;
  cursor: pointer;
}
.hardware-refresh:hover, .hardware-refresh:focus-visible {
  background: var(--el-fill-color-light);
}

.chat-model-dropdown {
  margin-left: auto;
  flex-shrink: 1;
  min-width: 0;
}

.chat-model-trigger {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  height: 22px;
  max-width: min(240px, 100%);
  min-width: 0;
  box-sizing: border-box;
  padding: 0 8px;
  border-radius: 4px;
  color: #909399;
  font-size: 12px;
  cursor: pointer;
  transition: background-color 0.15s, color 0.15s;
}

.chat-model-trigger:hover {
  background-color: var(--el-fill-color-light);
  color: var(--el-text-color-primary);
}

.chat-model-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-approval-dropdown {
  flex: none;
}
:global(.approval-mode-popper .el-dropdown-menu) {
  --el-dropdown-menuItem-hover-fill: var(--el-fill-color-light);
  --el-dropdown-menuItem-hover-color: var(--el-text-color-primary);
  width: 252px;
  box-sizing: border-box;
  max-width: calc(100vw - 24px);
  overflow-x: hidden;
}
:global(.approval-mode-popper .el-dropdown-menu__item) {
  white-space: normal;
  line-height: 1.35;
  padding: 7px 12px;
}
.approval-option {
  display: grid;
  grid-template-columns: 16px 4ch minmax(0, 1fr) 14px;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-width: 0;
  box-sizing: border-box;
}
.mode-icon { color: var(--el-text-color-secondary); }
.mode-icon.selected { color: var(--el-color-primary); }
.approval-option small {
  display: block;
  max-width: none;
  color: var(--el-text-color-secondary);
  font-size: 11px;
  line-height: 1.35;
}
.compact-caption { display: flex; flex: 1; align-items: baseline; gap: 12px; }
.compact-usage { margin-left: auto; color: var(--el-text-color-secondary); }

:global(.chat-model-menu-popper) {
  box-sizing: border-box;
  width: max-content;
  max-width: min(100cqw, calc(100vw - 16px));
}
.model-option {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 14px;
  align-items: center;
  gap: 10px;
  min-width: 0;
  width: 100%;
}
.model-option-label { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }

.model-check {
  color: var(--el-color-primary);
}
.model-settings-option {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  color: var(--el-color-primary);
}
.model-add-plus { font-size: 14px; line-height: 1; }
.model-source {
  color: var(--el-text-color-secondary);
  margin-left: 6px;
}

.window-title {
  gap: 6px;
}

.chat-window {
  container-type: inline-size;
  height: 100%;

  margin-left: -10px;
  display: flex;
  flex-direction: column;
  box-sizing: border-box;

  padding: 5px 10px 10px 10px;
  background-color: #ffffff;
  border-left: 1px solid #e8e8e8;
}

.chat-messages {
  flex: 1;
  overflow-y: auto;
  margin-bottom: 12px;
  padding-right: 6px;
  /* Streaming re-renders the last message's HTML on every delta. Browser
     scroll anchoring then re-picks an anchor inside the replaced subtree and
     yanks the view (most visibly while zooming or scrolling mid-stream).
     Position is owned by the sticky auto-scroll logic instead. */
  overflow-anchor: none;
}

.chat-row {
  margin-bottom: 22px;
  display: flex;
  flex-direction: column;
}

:deep(.tool-dot-blink) {
  animation: tool-dot-blink 0.8s ease-in-out infinite;
}
@keyframes tool-dot-blink {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.15; }
}

.chat-row .content {
  font-size: 13px;
  font-weight: 400;
  word-break: break-word;
  line-height: 1.5;
  position: relative;
}

:deep(.md-table) {
  border-collapse: collapse;
  margin: 6px 0;
  font-size: 12px;
}
:deep(.md-table th),
:deep(.md-table td) {
  border: 1px solid #d0d0d0;
  padding: 4px 8px;
  text-align: left;
}
:deep(.md-code) {
  margin: 6px 0;
  padding: 8px 10px;
  overflow-x: auto;
  border-radius: 5px;
  background: rgba(127, 127, 127, 0.12);
  font-size: 11.5px;
  line-height: 1.5;
  white-space: pre-wrap;
}
:deep(.md-code code) { background: none; padding: 0; }
:deep(.markdown-body code),
:deep(.text-body code) {
  padding: 1px 4px;
  border-radius: 3px;
  background: rgba(127, 127, 127, 0.14);
  font-size: 0.95em;
}
:deep(.md-list) { margin: 4px 0; padding-left: 20px; }
:deep(.md-list li) { margin: 1px 0; }
:deep(.md-heading) { margin: 10px 0 2px; font-weight: 600; line-height: 1.35; }
:deep(.md-h1) { font-size: 16px; }
:deep(.md-h2) { font-size: 15px; }
:deep(.md-h3) { font-size: 14px; }
:deep(.md-h4), :deep(.md-h5), :deep(.md-h6) { font-size: 13px; }
.markdown-body :deep(> *) { margin-block: 0; }
.markdown-body :deep(> * + *) { margin-block-start: 8px; }
:deep(.text-body a) { color: var(--el-color-primary); text-decoration: underline; }

.row-user { align-items: flex-end; }
.row-user .content {
  max-width: 88%;
  padding: 10px 14px;
  border-radius: 8px 8px 2px 8px;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.05);
  background-color: #6b7280;
  color: #ffffff;
}

.row-ai { align-items: flex-start; }
/* Markers between replies: an automatic follow-up the platform triggered
   (its reason is the tooltip) and a change of model. One short label between
   two wavy lines, so neither reads as part of the answer above. */
.row-event { margin-bottom: 12px; }
.event-marker {
  display: flex; align-items: center; gap: 10px;
  font-size: 11px; color: var(--el-text-color-secondary);
}
.event-marker > span { white-space: nowrap; }
.event-marker::before, .event-marker::after {
  content: ""; flex: 1; min-width: 24px; height: 6px;
  background-color: var(--el-border-color-darker);
  -webkit-mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='6'%3E%3Cpath d='M0 3 Q3 0 6 3 T12 3' fill='none' stroke='black' stroke-width='1.2'/%3E%3C/svg%3E") repeat-x left center;
  mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='6'%3E%3Cpath d='M0 3 Q3 0 6 3 T12 3' fill='none' stroke='black' stroke-width='1.2'/%3E%3C/svg%3E") repeat-x left center;
}
.row-ai .content:has(.tool-group) { align-self: stretch; min-width: 0; }
.row-ai .content {
  max-width: 100%;
  color: var(--el-text-color-primary);
}

.row-ai .hardware-summary {
  padding: 6px 0;
}
.hardware-summary strong { font-size: 12px; font-weight: 600; }
.hardware-error {
  margin-top: 4px;
  font-size: 11px;
  color: var(--el-color-danger);
}
.hardware-states {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 3px 12px;
  margin-top: 3px;
  font-size: 12px;
  color: var(--el-text-color-regular);
}
.device-state { display: inline-flex; align-items: center; gap: 5px; }
.device-state::before {
  content: '';
  width: 6px;
  height: 6px;
  flex: none;
  border-radius: 50%;
  background: var(--el-text-color-placeholder);
}
.device-state[data-state="connected"]::before { background: var(--el-color-success); }
.device-state[data-state="fault"]::before { background: var(--el-color-danger); }
.camera-disclosure summary { cursor: pointer; text-decoration: underline dotted; text-underline-offset: 3px; }
.camera-disclosure summary::-webkit-details-marker { display: none; }
.camera-disclosure > span { display: block; padding-inline-start: 11px; color: var(--el-text-color-secondary); }

.typing-cursor {
  display: inline-block;
  margin-left: 4px;
  font-size: 13px;
  color: #2563eb;
  animation: blink 0.8s infinite;
}

@keyframes blink { 0%, 100% { opacity: 1; } 50% { opacity: 0; } }

.chat-input-area {
  position: relative;
  container-type: inline-size;
  flex: none;
  min-width: 0;
  padding: 8px;
  background: var(--el-fill-color-blank);
  border: 1px solid var(--el-border-color);
  border-radius: 12px;
}
.chat-input-area:focus-within { border-color: var(--el-color-primary); }
.chat-attachments { display: flex; flex-wrap: wrap; gap: 4px; padding: 2px 4px 6px; }
.chat-controls, .composer-actions { display: flex; align-items: center; gap: 3px; }
.chat-controls { margin-top: 4px; }
.composer-actions { margin-left: auto; }
.attach-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  font-weight: 500;
  color: #409EFF;
  background: var(--el-fill-color-light, #f4f4f5);
  border: 1px solid var(--el-border-color-light, #e4e7ed);
  border-radius: 10px;
  padding: 2px 8px;
  max-width: 100px;
  height: 22px;
  box-sizing: border-box;
}
.attach-chip-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.chip-x { display: inline-flex; border: 0; padding: 2px; background: transparent; cursor: pointer; color: inherit; }
.chip-x:hover { color: var(--el-color-danger); }
.chat-textarea :deep(.el-textarea__inner) {
  padding: 4px 5px 7px;
  line-height: 1.5;
  background: transparent;
  box-shadow: none;
  resize: none;
}
.hidden-file-input { display: none; }

.msg-images {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
}
.msg-images img {
  max-width: 180px;
  max-height: 130px;
  border-radius: 6px;
  object-fit: cover;
  border: 1px solid rgba(127, 127, 127, 0.3);
}
.image-loading {
  font-size: 11px;
  color: #909399;
  padding: 4px 0;
}

.chat-prompts { flex: none; }
.chat-prompts:not(:empty) { margin-bottom: 10px; }
.ui-radio-group {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  width: 100%;
}
.ui-radio-group :deep(.el-radio) {
  margin-right: 0;
  height: auto;
  white-space: normal;
}
.ui-option-description {
  display: block;
  margin-top: 3px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
  line-height: 1.4;
}
.ui-request-error {
  margin: 8px 0 0;
  color: var(--el-color-danger);
}
.ui-request-message {
  overflow-wrap: anywhere;
  white-space: pre-wrap;
  line-height: 1.55;
}
.ui-request-message + .ui-radio-group,
.ui-other-answer { margin-top: 8px; }

.chat-controls :deep(.toolbar-btn), .chat-approval-trigger {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  height: 28px;
  padding: 0 6px;
  font: inherit;
  font-size: 12px;
  white-space: nowrap;
  color: var(--el-text-color-regular);
  background: transparent;
  border: 0;
  border-radius: 6px;
  cursor: pointer;
}
.chat-controls :deep(.toolbar-btn:hover:not(:disabled)), .chat-approval-trigger:hover {
  color: var(--el-text-color-primary);
  background: var(--el-fill-color-light);
}
.chat-controls :deep(button:focus-visible) { outline: 2px solid var(--el-color-primary); outline-offset: 1px; }
.chat-controls :deep(button:disabled) { opacity: .5; cursor: not-allowed; }
.chat-controls .icon-only { width: 28px; }
@container (max-width: 365px) {
  .new-chat-label { display: none; }
  .new-chat { width: 28px; }
}
.send-btn {
  width: 30px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 8px;
  background: var(--el-color-primary);
  color: white;
}
.send-btn:hover:not(:disabled) { background: var(--el-color-primary-dark-2); color: white; }
.stop-symbol { width: 10px; height: 10px; border-radius: 2px; background: currentColor; }
.send-btn:disabled { background: var(--el-fill-color); color: var(--el-text-color-secondary); }
.msg-actions {
  position: absolute;
  bottom: -18px;
  display: flex;
  gap: 2px;
  z-index: 2;
  opacity: 0;
  transition: opacity 0.15s;
}
.row-user .msg-actions { left: 0; }
.row-ai .msg-actions { right: 0; }
.msg-copy-btn {
  border: none;
  background: rgba(0, 0, 0, 0.06);
  color: #909399;
  font-size: 11px;
  width: 16px;
  height: 16px;
  border-radius: 3px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}


.thinking-block {
  margin-bottom: 8px;
  font-size: 12px;
  color: #6b7280;
}
.thinking-block summary {
  cursor: pointer;
  user-select: none;
  color: #909399;
  font-size: 11px;
}
.thinking-block summary.is-thinking { list-style: none; }
.thinking-block summary.is-thinking::-webkit-details-marker { display: none; }
.pi-thinking-spinner {
  display: inline-block;
  width: 1em;
  height: 1em;
  margin-right: 0.2em;
  vertical-align: -0.1em;
  overflow: hidden;
  color: var(--el-color-primary);
  font-family: 'Segoe UI Symbol', monospace;
}
/* Pi TUI Loader's ten Braille frames, one frame every 80 ms. */
.pi-thinking-spinner::before {
  display: block;
  content: '⠋\a⠙\a⠹\a⠸\a⠼\a⠴\a⠦\a⠧\a⠇\a⠏';
  white-space: pre;
  line-height: 1em;
  animation: pi-thinking-frames 800ms steps(10, end) infinite;
}
@keyframes pi-thinking-frames {
  to { transform: translateY(-10em); }
}
@media (prefers-reduced-motion: reduce) {
  .pi-thinking-spinner::before { animation: none; }
}
.thinking-text {
  margin: 6px 0 0 0;
  padding: 8px 10px;
  background: rgba(0, 0, 0, 0.04);
  border-left: 2px solid #d0d0d0;
  border-radius: 4px;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 240px;
  overflow-y: auto;
  font-family: inherit;
  font-size: 12px;
  line-height: 1.5;
}
html.dark .thinking-text {
  background: rgba(255, 255, 255, 0.05);
  border-left-color: #3a3a3a;
}
.chat-row:hover .msg-actions { opacity: 1; }
.msg-copy-btn:hover { color: #409EFF; background: rgba(0, 0, 0, 0.12); }


:deep(.chat-rendered-img) {
  max-width: 100%;
  border-radius: 6px;
  cursor: pointer;
}

.chat-messages::-webkit-scrollbar {
  width: 5px;
  height: 5px;
  background: transparent;
}
.chat-messages::-webkit-scrollbar-thumb {
  background: rgba(0, 0, 0, 0.08);
  border-radius: 10px;
  transition: background 0.3s ease;
}
.chat-messages:hover::-webkit-scrollbar-thumb {
  background: rgba(0, 0, 0, 0.2);
}

html.light .chat-window { background: #ffffff; border: 1px solid #e4e7ed; border-radius: 2px; }
html.light .window-title { color: #3d4a5c; border-bottom: 1px solid #f0f0f0; }
html.light .row-user .content { background-color: #6b7280; color: #ffffff; }

html.light .chat-messages::-webkit-scrollbar-thumb {
  background: rgba(0, 0, 0, 0.15);
}
html.light .chat-messages:hover::-webkit-scrollbar-thumb,
html.light .chat-messages::-webkit-scrollbar-thumb:hover {
  background: rgba(0, 0, 0, 0.3);
}

html.dark .chat-window { background: #161616; border: 1px solid #282828; border-radius: 2px; }
html.dark .window-title { color: #e5e7eb; border-bottom: 1px solid #222222; }
html.dark .row-user .content { background-color: #6b7280; color: #ffffff; }

html.dark .chat-messages::-webkit-scrollbar-thumb {
  background: rgba(255, 255, 255, 0.12);
}
html.dark .chat-messages:hover::-webkit-scrollbar-thumb,
html.dark .chat-messages::-webkit-scrollbar-thumb:hover {
  background: rgba(255, 255, 255, 0.3);
}
</style>
