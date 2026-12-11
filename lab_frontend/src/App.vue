<template>
  <el-container class="lab-container">

      <SidebarPanel
        :is-collapse="isCollapse"
        :theme-icon-name="themeIconName"
        v-model:active-tab="activeTab"
        :power-form="powerForm"
        :channels-state="channelsState"
        :power-devices="powerDevices"
        :actual-hardware="actualHardware"
        :laser-form="laserForm"
        :jasper-status="jasperStatus"
        :is-power-loading="isPowerLoading"
        :is-laser-loading="isLaserLoading"
        :is-jasper-shutter-loading="isJasperShutterLoading"
        :is-jasper-power-loading="isJasperPowerLoading"
        :plan-list="planList"
        v-model:current-plan-id="currentPlanId"
        :is-plan-running="isPlanRunning"
        v-model:selected-camera="selectedCamera"
        :camera-configs="cameraConfigs"
        :run-stream="runStream"
        :vlm-model-list="vlmModelList"
        :selected-vlm-model="selectedVlmModel" :vlm-switching="vlmSwitching"
        :email-recipients="emailRecipients"
        v-model:selected-email-recipients="selectedEmailRecipients"
        @toggle-collapse="isCollapse = !isCollapse"
        @theme-command="handleThemeCommand"
        @power-switch="handlePowerSwitch"
        @power-device-change="handlePowerDeviceSwitch"
        @open-dc-devices="showDevices = true"
        @laser-switch="handleLaserSwitch"
        @jasper-shutter="handleJasperShutter"
        @jasper-power="handleJasperPower"
        @switch-plan="switchPlan"
        @plan-command="handlePlanCommand"
        @create-plan="createPlan"
        @camera-change="handleCameraChange"
        @open-cam-settings="showCamSettings = true"
        @toggle-single-stream="toggleSingleStream"
        @vlm-model-change="handleVlmModelChange"
        @open-vlm-settings="openVlmProviderSettings"
        @email-recipient-change="handleEmailRecipientChange"
        @open-email-settings="openEmailSettings"
      />

    <el-main class="lab-main">
      <el-row :gutter="20" style="height: 100%;">

        <el-col :span="16" class="main-column" style="height: 100%; display: flex; flex-direction: column;">

          <VideoMatrixPanel
            :active-display-cells="activeDisplayCells"
            :readings="liveReadings"
            :run-stream="runStream"
            :stream-nonce="streamNonce"
            :cam-rotation="camRotation"
            :current-grid-class="currentGridClass"
            :is-video-collapsed="isVideoCollapsed"
            @capture="captureVideoFrame"
            @rotate="rotateCam"
            @toggle-collapse="isVideoCollapsed = !isVideoCollapsed"
          />

          <ExperimentToolbar
            :chart-config="chartConfig"
            v-model:selected-columns="selectedColumns"
            v-model:view-mode="viewMode"
            :is-recording="experimentActive"
            :pending="experimentCommandPending"
            :run-label="toolbarRunLabel"
            v-model:heat-min="heatMin"
            v-model:heat-sec="heatSec"
            v-model:cool-min="coolMin"
            v-model:cool-sec="coolSec"
            v-model:sample-sec="sampleSec"
            :start-mode="manualStartMode"
            @columns-change="handleColumnsChange"
            @export-command="handleExportCommand"
            @start-experiment="submitExperimentCommand('start')"
            @stop-experiment="submitExperimentCommand('stop')"
            @timing-change="saveExperimentDefaults"
            @start-mode-change="handleStartModeChange"
          />

          <BatchMonitor :pinned-run-id="pinnedRunId" @latest="sharedExperiment = $event" v-slot="{ showHistory }">
            <ChartPanel v-show="showHistory"
              ref="chartPanelRef"
              :experiment-runs="experimentRuns"
              :chart-config="chartConfig"
              :selected-columns="selectedColumns"
              :view-mode="viewMode"
              v-model:active-table-tab="activeTableTab"
              :format-batch-config="formatBatchConfig"
              @download-batch="handleDownloadBatch"
              @delete-batch="handleDeleteBatch"
            />
          </BatchMonitor>
        </el-col>

          <ChatPanel
            ref="chatPanelRef"
            :chat-history="chatHistory" :global-run-id="activeRunId" :pinned-run-id="pinnedRunId"
            :model-list="modelList"
            :pi-version="piVersion"
            @open-model-settings="openModelSettings"
            v-model:selected-model="selectedModel"
            :approval-mode="approvalMode"
            @update:approval-mode="handleApprovalModeChange"
            v-model:user-input="userInput"
            :is-llm-loading="isLlmLoading"
            :pending-images="pendingImages"
            :pending-text-files="pendingTextFiles"
            :ui-request="uiRequest"
            :ui-response-pending="uiResponsePending"
            :ui-response-error="uiResponseError"
            :compacting="compacting"
            :context-usage="contextUsage"
            @scroll-state="chatNearBottom = $event"
            :render-formatted-content="renderFormattedContent"
            :format-file-name="formatFileName"
            @send="sendChatMessage"
            @abort="abortAgent"
            @respond-ui="respondToUi"
            @copy="copyMessage"
            @compact="handleCompact"
            @retry="retryLastTurn"
            @edit-last="editLastTurn"
            @refresh-status="initSystemStatusMessage"
            @files-changed="onFileChange"
            @trigger-file-input="triggerFileInput"
            @remove-image="removeImage"
            @remove-text-file="removeTextFile"
            :current-session-id="agentSessionId" :terminal-view="terminalView" :restoring="restoring"
            @deleted-session="id => { if (id === agentSessionId) startNewChat() }"
            @open-session="selectSession" @clear="startNewChat"
            @open-activity="openActivity"
            @open-devices="showDevices = true"
          >
            <template #experiment-run="{ runId, approvalTarget, recovery }">
              <ExperimentRunPanel
                :key="runId"
                :run-id="runId" :recovery-only="recovery"
                :approval-target="approvalTarget"
                :approval-blocked="!!uiRequest"
                @modify="onRunModify"
              />
            </template>
          </ChatPanel>

        </el-row>
      </el-main>
    </el-container>

    <ActivityPanel v-model="showActivity" :session-id="agentSessionId" :focus-run-id="activityRunId" />
    <DevicesPanel v-model="showDevices" @changed="fetchPowerDevices" />

    <AppDialogs
      v-model:show-model-settings="showModelSettings"
      v-model:show-vlm-provider-settings="showVlmProviderSettings"
      v-model:show-email-settings="showEmailSettings"
      v-model:show-cam-settings="showCamSettings"
      v-model:show-chart-config-dialog="showChartConfigDialog"
      :providers="providers"
      :vlm-providers="vlmProviders"
      :vlm-saving="vlmSaving"
      @add-vlm-provider="vlmProviders.push(newChatProvider())"
      @remove-vlm-provider="vlmProviders.splice($event, 1)"
      :email-recipients="emailRecipients"
      :email-settings="emailSettings"
      :camera-configs="cameraConfigs"
      :chart-config="chartConfig"
      @save-providers="saveProviders"
      @add-provider="addProvider"
      @remove-provider="removeProvider"
      @save-email-recipients="saveEmailRecipients"
      @test-email-settings="testEmailConfiguration"
      @add-email-recipient="addEmailRecipient"
      @remove-email-recipient="removeEmailRecipient"
      @save-chart-config="saveChartConfig"
      @save-cam-settings="saveCamSettings"
      @save-vlm-provider="saveVlmProviderSettings"
    />

</template>

<script setup lang="ts">
import type { Row } from './types/ui'
import { configuredCameras } from './composables/cameraList'

import { ref, onMounted, watch, nextTick, onUnmounted, computed } from 'vue'
import { ElMessage } from 'element-plus'
import AppDialogs from './components/AppDialogs.vue'
import ActivityPanel from './components/ActivityPanel.vue'
import DevicesPanel from './components/DevicesPanel.vue'
import ChatPanel from './components/ChatPanel.vue'
import ExperimentRunPanel from './components/ExperimentRunPanel.vue'
import { deviceLabel } from './utils/startModes'
import { newChatProvider } from './utils/chatProviders'
import VideoMatrixPanel from './components/VideoMatrixPanel.vue'
import ExperimentToolbar from './components/ExperimentToolbar.vue'
import BatchMonitor from './components/BatchMonitor.vue'
import ChartPanel from './components/ChartPanel.vue'
import SidebarPanel from './components/SidebarPanel.vue'
import * as backendApi from './api/backend'
import { AGENT_URL } from './api/endpoints'
import { useHardwareState } from './composables/useHardwareState'
import { useAgentBridge } from './composables/useAgentBridge'
import { useCharting } from './composables/useCharting'
import { useChatStream } from './composables/useChatStream'
import { usePlanState } from './composables/usePlanState'
import { useExperimentTimers } from './composables/useExperimentTimers'
import { useModelSettings } from './composables/useModelSettings'
import { useEmailSettings } from './composables/useEmailSettings'
import { useExperimentData } from './composables/useExperimentData'
import { useCameras } from './composables/useCameras'
import { useExperimentCommands } from './composables/useExperimentCommands'
import { useDeviceControls } from './composables/useDeviceControls'
import { useChatAttachments } from './composables/useChatAttachments'
import { useMessageRendering } from './composables/useMessageRendering'

const sharedExperiment = ref<Row | null>(null)
const pinnedRunId = ref(new URLSearchParams(window.location.search).get('experiment_run') || '')
const activeRunId = computed(() => ['awaiting_approval', 'queued', 'running'].includes(sharedExperiment.value?.status)
  ? sharedExperiment.value?.run_id : '')
const batchRunning = computed(() => ['queued', 'running'].includes(sharedExperiment.value?.status))

const { isRecording, isTempControlRunning, runStream, runningPlanId, liveTemperatures, refreshLiveTemperatures, heatMin, heatSec, coolMin, coolSec, startMode, manualStartMode, runningMode, runner, runningChannel, powerForm, actualHardware, laserForm, jasperStatus, channelsState, powerDevices, mp711057State, fetchPowerDevices, setPowerDevice, syncPowerState, syncLaserState, applyJasperStatus, fetchVideoStatus, readTempControlStatus, fetchExperimentStatus } = useHardwareState()
const experimentActive = computed(() => isRecording.value || isTempControlRunning.value || batchRunning.value)
const toolbarRunLabel = computed(() => {
  if (isTempControlRunning.value) return 'Agent · DC'
  if (batchRunning.value) return sharedExperiment.value?.plan?.device_id ? 'Agent · DC' : 'Agent'
  if (runner.value === 'agent-loop') return 'Agent · Loop'
  const devices = deviceLabel(runningMode.value)
  if (runner.value === 'vlm-monitor' || runner.value === 'agent-classic') return devices ? `Agent · ${devices}` : 'Agent'
  return devices || 'Monitoring'
})

const { initSSEBridge, closeSSEBridge } = useAgentBridge()

const { chartBodyRef, renderAllCharts, scheduleChartResize, disposeAllCharts, scrollToLatestChart, handleSaveImage, setupChartResize, teardownChartResize } = useCharting()

const { userInput, isLlmLoading, chatHistory, agentSessionId, terminalView, restoring, approvalMode, setApprovalMode, newChat, openChat, pendingImages, pendingTextFiles, uiRequest, uiResponsePending, uiResponseError, sendChatMessage, abortAgent, respondToUi, setChatContext, compacting, contextUsage, compactSession, retryLastTurn, editLastTurn, refreshChatSession, startTurnWatch, stopTurnWatch } = useChatStream()

const { planList, currentPlanId, setPlanContext, fetchPlans, switchPlan, createPlan, renamePlan, deletePlan } = usePlanState()

const { timers, setTimer, setTimeoutTimer, clearTimer, clearAllTimers } = useExperimentTimers()

const uiVersion = ref(typeof __APP_VERSION__ !== 'undefined' ? __APP_VERSION__ : '1.0.0')
const piVersion = ref('')

const isCollapse = ref(false)
const themeMode = ref('auto')

const themeIconName = computed(() => {
  if (themeMode.value === 'light') return 'SunOne'
  if (themeMode.value === 'dark') return 'Moon'
  return 'Contrast'
})

const handleThemeCommand = (cmd: string) => {
  themeMode.value = cmd
}

const {
  addProvider, fetchModels, fetchProviders, fetchVlmSettings, handleApprovalModeChange,
  handleCompact, handleVlmModelChange, modelList, openModelSettings, openVlmProviderSettings,
  providers, removeProvider, saveProviders, saveVlmProviderSettings, selectedModel,
  selectedVlmModel, showModelSettings, showVlmProviderSettings, vlmModelList, vlmProviders,
  vlmSaving, vlmSwitching
} = useModelSettings({
  compactSession, piVersion, setApprovalMode
})
const showActivity = ref(false)
// Chat ↔ Activity: a chat link opens Activity on its run; Activity opens
// the conversation that ran something.
const activityRunId = ref('')
function openActivity(runId: string) {
  activityRunId.value = typeof runId === 'string' ? runId : ''
  showActivity.value = true
}
const showDevices = ref(false)

const {
  addEmailRecipient, emailRecipients, emailSettings, fetchEmailRecipients,
  handleEmailRecipientChange, openEmailSettings, removeEmailRecipient, saveEmailRecipients,
  selectedEmailRecipients, showEmailSettings, testEmailConfiguration
} = useEmailSettings()
const {
  activeTableTab, chartConfig, chartContext, experimentRuns, fetchExperimentChartData,
  formatBatchConfig, handleColumnsChange, handleDeleteBatch, handleDownloadBatch,
  handleExportCommand, handlePlanCommand, isPlanRunning, loadExperimentDefaults, processRunsData,
  sampleSec, saveChartConfig, saveExperimentDefaults, selectedColumns, showChartConfigDialog,
  startRunTimer, stopRunTimer
} = useExperimentData({
  batchRunning, clearTimer, coolMin, coolSec, currentPlanId, deletePlan, experimentActive,
  handleSaveImage, heatMin, heatSec, isRecording, isTempControlRunning, manualStartMode, planList,
  renamePlan, renderAllCharts, runningPlanId, scrollToLatestChart, setTimer, startMode
})
const {
  activeDisplayCells, camRotation, cameraConfigs, captureVideoFrame, currentGridClass,
  fetchCamRotations, fetchCameraSettings, handleCameraChange, isVideoCollapsed, liveReadings,
  rotateCam, saveCamSettings, selectedCamera, showCamSettings, streamNonce, toggleSingleStream
} = useCameras({
  fetchVideoStatus, liveTemperatures, runStream
})
const activeTab = ref('power')

const viewMode = ref('chart')

const chatPanelRef = ref<any>(null)
const chartPanelRef = ref<any>(null)
const chatScroll = computed(() => chatPanelRef.value?.chatScroll ?? null)

const AGENT_API_URL = `${AGENT_URL}/api/agent/chat`
const chatNearBottom = ref(true)

const chatInputRef = computed(() => chatPanelRef.value?.chatInputRef ?? null)
const fileInputRef = computed(() => chatPanelRef.value?.fileInputRef ?? null)

const initSystemStatusMessage = async () => {
  let power = 'unknown', laser = 'unknown', jasper = 'unknown'
  let cameraIds = null, cameraMode = 'online'
  try {
    const p = await backendApi.getPowerStatus('CH1')
    power = p.data?.is_connected ? 'connected' : 'disconnected'
  } catch (e: any) {}
  try {
    const l = await backendApi.getLaserStatus()
    laser = l.data?.is_connected ? 'connected' : 'disconnected'
  } catch (e: any) {}
  try {
    const j = await backendApi.getJasperStatus()
    const jd = j.data || {}
    jasper = jd.has_errors || String(jd.state).toUpperCase() === 'FAULT' ? 'fault'
      : jd.connected ? 'connected' : 'disconnected'
  } catch (e: any) {}
  try {
    let showStreams = await readTempControlStatus()
    if (!showStreams) {
      try {
        const { data } = await backendApi.probeVideo()
        if (data?.connected) cameraIds = Object.keys(data.connected).filter(id => data.connected[id])
      } catch (err: any) {
        if (err.response?.status !== 409) throw err
        showStreams = true
      }
    }
    if (showStreams) {
      cameraMode = 'streaming'
      if (await fetchVideoStatus()) cameraIds = Object.keys(runStream).filter(id => runStream[id])
    }
  } catch (e: any) {}

  if (jasper === 'fault' || jasper === 'connected') laser = jasper
  else if (laser === 'disconnected' && jasper === 'unknown') laser = 'unknown'
  const cameraTotal = configuredCameras.value.length
  const cameras = cameraIds === null ? 'unknown' : `${cameraIds.length}/${cameraTotal} ${cameraMode}`
  Object.assign(chatHistory.value[0], {
    hardwareStatus: { power, laser, cameraIds, cameraMode, cameraTotal },
    content: `Lab OS Ready\nDC ${power}\nLaser ${laser}\nCameras ${cameras}` +
      (cameraIds?.length ? ` (${cameraIds.join(', ')})` : ''),
  })
}


const applyTheme = (isDark: boolean) => {
  const htmlEl = document.documentElement
  if (isDark) {
    htmlEl.classList.add('dark')
    htmlEl.classList.remove('light')
  } else {
    htmlEl.classList.add('light')
    htmlEl.classList.remove('dark')
  }

  renderAllCharts(chartContext)
}

const checkSystemTheme = () => {
  const isSystemDark = window.matchMedia('(prefers-color-scheme: dark)').matches
  applyTheme(isSystemDark)
}

watch(themeMode, (newMode) => {
  if (newMode === 'auto') {
    checkSystemTheme()
  } else {
    applyTheme(newMode === 'dark')
  }
}, { immediate: true })

window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => {
  if (themeMode.value === 'auto') {
    checkSystemTheme()
  }
})

watch(viewMode, async (newMode) => {
  if (newMode === 'chart') {
    await nextTick()
    scheduleChartResize()
  }
})

onMounted(() => {
  initSSEBridge({

    chatHistory,
    isVideoCollapsed,
    activeTab,
    selectedCamera,
    currentPlanId,
    sampleSec,
    timers,

    powerForm,
    mp711057State,
    laserForm,
    runStream,
    syncPowerState,
    fetchPowerDevices,
    setPowerDevice,
    markExpectedPowerOff,
    syncLaserState,
    fetchVideoStatus,
    readTempControlStatus,
    fetchExperimentStatus,
    pinExperimentRun: (runId) => {
      pinnedRunId.value = String(runId)
    },
    sendAgentPrompt,
    refreshChatSession,

    startRunTimer,
    stopRunTimer,
    fetchExperimentChartData,
    switchPlan,
    fetchPlans,
    scrollToBottom
  })

  setChatContext({
    scrollToBottom,
    selectedModel,
    currentPlanId,
    planList,
    chatInputRef,
    AGENT_API_URL
  })
  startTurnWatch()

  setPlanContext({
    selectedColumns,
    chartConfig,
    experimentRuns,
    activeTableTab,
    loadExperimentDefaults,
    processRunsData,
    disposeAllCharts,
    renderAllCharts,
    chartContext
  })
})

onUnmounted(() => {
  stopTurnWatch()
  closeSSEBridge()
})

const {
  experimentCommandPending, handleStartModeChange, manual, stopExperiment, submitExperimentCommand
} = useExperimentCommands({
  activeTab, batchRunning, channelsState, chartConfig, clearTimer, coolMin, coolSec, currentPlanId,
  experimentActive, experimentRuns,
  fetchExperimentChartData: (...args: Parameters<typeof fetchExperimentChartData>) => fetchExperimentChartData(...args), heatMin, heatSec,
  isRecording, isTempControlRunning, jasperStatus, laserForm, loadExperimentDefaults,
  manualStartMode, markExpectedPowerOff: (...args: Parameters<typeof markExpectedPowerOff>) => markExpectedPowerOff(...args), powerDevices,
  powerForm, readTempControlStatus, runner, runningChannel, runningMode, runningPlanId, sampleSec,
  saveExperimentDefaults, selectedCamera, selectedVlmModel, setTimeoutTimer, setTimer,
  sharedExperiment, startRunTimer, stopRunTimer
})
const {
  handleJasperPower, handleJasperShutter, handleLaserSwitch, handlePowerDeviceSwitch,
  handlePowerSwitch, isJasperPowerLoading, isJasperShutterLoading, isLaserLoading, isPowerLoading,
  markExpectedPowerOff
} = useDeviceControls({
  actualHardware, applyJasperStatus, channelsState, clearAllTimers, fetchPowerDevices, isRecording,
  isTempControlRunning, jasperStatus, laserForm, manual, mp711057State, powerDevices, powerForm,
  refreshLiveTemperatures, setPowerDevice, setTimer, startMode, stopExperiment, syncPowerState
})

const {
  copyMessage, formatFileName, onFileChange, removeImage, removeTextFile, scrollToBottom,
  triggerFileInput
} = useChatAttachments({
  chatNearBottom, chatScroll, fileInputRef, pendingImages, pendingTextFiles
})

function onRunModify(payload: Row) {
  const prompt = `The user wants to MODIFY the pending experiment ${payload.runId}: "${payload.changes}". ` +
    'Do not start it; propose the revised parameters and ask for approval again.'
  void sendAgentPrompt(prompt).then((sent) => {
    if (!sent && !userInput.value.trim()) userInput.value = prompt
  })
}

async function sendAgentPrompt(prompt: string) {
  if (isLlmLoading.value || restoring.value || terminalView.value) return false
  if (userInput.value.trim()) return false
  userInput.value = prompt
  await nextTick()
  await sendChatMessage()
  return true
}

function clearRunLink() {
  if (!pinnedRunId.value) return
  const url = new URL(window.location.href)
  url.searchParams.delete('experiment_run')
  window.history.replaceState(window.history.state, '', url)
  pinnedRunId.value = ''
}
function startNewChat() {
  clearRunLink()
  newChat()
}
async function selectSession(id: string) {
  try { await openChat(id); clearRunLink() }
  catch { ElMessage.error('Could not open the conversation') }
}
let terminalFollow: ReturnType<typeof setInterval> | undefined

const { renderFormattedContent } = useMessageRendering()
// Startup: restore the session and camera selections, load data, start polling.

onMounted(async () => {
  // Bind useCharting's chartBodyRef to the ECharts container now living inside ChartPanel (exposed via
  // defineExpose). The child mounts before this hook, so the element is available here — and doing it
  // before the async data loads below keeps the auto-scroll-to-latest-chart working on initial load.
  chartBodyRef.value = chartPanelRef.value?.chartBodyRef ?? null

  const savedSession = localStorage.getItem('lab-os.pi.session')
  if (savedSession) {
    try { await openChat(savedSession) }
    catch (error: any) {
      if (error.response?.status === 404 && agentSessionId.value === savedSession) newChat()
      else if (error.response?.status !== 404) ElMessage.warning('Conversation history could not be loaded')
    }
  }
  terminalFollow = setInterval(() => {
    if (terminalView.value) openChat(agentSessionId.value, true).catch(() => {})
  }, 2000)
  // Restore the user's remembered camera selections
  try {
    const savedCams = localStorage.getItem('lab_os_selected_cameras')
    if (savedCams) {
      const parsed = JSON.parse(savedCams)
      if (Array.isArray(parsed) && parsed.length) selectedCamera.value = parsed
    }
  } catch (e: any) {}

  if (typeof fetchProviders === 'function') await fetchProviders()
  if (typeof fetchModels === 'function') await fetchModels()
  if (typeof fetchVlmSettings === 'function') await fetchVlmSettings()
  if (typeof fetchCamRotations === 'function') await fetchCamRotations()
  if (typeof fetchCameraSettings === 'function') await fetchCameraSettings()
  if (typeof fetchEmailRecipients === 'function') await fetchEmailRecipients()
  if (typeof initSystemStatusMessage === 'function') initSystemStatusMessage()
  if (typeof fetchPlans === 'function') await fetchPlans()
  if (typeof fetchExperimentChartData === 'function') await fetchExperimentChartData(true)
  setupChartResize()
})

onUnmounted(() => {
  clearInterval(terminalFollow)
  teardownChartResize()
})
</script>

<style scoped>

.badge-group {
  display: flex;
  align-items: center;
  gap: 6px;
}

.custom-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 18px;
  padding: 0 6px;
  font-size: 11px;
  font-weight: 700;
  line-height: 1;
  border-radius: 4px;
  user-select: none;
}

.badge-gray {
  background-color: #6a737d !important;
  color: #ffffff !important;
}

.badge-green {
  background-color: #8cb339 !important;
  color: #ffffff !important;
}

.lab-container {
  height: calc(100vh - 16px);
  transition: background-color 0.2s, color 0.2s;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Ubuntu, monospace, sans-serif;
}

.content-container {
  height: calc(100vh - 60px);
  overflow: hidden;
}

.w-full { width: 100%; }
.mt-2 { margin-top: 8px; }
.mb-2 { margin-bottom: 8px; }

.lab-main {
  padding: 10px;
  height: 100%;
  box-sizing: border-box;
  overflow: hidden;
  background-color: #f5f5f5;
}

.main-column {
  display: flex;
  flex-direction: column;
  height: 100%;
}

.lab-main :deep(.window-title) {
  display: flex;
  align-items: center;
  flex: none;
  box-sizing: border-box;
  height: 31px;
  padding: 6px 12px 2px;
  margin: 0 0 6px;
  font-size: 14px;
  font-weight: 500;
  line-height: 1.2;
  letter-spacing: 0.5px;
}

.equal-width-group {
  display: grid !important;
  margin: 0 !important;
}

.model-radio-group.equal-width-group {
  grid-template-columns: repeat(2, 1fr);
}

.equal-width-group :deep(.el-radio-button),
.equal-width-group :deep(.el-checkbox-button) {
  display: flex !important;
  margin: 0 !important;
}

.equal-width-group :deep(.el-radio-button__inner),
.equal-width-group :deep(.el-checkbox-button__inner) {
  width: 100%;
  padding-left: 0;
  padding-right: 0;
  text-align: center;
  border-radius: 0;
}

.equal-width-group :deep(.el-radio-button:first-child .el-radio-button__inner),
.equal-width-group :deep(.el-checkbox-button:first-child .el-checkbox-button__inner) {
  border-top-left-radius: 4px;
  border-bottom-left-radius: 4px;
  border-left: 1px solid var(--el-border-color);
}

.equal-width-group :deep(.el-radio-button:last-child .el-radio-button__inner),
.equal-width-group :deep(.el-checkbox-button:last-child .el-checkbox-button__inner) {
  border-top-right-radius: 4px;
  border-bottom-right-radius: 4px;
}

html.light .lab-container { background-color: #fafafa; color: #1c1c1c; }
html.light .lab-header { background-color: #ffffff; border-bottom: 1px solid #e4e7ed; }
html.light .header-title { color: #1c1c1c !important; }

html.dark .lab-container { background-color: #121212; color: #dcdcdc; }
html.dark .lab-header { background-color: #181818; border-bottom: 1px solid #282828; }
html.dark .header-title { color: #ffffff !important; }
html.dark .lab-main { background-color: #0d0d0d; }

</style>
