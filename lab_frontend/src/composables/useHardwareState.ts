import { computed, ref, reactive, type Ref } from 'vue'
import { configuredCameras, setConfiguredCameras } from './cameraList'
import * as backendApi from '../api/backend'

export interface ExperimentSyncContext {
  sampleSec: Ref<number>
  currentPlanId: Ref<string>
  startRunTimer: () => void
  stopRunTimer: () => void
  fetchExperimentChartData: () => Promise<void>
  switchPlan: (planId: string) => Promise<void>
  timers: {
    experimentTimer: any
  }
}

export function useHardwareState() {

  const isRecording = ref(false)
  const isTempControlRunning = ref(false)
  const liveTemperatures = ref<Record<string, number | null>>({})
  let readingTemperatures = false

  const refreshLiveTemperatures = async () => {
    if (readingTemperatures) return
    readingTemperatures = true
    try {
      const { data } = await backendApi.getLiveTemperatures()
      liveTemperatures.value = data.temperatures ?? {}
    } catch {
      liveTemperatures.value = {}
    } finally {
      readingTemperatures = false
    }
  }

  const runStream = reactive<Record<string, boolean>>({
    cam1: false,
    cam2: false,
    cam3: false,
    cam4: false,
    cam5: false,
    cam6: false
  })

  const runningPlanId = ref<string | null>(null)

  const heatMin = ref(0)
  const heatSec = ref(6)
  const coolMin = ref(0)
  const coolSec = ref(4)
  const manualStartMode = ref('Start VLM Only')
  const runningMode = ref('')
  const runner = ref('')
  const runningChannel = ref('')
  const startMode = computed(() => isRecording.value ? runningMode.value : manualStartMode.value)

  const powerForm = reactive({
    deviceId: (typeof localStorage !== 'undefined' && localStorage.getItem('lab.power.deviceId')) || 'spd3303c',
    channel: 'CH1'
  })

  const actualHardware = reactive({
    voltage: '0.00',
    current: '0.00',
    power: null as number | string | null
  })

  const laserForm = reactive({
    deviceId: 'hlm3380',
    isOn: false,
    connected: false
  })

  const jasperStatus = reactive<{
    connected: boolean
    state: string
    laserStatus: string
    emissionEnabled: boolean
    shutter: string
    mode: string
    powerOutputW: number | null
    powerSetpointW: number | null
    currentA: number | null
    currentSetpointA: number | null
    repRateHz: number | null
    preDiv: number | null
    pulseDiv: number | null
    amod: number | null
    amodSource: string
    gating: string
    burst: number | null
    chirp: string
    envTempC: number | null
    errors: string[]
    hasErrors: boolean
    maxPowerW: number
    wavelengthNm: number
    lastUpdate: string | null
  }>({
    connected: false,
    state: 'DISCONNECTED',
    laserStatus: '',
    emissionEnabled: false,
    shutter: 'UNKNOWN',
    mode: '',
    powerOutputW: null,
    powerSetpointW: null,
    currentA: null,
    currentSetpointA: null,
    repRateHz: null,
    preDiv: null,
    pulseDiv: null,
    amod: null,
    amodSource: '',
    gating: '',
    burst: null,
    chirp: '',
    envTempC: null,
    errors: [],
    hasErrors: false,
    maxPowerW: 30,
    wavelengthNm: 1030,
    lastUpdate: null
  })

  const channelsState = reactive<Record<string, { voltage: number; current: number; is_on: boolean }>>({
    CH1: { voltage: 5.00, current: 1.00, is_on: false },
    CH2: { voltage: 5.00, current: 1.00, is_on: false }
  })

  const ensureChannelState = (channelId: string) => {
    if (!channelId) return
    if (!channelsState[channelId]) {
      channelsState[channelId] = { voltage: 5.00, current: 1.00, is_on: false }
    }
  }

  const powerDevices = ref<any[]>([])

  const mp711057State = reactive({
    connected: false,
    idn: '',
    firmware: '',
    scpiVersion: '',
    voltageSet: 0,
    currentSet: 0,
    voltageMeas: 0,
    currentMeas: 0,
    powerMeas: 0,
    isOn: false,
    errorWord: '',
    setpointsLoaded: false,
    lastUpdate: null as string | null
  })

  let powerSelectionRevision = 0

  const applyPowerDevices = (data: { active?: string; devices?: any[] } = {}) => {
    powerDevices.value = data.devices || []
    const activeDevice = powerDevices.value.find(device => device.id === data.active)
    const channelIds = (activeDevice?.channels || [])
      .map((channel: any) => String(channel.id))
      .filter(Boolean)
    channelIds.forEach(ensureChannelState)
    if (!data.active) return
    if (data.active === powerForm.deviceId) {
      if (channelIds.length && !channelIds.includes(powerForm.channel)) {
        powerForm.channel = channelIds[0]
      }
      return
    }
    powerForm.deviceId = data.active
    powerForm.channel = channelIds[0] || 'CH1'
    mp711057State.setpointsLoaded = false
    try { localStorage.setItem('lab.power.deviceId', data.active) } catch { /* ignore */ }
  }

  const fetchPowerDevices = async () => {
    const revision = powerSelectionRevision
    try {
      const res = await backendApi.getPowerDevices()
      if (revision === powerSelectionRevision) applyPowerDevices(res.data)
    } catch (e) {
      console.error('[Power] device list fetch failed:', e)
    }
  }

  const setPowerDevice = async (deviceId: string) => {
    const res = await backendApi.selectPowerDevice(deviceId)
    powerSelectionRevision++
    applyPowerDevices(res.data)
    await syncPowerState()
  }

  const syncPowerState = async (channel?: string, voltage?: number | null, current?: number | null) => {
    const deviceId = powerForm.deviceId
    const ch = deviceId === 'mp711057' ? 'CH1' : (channel || powerForm.channel)
    if (channel && deviceId !== 'mp711057') powerForm.channel = channel

    const st = channelsState[ch]
    if (st) {
      if (voltage !== undefined && voltage !== null) st.voltage = Number(voltage)
      if (current !== undefined && current !== null) st.current = Number(current)
    }

    try {
      const res = await backendApi.getPowerStatus(deviceId === 'mp711057' ? 'MAIN' : ch)
      const d = res.data || {}
      if (deviceId !== powerForm.deviceId || (d.device && d.device !== deviceId)) return
      actualHardware.power = d.is_on && d.power !== null && d.power !== undefined
        ? d.power : null

      if (deviceId === 'mp711057') {
        mp711057State.connected = !!d.is_connected
        mp711057State.idn = d.idn || mp711057State.idn
        mp711057State.firmware = d.firmware || ''
        mp711057State.scpiVersion = d.scpi_version || ''
        mp711057State.voltageMeas = Number(d.voltage) || 0
        mp711057State.currentMeas = Number(d.current) || 0
        mp711057State.powerMeas = Number(d.power) || 0
        mp711057State.isOn = !!d.is_on
        mp711057State.errorWord = d.error || ''
        mp711057State.lastUpdate = new Date().toISOString()

        const vs = Number(d.voltage_set)
        const cs = Number(d.current_set)
        if (d.is_connected && Number.isFinite(vs)) mp711057State.voltageSet = vs
        if (d.is_connected && Number.isFinite(cs)) mp711057State.currentSet = cs
        if (st) {
          // Only overwrite the draft setpoints on first load or while the
          // output is ON (inputs are disabled then). Otherwise the 1 s poll
          // would undo the user's edits.
          if (d.is_connected && Number.isFinite(vs) && (!mp711057State.setpointsLoaded || d.is_on)) st.voltage = vs
          if (d.is_connected && Number.isFinite(cs) && (!mp711057State.setpointsLoaded || d.is_on)) st.current = cs
          if (d.is_connected) mp711057State.setpointsLoaded = true
          st.is_on = !!d.is_on
        }
        actualHardware.voltage = d.is_on ? String(d.voltage ?? '0.00') : '0.00'
        actualHardware.current = d.is_on ? String(d.current ?? '0.00') : '0.00'
        return
      }

      const is_on = !!d.is_on
      if (st) st.is_on = is_on
      if (powerForm.channel === ch) {
        actualHardware.voltage = is_on ? d.voltage : '0.00'
        actualHardware.current = is_on ? d.current : '0.00'
      }
    } catch (e) {
      console.error('[Agent UI Bridge] power status sync failed:', e)
    }
  }

  const applyJasperStatus = (data: any) => {
    const d = data || {}
    Object.assign(jasperStatus, {
      connected: !!d.connected,
      state: d.state || 'DISCONNECTED',
      laserStatus: d.laser_status || '',
      emissionEnabled: !!d.emission_enabled,
      shutter: d.shutter || 'UNKNOWN',
      mode: d.mode || '',
      powerOutputW: typeof d.power_output_w === 'number' ? d.power_output_w : null,
      powerSetpointW: typeof d.power_setpoint_w === 'number' ? d.power_setpoint_w : null,
      currentA: typeof d.current_a === 'number' ? d.current_a : null,
      currentSetpointA: typeof d.current_setpoint_a === 'number' ? d.current_setpoint_a : null,
      repRateHz: typeof d.rep_rate_hz === 'number' ? d.rep_rate_hz : null,
      preDiv: typeof d.pre_div === 'number' ? d.pre_div : null,
      pulseDiv: typeof d.pulse_div === 'number' ? d.pulse_div : null,
      amod: typeof d.amod === 'number' ? d.amod : null,
      amodSource: d.amod_source || '',
      gating: d.gating || '',
      burst: typeof d.burst === 'number' ? d.burst : null,
      chirp: d.chirp || '',
      envTempC: typeof d.env_temp_c === 'number' ? d.env_temp_c : null,
      errors: Array.isArray(d.errors) ? d.errors : [],
      hasErrors: !!d.has_errors,
      maxPowerW: Number(d.max_power_w) || 30,
      wavelengthNm: Number(d.wavelength_nm) || 1030,
      lastUpdate: d.last_update || null
    })
  }

  const syncLaserState = async () => {
    try {
      const res = await backendApi.getLaserStatus()
      laserForm.isOn = !!res.data?.is_on
      laserForm.connected = !!res.data?.is_connected
    } catch (e) {
      console.error('[Agent UI Bridge] laser status sync failed:', e)
    }
    try {
      const res = await backendApi.getJasperStatus()
      applyJasperStatus(res.data)
    } catch (e) {
      jasperStatus.connected = false
      jasperStatus.state = 'DISCONNECTED'
      console.error('[Agent UI Bridge] Jasper status sync failed:', e)
    }
  }

  const fetchVideoStatus = async () => {
    try {
      const res = await backendApi.getVideoStatus()
      const streams = res.data?.streams || {}
      setConfiguredCameras(res.data?.cameras)
      for (const camId of Object.keys(runStream)) {
        if (!configuredCameras.value.includes(camId)) delete runStream[camId]
      }
      for (const camId of configuredCameras.value) runStream[camId] = !!streams[camId]
      return !!res.data?.streams
    } catch (e) {
      console.error('[Agent UI Bridge] video status sync failed:', e)
      return false
    }
  }

  const readTempControlStatus = async () => {
    const res = await backendApi.getTempControlStatus()
    isTempControlRunning.value = !!res.data?.running
    return isTempControlRunning.value
  }

  const fetchExperimentStatus = async (ctx: ExperimentSyncContext) => {
    try {
      const res = await backendApi.getExperimentStatus()
      const { is_running, plan_id, config } = res.data || {}
      const wasRunning = isRecording.value
      isRecording.value = !!is_running
      runningPlanId.value = isRecording.value ? (plan_id || null) : null
      runningMode.value = is_running ? config?.start_mode || '' : ''
      runner.value = isRecording.value ? res.data.runner || (runningMode.value === 'Agent Control' ? 'vlm-monitor' : 'manual') : ''
      runningChannel.value = is_running ? res.data.channel || '' : ''

      if (is_running && config) {
        if (config.heat_duration !== undefined) {
          const h = Math.max(0, Number(config.heat_duration) || 0)
          heatMin.value = Math.floor(h / 60)
          heatSec.value = h % 60
        }
        if (config.cool_duration !== undefined) {
          const c = Math.max(0, Number(config.cool_duration) || 0)
          coolMin.value = Math.floor(c / 60)
          coolSec.value = c % 60
        }
        if (config.sample_interval !== undefined) {
          ctx.sampleSec.value = Number(config.sample_interval) || 2
        }
      }

      if (is_running && !wasRunning) {
        ctx.startRunTimer()
      } else if (!is_running && wasRunning) {
        ctx.stopRunTimer()
      }

      if (is_running && plan_id && ctx.currentPlanId.value !== plan_id) {
        await ctx.switchPlan(plan_id)
      } else {
        await ctx.fetchExperimentChartData()
      }
    } catch (e) {
      console.error('[Agent UI Bridge] experiment status sync failed:', e)
    }
  }

  return {
    liveTemperatures,
    refreshLiveTemperatures,
    isRecording,
    isTempControlRunning,
    runStream,
    runningPlanId,
    heatMin,
    heatSec,
    coolMin,
    coolSec,
    startMode,
    manualStartMode, runningMode, runner, runningChannel,
    powerForm,
    actualHardware,
    laserForm,
    jasperStatus,
    channelsState,
    powerDevices,
    mp711057State,
    fetchPowerDevices,
    setPowerDevice,
    syncPowerState,
    syncLaserState,
    applyJasperStatus,
    fetchVideoStatus,
    readTempControlStatus,
    fetchExperimentStatus
  }
}
