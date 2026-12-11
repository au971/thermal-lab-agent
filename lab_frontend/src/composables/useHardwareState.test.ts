import { AxiosHeaders } from 'axios'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import * as backendApi from '../api/backend'
import { useExperimentTimers } from './useExperimentTimers'
import { useHardwareState } from './useHardwareState'
import { configuredCameras, DEFAULT_CAMERAS, isColumnVisible } from './cameraList'

vi.mock('../api/backend', () => ({
  getPowerDevices: vi.fn(),
  selectPowerDevice: vi.fn(),
  getPowerStatus: vi.fn(),
  getExperimentStatus: vi.fn(),
  getTempControlStatus: vi.fn(),
  getLiveTemperatures: vi.fn(),
  getVideoStatus: vi.fn(),
}))

// Partial axios responses are enough for the composable under test.
const response = (data: any) => ({
  data, status: 200, statusText: 'OK', headers: {}, config: { headers: new AxiosHeaders() },
})

beforeEach(() => {
  const values = new Map<string, string>()
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => { values.set(key, value) },
  })
})

afterEach(() => {
  configuredCameras.value = [...DEFAULT_CAMERAS]
  vi.unstubAllGlobals()
  vi.clearAllMocks()
  vi.useRealTimers()
})

describe('hardware state reconciliation', () => {
  it('shows only the cameras the backend has configured', async () => {
    const state = useHardwareState()
    expect(Object.keys(state.runStream)).toEqual(DEFAULT_CAMERAS)
    vi.mocked(backendApi.getVideoStatus).mockResolvedValueOnce(
      response({ cameras: ['cam2', 'cam1'], streams: { cam1: false, cam2: true } }))
    expect(await state.fetchVideoStatus()).toBe(true)
    expect(configuredCameras.value).toEqual(['cam1', 'cam2'])
    expect({ ...state.runStream }).toEqual({ cam1: false, cam2: true })
    // Data columns stay six wide (CSV Temp 1-6); only those of configured cameras show.
    expect(['data1', 'data2', 'data3', 'data6', 'voltage'].map(isColumnVisible))
      .toEqual([true, true, false, false, true])

    // An older backend without a camera list keeps the current set.
    vi.mocked(backendApi.getVideoStatus).mockResolvedValueOnce(response({ streams: { cam1: true } }))
    await state.fetchVideoStatus()
    expect({ ...state.runStream }).toEqual({ cam1: true, cam2: false })
  })

  it('displays only current monitor readouts and clears them on disconnect', async () => {
    const state = useHardwareState()
    vi.mocked(backendApi.getLiveTemperatures)
      .mockResolvedValueOnce(response({ temperatures: { cam2: 0, cam4: null } }) as never)
      .mockResolvedValueOnce(response({ temperatures: { cam4: 22.6 } }) as never)
      .mockRejectedValueOnce(new Error('Backend offline'))
    await state.refreshLiveTemperatures()
    expect(state.liveTemperatures.value).toEqual({ cam2: 0, cam4: null })
    await state.refreshLiveTemperatures()
    expect(state.liveTemperatures.value).toEqual({ cam4: 22.6 })
    await state.refreshLiveTemperatures()
    expect(state.liveTemperatures.value).toEqual({})
  })

  it('loads the backend active device without issuing a selection command', async () => {
    localStorage.setItem('lab.power.deviceId', 'spd3303c')
    vi.mocked(backendApi.getPowerDevices).mockResolvedValue(response({
      active: 'mp711057', devices: [{ id: 'mp711057' }],
    }))
    const state = useHardwareState()

    await state.fetchPowerDevices()

    expect(state.powerForm.deviceId).toBe('mp711057')
    expect(backendApi.selectPowerDevice).not.toHaveBeenCalled()
  })

  it('leaves the selected device unchanged when the backend rejects a switch', async () => {
    const conflict = { response: { status: 409, data: { detail: 'Device is in use' } } }
    vi.mocked(backendApi.selectPowerDevice).mockRejectedValueOnce(conflict)
    const state = useHardwareState()

    await expect(state.setPowerDevice('mp711057')).rejects.toBe(conflict)

    expect(state.powerForm.deviceId).toBe('spd3303c')
    expect(backendApi.getPowerStatus).not.toHaveBeenCalled()
  })

  it('tracks a temperature run even when its recording is disabled', async () => {
    vi.mocked(backendApi.getTempControlStatus).mockResolvedValue(response({ running: true }))
    const state = useHardwareState()
    await state.readTempControlStatus()
    expect(state.isTempControlRunning.value).toBe(true)
    expect(state.isRecording.value).toBe(false)
  })

  it.each(['Agent Control', 'Start with DC'])(
    'observes %s from another client without scheduling hardware stop timers',
    async mode => {
      vi.useFakeTimers()
      vi.mocked(backendApi.getExperimentStatus).mockResolvedValue(response({
        is_running: true, plan_id: 'plan_1', config: { start_mode: mode, heat_duration: 1, cool_duration: 1 },
      }))
      const state = useHardwareState()
      state.manualStartMode.value = 'Start with Laser'
      const { timers } = useExperimentTimers()
      const refreshChart = vi.fn(async () => {})
      await state.fetchExperimentStatus({
        currentPlanId: ref('plan_1'), sampleSec: ref(10), timers,
        startRunTimer: vi.fn(), stopRunTimer: vi.fn(),
        fetchExperimentChartData: refreshChart, switchPlan: vi.fn(async () => {}),
      })

      vi.advanceTimersByTime(3000)
      expect(state.isRecording.value).toBe(true)
      expect(state.startMode.value).toBe(mode)
      expect(state.manualStartMode.value).toBe('Start with Laser')
      // Chart polling is owned by App's experimentActive watcher.
      expect(refreshChart).toHaveBeenCalledTimes(1)
      expect(timers.experimentTimer).toBeNull()
      expect(timers.heatTimer).toBeNull()
      expect(timers.coolTimer).toBeNull()
    },
  )
})
