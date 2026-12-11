import type { Ref } from 'vue'
import { ElMessage } from 'element-plus'
import type { ExperimentSyncContext } from './useHardwareState'
import { BACKEND_URL } from '../api/endpoints'
import { INBOX_CHANGED_EVENT } from '../api/agentEvents'
import { UI_STATE_KEY_NAMES, uiRegistryRoot } from '../api/uiState'

export interface AgentBridgeContext {

  chatHistory: Ref<{ role: string; content: string; modelLabel?: string }[]>
  isVideoCollapsed: Ref<boolean>
  activeTab: Ref<string>
  selectedCamera: Ref<string[]>
  currentPlanId: Ref<string>
  sampleSec: Ref<number>
  timers: ExperimentSyncContext['timers']

  powerForm: any
  laserForm: any
  mp711057State?: any
  runStream: any

  syncPowerState: (channel?: string, voltage?: number | null, current?: number | null) => Promise<void>
  fetchPowerDevices: () => Promise<void>
  setPowerDevice?: (deviceId: string) => Promise<void>
  /** Mark an OFF commanded by the backend so the poll shows no error toast. */
  markExpectedPowerOff?: (channel: string) => void
  syncLaserState: () => Promise<void>
  fetchVideoStatus: () => Promise<unknown>
  readTempControlStatus: () => Promise<boolean>
  fetchExperimentStatus: (ctx: ExperimentSyncContext) => Promise<void>
  /** Focus the experiment-run panel for a batch id (e.g. a CLI-started run). */
  pinExperimentRun?: (runId: string) => void
  /** Wake the current agent session with a run event. */
  sendAgentPrompt?: (prompt: string) => Promise<boolean>
  /** Reload the transcript after a supervisor-handled event turn. */
  refreshChatSession?: () => Promise<void>
  approvalMode?: Ref<string>

  startRunTimer: () => void
  stopRunTimer: () => void
  fetchExperimentChartData: () => Promise<void>
  switchPlan: (planId: string) => Promise<void>
  fetchPlans: () => Promise<void>
  scrollToBottom: () => Promise<void>
}

export function runEventPrompt(payload: any) {
  const runId = String(payload.run_id)
  if (payload.event === 'awaiting_operator') {
    return `[Lab run event] Run ${runId} is awaiting a decision: ${payload.message || 'an anomaly was reported'}. ` +
      `Read it with tool_runs(action="get") and decide: continue with tool_runs(action="continue") on the parent run, or tool_runs(action="stop"). ` +
      `Do not ask the user; use the recorded evidence.`
  }
  if (payload.event === 'campaign_decision') {
    const cid = String(payload.campaign_id || '');
    const name = payload.campaign_name ? ` "${payload.campaign_name}"` : '';
    const progress = payload.run_id
      ? `Run ${payload.run_id} finished with status ${payload.run_status || 'unknown'}. `
      : 'The campaign is waiting for its first candidate. ';
    const remaining = payload.remaining_runs != null
      ? `${payload.remaining_runs} run(s) left in the approved budget. ` : '';
    return `[Lab campaign] ${progress}Campaign ${cid}${name} needs your decision. ${remaining}` +
      `Read the evidence with tool_campaign(action="get", campaign_id="${cid}", include_report=true), then submit the next candidate with tool_campaign(action="submit", campaign_id="${cid}", parameters={...}) or stop it with tool_campaign(action="control", campaign_id="${cid}", control_action="stop"). ` +
      `First verify the campaign's current state with tool_campaign(action="get", campaign_id="${cid}"); if it is no longer waiting, reply with one short line and do nothing. Stay inside the approved manifest budget, constraints and safety limits; do not ask the user unless the evidence falls outside that envelope.`;
  }
  const conclusion = payload.conclusion && typeof payload.conclusion === 'object'
    ? ` Conclusion: ${payload.conclusion.action || 'recorded'}${payload.conclusion.reason ? ' — ' + payload.conclusion.reason : ''}.` : '';
  return `[Lab run event] Run ${runId} finished with status ${payload.status || 'unknown'}: ${payload.reason || 'no reason recorded'}.${conclusion} ` +
    `Read it with tool_runs(action="get") and report the outcome. If it failed, diagnose from the recorded evidence; do not start a new run without user intent.`
}


/** Registry of agent-settable UI variables, keyed by the roots of the defined keys. */
export function buildUiRegistry(ctx: Record<string, any>) {
  const registry: Record<string, any> = {}
  for (const root of new Set(UI_STATE_KEY_NAMES.map(uiRegistryRoot))) {
    if (ctx[root] === undefined) console.warn(`[Dynamic UI Sync] UI key root '${root}' has no target`)
    else registry[root] = ctx[root]
  }
  return registry
}

export function useAgentBridge() {
  let eventSourceInstance: EventSource | null = null

  let uiRegistry: Record<string, any> = {}

  const handleRunEvent = async (ctx: AgentBridgeContext, payload: any) => {
    if (!payload?.run_id && !payload?.campaign_id) return
    if (!payload?.needs_agent) return
    // The Node supervisor owns every event turn: it queues the same-session
    // agent turn for all approval modes, and the open chat attaches to that
    // turn. No "Lab Event" bubbles are written into the conversation.
    if (!payload.supervisor) return
    // A very short turn can finish between active-turn polls; reconcile once
    // afterwards so the reply always lands in the chat.
    setTimeout(() => { void ctx.refreshChatSession?.() }, 2500)
  }

  const syncExperiment = (ctx: AgentBridgeContext) => ctx.fetchExperimentStatus({
    sampleSec: ctx.sampleSec,
    currentPlanId: ctx.currentPlanId,
    startRunTimer: ctx.startRunTimer,
    stopRunTimer: ctx.stopRunTimer,
    fetchExperimentChartData: ctx.fetchExperimentChartData,
    switchPlan: ctx.switchPlan,
    timers: ctx.timers,
  })

  const applyUiState = (ctx: AgentBridgeContext, key: string, value: any) => {
    if (!UI_STATE_KEY_NAMES.includes(key)) {
      console.warn(`[Dynamic UI Sync] ignored undefined UI key '${key}'`)
      return
    }

    if (value === 'true') value = true
    else if (value === 'false') value = false

    if (key === 'currentPlanId') {
      ctx.switchPlan(String(value))
      return
    }
    if (key === 'powerForm.deviceId') {
      if (ctx.setPowerDevice) {
        void ctx.setPowerDevice(String(value)).catch(() => {})
      } else {
        void ctx.fetchPowerDevices().then(() => ctx.syncPowerState())
      }
      return
    }
    if (key.includes('.')) {
      const [objName, prop] = key.split('.')
      const targetObj = uiRegistry[objName]?.value || uiRegistry[objName]
      if (targetObj && prop !== undefined && prop in targetObj) {
        targetObj[prop] = value
        console.log(`[Dynamic UI Sync] ${objName}.${prop} ->`, value)
      }
    } else if (key in uiRegistry) {
      const target = uiRegistry[key]
      if (target && typeof target === 'object' && 'value' in target) {

        if (Array.isArray(target.value) && typeof value === 'string') {
          let s = value.trim()
          if (s.startsWith('[') && s.endsWith(']')) s = s.slice(1, -1)
          value = s.split(',').map(x => x.trim().replace(/^['"]|['"]$/g, '')).filter(Boolean)
        }
        target.value = value
      } else {
        uiRegistry[key] = value
      }
      console.log(`[Dynamic UI Sync] ${key} ->`, value)
    }
  }

  const handleAgentMessage = async (ctx: AgentBridgeContext, event: MessageEvent) => {
    try {
      const { action, payload } = JSON.parse(event.data)

      if (action === 'run_event') {
        await handleRunEvent(ctx, payload)
        return
      }

      // A. Backend/Agent state change -> reconcile by domain from the backend authoritative state
      if (action === 'state_changed' && payload?.domain) {
        switch (payload.domain) {
          case 'power':
            if (payload.expected && payload.is_on === false && payload.channel) {
              // Intentional shutdown by the backend. Keep the switch state as-is
              // so the 1 s poll observes the transition and shows one toast.
              ctx.markExpectedPowerOff?.(String(payload.channel))
              break
            }
            await ctx.fetchPowerDevices()
            await ctx.syncPowerState(payload.channel, payload.voltage, payload.current)
            break
          case 'laser': await ctx.syncLaserState(); break
          case 'video': await ctx.fetchVideoStatus(); break
          case 'experiment': await syncExperiment(ctx); break
          case 'temp_control':
            // The controller's monitor owns telemetry/plan recording; sync the
            // experiment status too so isRecording and the top capsule update
            // at run start (not only after the run).
            await ctx.readTempControlStatus();
            await syncExperiment(ctx);
            break
          case 'experiment_run':
            if (payload.batch_id || payload.run_id) {
              ctx.pinExperimentRun?.(payload.batch_id || payload.run_id)
            }
            break
          case 'plans': await ctx.fetchPlans(); break
          case 'agent_inbox': window.dispatchEvent(new Event(INBOX_CHANGED_EVENT)); break
        }
        return
      }

      // C. Pop a system toast
      if (action === 'show_system_toast' && payload) {
        ElMessage({ message: payload.message, type: payload.type || 'info' })
        return
      }

      // C2. Backend anomalies/tips inserted into the chat box in agent message style (e.g. autonomous experiment abnormal pause)
      if (action === 'show_agent_message' && payload?.message) {
        ctx.chatHistory.value.push({ role: 'ai', content: payload.message, modelLabel: 'Lab Message' })
        await ctx.scrollToBottom()
        return
      }

      // D. Pure UI state (tool_control_ui only)
      if (action === 'update_ui_state' && payload) {
        applyUiState(ctx, payload.key, payload.value)
      }
    } catch (err) {
      console.error('[Agent UI Bridge] Error:', err)
    }
  }

  const initSSEBridge = (ctx: AgentBridgeContext) => {
    if (eventSourceInstance) {
      eventSourceInstance.close()
    }

    // 1. Register the reactive variables the agent may set: exactly the roots of
    //    the keys in shared/ui_state.json (the single UI-state definition).
    uiRegistry = buildUiRegistry(ctx)

    eventSourceInstance = new EventSource(`${BACKEND_URL}/api/ui/stream-bridge?token=${window.__LAB_OS_TOKEN__ || ''}`)

    // Uniformly dispatched to handleAgentMessage (state_changed / show_system_toast / update_ui_state)
    eventSourceInstance.onmessage = (e) => handleAgentMessage(ctx, e)
    eventSourceInstance.onopen = () => {
      void Promise.allSettled([ctx.fetchVideoStatus(), ctx.readTempControlStatus(), syncExperiment(ctx)])
    }

    eventSourceInstance.onerror = (err) => {
      console.warn('SSE connection error, waiting for automatic reconnection...', err)
    }
  }

  const closeSSEBridge = () => {
    if (eventSourceInstance) {
      eventSourceInstance.close()
    }
  }

  return {
    initSSEBridge,
    closeSSEBridge
  }
}
