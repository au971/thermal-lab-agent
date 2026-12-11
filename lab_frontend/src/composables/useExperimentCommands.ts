import { ElMessage, ElMessageBox } from 'element-plus'
import * as backendApi from '../api/backend'
import { cancelExperimentRun, getLatestExperimentRun } from '../api/experimentRuns'
import { formatDuration } from '../utils/time'
import { manualMode } from '../utils/startModes'
import { ref, watch } from 'vue'

// Manual experiment start/stop from the toolbar (monitor, temperature control,
// timed heat/cool), and the hardware this page switched on itself (`manual`).
type ManualExperiment = {
  planId: string; channel: string; usesDc: boolean; usesLaser: boolean; usesJasper: boolean
}

// `ctx` is App.vue's shared state bag (refs, reactive forms and callbacks
// from several composables); it is passed through as one loose object.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Context = Record<string, any>

export function useExperimentCommands(ctx: Context) {
  const {
    activeTab, batchRunning, channelsState, chartConfig, clearTimer, coolMin, coolSec,
    currentPlanId, experimentActive, experimentRuns, fetchExperimentChartData, heatMin, heatSec,
    isRecording, isTempControlRunning, jasperStatus, laserForm, loadExperimentDefaults,
    manualStartMode, markExpectedPowerOff, powerDevices, powerForm, readTempControlStatus, runner,
    runningChannel, runningMode, runningPlanId, sampleSec, saveExperimentDefaults, selectedCamera,
    selectedVlmModel, setTimeoutTimer, setTimer, sharedExperiment, startRunTimer, stopRunTimer
  } = ctx

  const handleStartModeChange = (command: string) => {
    if (experimentActive.value || experimentCommandPending.value) return
    manualStartMode.value = manualMode(command)
    saveExperimentDefaults()
  }

  const STOP_BUFFER_MS = 800
  // Hardware this page switched on itself. Experiment commands and device
  // controls share it; it is released on stop and on page unload.
  const manual: {
    experiment: ManualExperiment | null; powerOutputs: Map<string, string>
    laserOn: boolean; jasperOpen: boolean
  } = { experiment: null, powerOutputs: new Map(), laserOn: false, jasperOpen: false }

  watch([isRecording, runningPlanId, isTempControlRunning], ([recording, planId, controllerRunning]) => {
    if (manual.experiment && (controllerRunning || !recording || planId !== manual.experiment.planId)) {
      manual.experiment = null
      clearTimer('heatTimer')
      clearTimer('coolTimer')
    }
  })

  // One poller owns live charting: it follows every active run (manual monitor,
  // agent batch or controller) and never runs faster than the sample interval.
  watch(experimentActive, (active) => {
    clearTimer('experimentTimer')
    void fetchExperimentChartData(true)
    if (!active) return
    const sampleSeconds = Number(sampleSec.value)
    const intervalMs = Math.max(2000, Number.isFinite(sampleSeconds) && sampleSeconds > 0
      ? sampleSeconds * 1000
      : 0)
    setTimer('experimentTimer', () => { void fetchExperimentChartData() }, intervalMs)
  })

  watch(isTempControlRunning, (running) => {
    // The controller/monitor saved this run's heat/cool/sample into the plan
    // defaults, so refresh the top capsule after the run.
    if (!running && currentPlanId.value) void loadExperimentDefaults(currentPlanId.value)
  })

  const stopExperiment = async (showToast = true) => {
    if (!showToast && !manual.experiment) return
    const planId = manual.experiment?.planId || runningPlanId.value || currentPlanId.value
    const channel = manual.experiment?.channel || runningChannel.value || powerForm.channel

    try {
      const currentCamId = selectedCamera.value || 'all'
      if (manual.experiment?.usesJasper) {
        await backendApi.setJasperShutter('close').then(() => {
          manual.jasperOpen = false
          jasperStatus.shutter = 'CLOSED'
        }).catch(err => console.error('Failed to close Jasper shutter on stop:', err))
      }
      if (manual.experiment?.usesDc) {
        markExpectedPowerOff(powerForm.deviceId === 'mp711057' ? 'MAIN' : channel)
      }
      await backendApi.toggleExperiment({ run: false, plan_id: planId, cam_id: currentCamId, channel })
      if (manual.experiment?.usesDc) manual.powerOutputs.delete(channel)
      if (manual.experiment?.usesLaser && !manual.experiment.usesJasper) manual.laserOn = false
      manual.experiment = null
      clearTimer('heatTimer')
      clearTimer('coolTimer')
      clearTimer('experimentTimer')
      stopRunTimer()
      isRecording.value = false

      runningPlanId.value = null

      if (showToast) {
        ElMessage.info("Experiment monitoring stopped")
      }

      await new Promise(resolve => setTimeout(resolve, 300))
      await fetchExperimentChartData(true)
    } catch (err: any) {
      console.error("Failed to stop VLM:", err)
      ElMessage.error(err.response?.data?.detail || 'Could not stop experiment monitoring.')
    }
  }

  const runExperimentCommand = async (command: string) => {
    if (command === 'stop' && batchRunning.value) {
      const runChannel = sharedExperiment.value?.plan?.channel || powerForm.channel
      markExpectedPowerOff(powerForm.deviceId === 'mp711057' ? 'MAIN' : runChannel)
      try { await cancelExperimentRun(sharedExperiment.value.run_id); ElMessage.info('Experiment stop requested') }
      catch { ElMessage.error('Could not confirm the stop request') }
      return
    }
    const wantsStop = command === 'stop'
    try {
      if (await readTempControlStatus()) {
        if (wantsStop) {
          markExpectedPowerOff(powerForm.deviceId === 'mp711057' ? 'MAIN' : powerForm.channel)
          await backendApi.stopTempControl()
          ElMessage.info('Stop requested. Waiting for the controller to turn off the output.')
        } else {
          ElMessage.warning('Temperature control is running.')
        }
        return
      }
      if (wantsStop) {
        const latest = (await getLatestExperimentRun()).data
        if (latest?.run_id && ['queued', 'running'].includes(latest.status)
            && ['protocol', 'autonomous_loop', 'spec', 'target_control'].includes(latest.kind ?? '')) {
          markExpectedPowerOff(powerForm.deviceId === 'mp711057' ? 'MAIN' : powerForm.channel)
          await cancelExperimentRun(latest.run_id)
          ElMessage.info('Run stop requested.')
          return
        }
      }
      if (wantsStop && runner.value === 'vlm-monitor') {
        await backendApi.stopVlmMonitor()
        ElMessage.info('Monitoring stop requested.')
        return
      }
      if (!wantsStop) {
        const [experiment, latest] = await Promise.all([backendApi.getExperimentStatus(), getLatestExperimentRun()])
        if (experiment.data.is_running || ['awaiting_approval', 'queued', 'running'].includes(latest.data?.status ?? '')) {
          ElMessage.warning('An experiment is already running.')
          return
        }
      }
    } catch (err: any) {
      ElMessage.error(err.response?.data?.detail || 'Cannot verify the experiment state or confirm the stop request.')
      return
    }

    if (wantsStop) {
      if (isRecording.value) await stopExperiment(true)
      return
    }

    if (!selectedVlmModel.value) {
      ElMessage.warning('Choose a model under VLM Model before measuring temperature.')
      return
    }

    if (!currentPlanId.value) {
      ElMessage.warning("Please create or select a plan first")
      return
    }

    const planId = currentPlanId.value
    const mode = manualStartMode.value
    const currentCh = powerForm.channel
    const deviceId = powerForm.deviceId
    const targetState = channelsState[currentCh]
    const usesDc = ['Start with Both', 'Start with DC'].includes(mode)

    const heatDurationSec = Number(heatMin.value) * 60 + Number(heatSec.value)
    const coolDurationSec = Number(coolMin.value) * 60 + Number(coolSec.value)
    const totalMonitorSec = heatDurationSec + coolDurationSec
    const usesLaser = ['Start with Both', 'Start with Laser'].includes(mode)
    const usesJasper = usesLaser && laserForm.deviceId === 'jasper'
    const run = { planId, channel: currentCh, usesDc, usesLaser, usesJasper }

    if (usesJasper) {
      if (!jasperStatus.connected) {
        ElMessage.error('Jasper is not connected. Check the RS-232 connection.')
        return
      }
      if (!jasperStatus.emissionEnabled) {
        ElMessage.error('Enable emission in the Fluence GUI before starting the experiment.')
        return
      }
      if (jasperStatus.shutter !== 'OPEN') {
        try {
          await ElMessageBox.confirm(
            'The experiment will open the Jasper shutter and emit 1030 nm laser. Confirm the beam path is safe.',
            'Start with Jasper',
            { confirmButtonText: 'Open Shutter & Start', cancelButtonText: 'Cancel', type: 'warning' }
          )
        } catch {
          return
        }
      }
    }

    clearTimer('experimentTimer')
    clearTimer('heatTimer')
    clearTimer('coolTimer')
    const cleanup = []
    try {
      if (usesDc) {
        await backendApi.writePower({
          channel: currentCh, voltage: targetState.voltage, current: targetState.current, is_on: true
        })
        manual.powerOutputs.set(currentCh, deviceId)
        targetState.is_on = true
        cleanup.push(async () => {
          if (powerForm.deviceId !== deviceId) return
          await backendApi.writePower({ channel: currentCh, voltage: 0, current: 0, is_on: false })
          manual.powerOutputs.delete(currentCh)
          targetState.is_on = false
        })
      }
      if (usesJasper && jasperStatus.shutter !== 'OPEN') {
        await backendApi.setJasperShutter('open', true)
        manual.jasperOpen = true
        jasperStatus.shutter = 'OPEN'
        cleanup.push(async () => {
          await backendApi.setJasperShutter('close')
          manual.jasperOpen = false
          jasperStatus.shutter = 'CLOSED'
        })
      } else if (usesLaser && !usesJasper) {
        await backendApi.toggleLaser(true)
        manual.laserOn = true
        laserForm.isOn = true
        cleanup.push(async () => {
          await backendApi.toggleLaser(false)
          manual.laserOn = false
          laserForm.isOn = false
        })
      }

      await backendApi.toggleExperiment(
        { run: true, plan_id: planId, cam_id: selectedCamera.value || 'all', channel: currentCh },
        {
          heat_duration_sec: heatDurationSec,
          cool_duration_sec: coolDurationSec,
          sample_interval_sec: Number(sampleSec.value),
          start_mode: mode,
          data_labels: chartConfig.value?.data_labels || []
        }
      )
    } catch (error: any) {
      const cleanupResults = await Promise.allSettled(cleanup.map(stop => stop()))
      if (cleanupResults.some(result => result.status === 'rejected')) {
        ElMessage.warning('Could not confirm hardware shutdown after start failed. Check the device status.')
      }
      const detail = error.response?.data?.detail
      const reason = Array.isArray(detail)
        ? detail.map(d => d.msg).join(', ')
        : detail || error.message
      ElMessage.error(`Failed to start experiment: ${reason || 'Unknown error'}`)
      return
    }

    manual.experiment = run
    runningMode.value = mode
    runner.value = 'manual'
    runningChannel.value = currentCh
    isRecording.value = true
    runningPlanId.value = planId
    if (mode === 'Start with Laser') activeTab.value = 'laser'
    else if (usesDc) activeTab.value = 'power'
    ElMessage.success(mode === 'Start VLM Only' ? `Started: ${mode} (${formatDuration(totalMonitorSec)})` : `Started: ${mode}`)
    startRunTimer()

    if (usesDc || usesLaser) {
      setTimeoutTimer('heatTimer', async () => {
        if (manual.experiment !== run || isTempControlRunning.value) return
        if (usesDc && powerForm.deviceId === deviceId) {
          try {
            markExpectedPowerOff(deviceId === 'mp711057' ? 'MAIN' : currentCh)
            await backendApi.writePower({ channel: currentCh, voltage: 0, current: 0, is_on: false })
            manual.powerOutputs.delete(currentCh)
            targetState.is_on = false
            const deviceName = powerDevices.value.find((d: { id: string; name?: string }) => d.id === deviceId)?.name || deviceId
            ElMessage({ message: `${deviceName} deactivated.`, type: 'success', plain: true })
          } catch (error: any) {
            ElMessage.error(error.response?.data?.detail || 'Could not turn off DC output.')
          }
        }
        if (usesLaser) {
          try {
            if (usesJasper) {
              await backendApi.setJasperShutter('close')
              manual.jasperOpen = false
              jasperStatus.shutter = 'CLOSED'
            } else {
              await backendApi.toggleLaser(false)
              manual.laserOn = false
              laserForm.isOn = false
            }
          } catch (error: any) {
            ElMessage.error(error.response?.data?.detail || 'Could not stop laser output.')
          }
        }
      }, heatDurationSec * 1000)
    }
    setTimeoutTimer('coolTimer', async () => {
      if (manual.experiment === run && !isTempControlRunning.value) await stopExperiment(false)
    }, totalMonitorSec * 1000 + STOP_BUFFER_MS)
    await fetchExperimentChartData(true)
    if (manual.experiment === run && experimentRuns.value.length > 0) {
      experimentRuns.value[experimentRuns.value.length - 1].start_time_stamp = Date.now()
    }
  }

  const experimentCommandPending = ref(false)
  const submitExperimentCommand = async (command: string) => {
    if (experimentCommandPending.value || (command === 'start' && experimentActive.value)) return
    experimentCommandPending.value = true
    try {
      await runExperimentCommand(command)
    } finally {
      experimentCommandPending.value = false
    }
  }

  return {
    experimentCommandPending, handleStartModeChange, manual, stopExperiment,
    submitExperimentCommand
  }
}
