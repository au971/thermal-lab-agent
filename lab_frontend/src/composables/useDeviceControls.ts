import { BACKEND_URL } from '../api/endpoints'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as backendApi from '../api/backend'
import { onMounted, onUnmounted, ref } from 'vue'

// Power supply and laser controls, their 1 s status polling, and releasing
// page-owned hardware when the page unloads.
// `ctx` is App.vue's shared state bag (refs, reactive forms and callbacks
// from several composables); it is passed through as one loose object.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Context = Record<string, any>

export function useDeviceControls(ctx: Context) {
  const {
    actualHardware, applyJasperStatus, channelsState, clearAllTimers, fetchPowerDevices,
    isRecording, isTempControlRunning, jasperStatus, laserForm, manual, mp711057State,
    powerDevices, powerForm, refreshLiveTemperatures, setPowerDevice, setTimer, startMode,
    stopExperiment, syncPowerState
  } = ctx

  const isPowerLoading = ref(false)
  let lastPowerCommandAt = 0

  // A planned OFF (user command or backend shutdown) is not an anomaly. Track it
  // so the 1 s power poll shows the normal "deactivated" toast instead of the red
  // "output was turned off" warning. The red warning remains for watchdog trips,
  // protection shutdowns and cable pulls (no marker).
  const EXPECTED_POWER_OFF_TTL_MS = 8000
  const expectedPowerOff = new Map<string, { until: number; kind: string }>()

  const markExpectedPowerOff = (channel: string | null | undefined, kind = 'notify') => {
    if (!channel) return
    const key = String(channel)
    const existing = expectedPowerOff.get(key)
    if (existing && existing.kind === 'command' && Date.now() <= existing.until) return
    expectedPowerOff.set(key, { until: Date.now() + EXPECTED_POWER_OFF_TTL_MS, kind })
  }

  const getExpectedPowerOff = (channel: string) => {
    const key = String(channel)
    const entry = expectedPowerOff.get(key)
    if (!entry) return null
    if (Date.now() > entry.until) {
      expectedPowerOff.delete(key)
      return null
    }
    return entry
  }

  const clearExpectedPowerOff = (channel: string) => {
    if (channel) expectedPowerOff.delete(String(channel))
  }

  const isLaserLoading = ref(false)

  const isJasperShutterLoading = ref(false)
  const isJasperPowerLoading = ref(false)

  const handlePowerSwitch = async (newState: boolean) => {
    if (isPowerLoading.value) return
    isPowerLoading.value = true
    lastPowerCommandAt = Date.now()

    const currentCh = powerForm.channel
    const targetState = channelsState[currentCh]
    const deviceId = powerForm.deviceId
    const deviceName = powerDevices.value.find((d: { id: string }) => d.id === deviceId)?.name || deviceId
    const powerChannel = deviceId === 'mp711057' ? 'MAIN' : currentCh

    if (newState) clearExpectedPowerOff(powerChannel)
    else markExpectedPowerOff(powerChannel, 'command')

    try {
      await backendApi.writePower({
        channel: currentCh,
        voltage: targetState.voltage,
        current: targetState.current,
        is_on: newState
      })

      if (newState) manual.powerOutputs.set(currentCh, deviceId)
      else manual.powerOutputs.delete(currentCh)
      await fetchPowerDevices()

      ElMessage({
        message: `${deviceName} ${newState ? 'energized' : 'deactivated'}.`,
        type: 'success',
        plain: true
      })
    } catch (error: any) {
      targetState.is_on = !newState
      if (!newState) clearExpectedPowerOff(powerChannel)
      const backendMsg = error.response?.data?.detail || error.message || 'Power command failed.'
      ElMessage({ message: backendMsg, type: 'error', plain: true })
      await syncPowerState()
    } finally {
      isPowerLoading.value = false
    }
  }

  const handlePowerDeviceSwitch = async (newDeviceId: string) => {
    if (!newDeviceId || newDeviceId === powerForm.deviceId) return

    const oldId = powerForm.deviceId
    const oldDevice = powerDevices.value.find((d: { id: string }) => d.id === oldId)
    const targetDevice = powerDevices.value.find((d: { id: string }) => d.id === newDeviceId)

    let turnOffOld = false
    if (oldDevice?.is_on) {
      try {
        await ElMessageBox.confirm(
          `${oldDevice.name} output is currently ON. Turn it off before switching?`,
          'Switch DC Device',
          {
            confirmButtonText: 'Turn off & switch',
            cancelButtonText: 'Switch without turning off',
            distinguishCancelAndClose: true,
            closeOnClickModal: false,
            closeOnPressEscape: false,
            type: 'warning'
          }
        )
        turnOffOld = true
      } catch (action) {
        if (action === 'cancel') turnOffOld = false
        else return
      }
    }

    if (turnOffOld) {
      const ch = oldId === 'mp711057' ? 'CH1' : powerForm.channel
      try {
        await backendApi.writePower({ channel: ch, voltage: 0, current: 0, is_on: false })
        manual.powerOutputs.delete(ch)
        lastPowerCommandAt = Date.now()
      } catch (e: any) {
        ElMessage.error(e.response?.data?.detail || 'Failed to turn off the old DC device; switch cancelled.')
        return
      }
    }

    try {
      await setPowerDevice(newDeviceId)
      ElMessage.success(`DC device switched to ${targetDevice?.name || newDeviceId}`)
    } catch (error: any) {
      ElMessage.error(error.response?.data?.detail || 'Could not switch the DC device.')
      await fetchPowerDevices()
    }
  }

  const fetchPowerStatus = async () => {
    const settling = isPowerLoading.value || (Date.now() - lastPowerCommandAt < 2500)
    try {
      const deviceId = powerForm.deviceId
      const channel = deviceId === 'mp711057' ? 'MAIN' : powerForm.channel
      const res = await backendApi.getPowerStatus(channel)
      const d = res.data || {}
      if (deviceId !== powerForm.deviceId || (d.device && d.device !== deviceId)) return
      if (deviceId !== 'mp711057' && channel !== powerForm.channel) return
      actualHardware.power = d.is_on && d.power !== null && d.power !== undefined
        ? d.power : null
      const stateChannel = deviceId === 'mp711057' ? 'CH1' : channel
      const powerChannel = channel
      const deviceName = powerDevices.value.find((x: { id: string; name?: string }) => x.id === deviceId)?.name
        || (deviceId === 'mp711057' ? 'MP711057' : 'SPD3303C')
      // The backend tags an intentional OFF in the status payload. This is the
      // race-free fallback for when the SSE event arrives after a poll.
      const backendExpectedOff = !!d.expected_off
      if (!settling && d.is_connected && d.is_on === false && manual.powerOutputs.get(stateChannel) === deviceId) {
        manual.powerOutputs.delete(stateChannel)
      }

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

        const st = channelsState.CH1
        if (st) {
          const vs = Number(d.voltage_set)
          const cs = Number(d.current_set)
          if (d.is_connected && Number.isFinite(vs)) mp711057State.voltageSet = vs
          if (d.is_connected && Number.isFinite(cs)) mp711057State.currentSet = cs
          if (d.is_connected && Number.isFinite(vs) && (!mp711057State.setpointsLoaded || d.is_on)) st.voltage = vs
          if (d.is_connected && Number.isFinite(cs) && (!mp711057State.setpointsLoaded || d.is_on)) st.current = cs
          if (d.is_connected) mp711057State.setpointsLoaded = true

          if (settling) {
            // Command in flight / just finished: don't reconcile the optimistic
            // switch state against a device read that may still be stale. A stale
            // ON read must not undo an OFF that was just requested.
            if (d.is_on && !getExpectedPowerOff(powerChannel) && !backendExpectedOff) {
              st.is_on = true
              actualHardware.voltage = d.voltage || '0.00'
              actualHardware.current = d.current || '0.00'
            }
          } else if (st.is_on && (!d.is_on || !d.is_connected)) {
            const expected = d.is_connected
              ? (getExpectedPowerOff(powerChannel) || (backendExpectedOff ? { kind: 'backend' } : null))
              : null
            const lostDuringExperiment = !expected
              && isRecording.value
              && ['Start with Both', 'Start with DC'].includes(startMode.value)
            st.is_on = false
            actualHardware.voltage = '0.00'
            actualHardware.current = '0.00'
            if (d.is_connected && expected) {
              if (expected.kind !== 'command') {
                ElMessage({ message: `${deviceName} deactivated.`, type: 'success', plain: true })
              }
            } else {
              const base = d.is_connected
                ? `${deviceName} output turned off unexpectedly.`
                : `${deviceName} disconnected — output off.`
              ElMessage({
                message: base + (lostDuringExperiment ? ' Experiment stopped.' : ''),
                type: 'error',
                plain: true
              })
            }
            clearExpectedPowerOff(powerChannel)
            if (lostDuringExperiment) await stopExperiment(false)
          } else if (d.is_on) {
            st.is_on = true
            actualHardware.voltage = d.voltage || '0.00'
            actualHardware.current = d.current || '0.00'
          } else {
            st.is_on = false
            actualHardware.voltage = '0.00'
            actualHardware.current = '0.00'
          }
        }
        return
      }

      const { voltage, current, is_on, is_connected } = d
      const currentState = channelsState[powerForm.channel]

      if (settling) {
        if (is_on && currentState && !getExpectedPowerOff(powerChannel) && !backendExpectedOff) {
          currentState.is_on = true
          actualHardware.voltage = voltage || '0.00'
          actualHardware.current = current || '0.00'
        }
      } else if (currentState?.is_on && (!is_on || !is_connected)) {
        const expected = is_connected
          ? (getExpectedPowerOff(powerChannel) || (backendExpectedOff ? { kind: 'backend' } : null))
          : null
        const lostDuringExperiment = !expected
          && isRecording.value
          && ['Start with Both', 'Start with DC'].includes(startMode.value)
        currentState.is_on = false
        actualHardware.voltage = '0.00'
        actualHardware.current = '0.00'

        if (is_connected && expected) {
          if (expected.kind !== 'command') {
            ElMessage({ message: `${deviceName} deactivated.`, type: 'success', plain: true })
          }
        } else {
          const label = `${deviceName} ${powerForm.channel}`
          const base = is_connected
            ? `${label} output turned off unexpectedly.`
            : `${label} disconnected — output off.`
          ElMessage({
            message: base + (lostDuringExperiment ? ' Experiment stopped.' : ''),
            type: 'error',
            plain: true
          })
        }
        clearExpectedPowerOff(powerChannel)

        if (lostDuringExperiment) await stopExperiment(false)
      } else if (is_on && currentState) {
        currentState.is_on = true
        actualHardware.voltage = voltage || '0.00'
        actualHardware.current = current || '0.00'
      } else {
        actualHardware.voltage = '0.00'
        actualHardware.current = '0.00'
      }
    } catch (err: any) {
      const currentState = channelsState[powerForm.deviceId === 'mp711057' ? 'CH1' : powerForm.channel]
      if (!settling && currentState?.is_on) {
        currentState.is_on = false
        if (isRecording.value && ['Start with Both', 'Start with DC'].includes(startMode.value)) {
          ElMessage.error('Connection lost, stopping experiment.')
          await stopExperiment(false)
        }
      }
    }
  }

  const handleLaserSwitch = async (newState: boolean) => {
    if (isLaserLoading.value) return
    isLaserLoading.value = true

    try {
      await backendApi.toggleLaser(newState)
      manual.laserOn = newState
      laserForm.isOn = newState
      ElMessage({
        message: newState ? '808 nm laser activated.' : '808 nm laser deactivated.',
        type: newState ? 'warning' : 'info',
        plain: true
      })
    } catch (error: any) {
      laserForm.isOn = false
      const backendMsg = error.response?.data?.detail || error.message || 'Laser command failed.'
      ElMessage({ message: backendMsg, type: 'error', plain: true })
    } finally {
      isLaserLoading.value = false
    }
  }

  const handleJasperShutter = async (state: 'open' | 'close') => {
    if (isJasperShutterLoading.value) return
    if (!['open', 'close'].includes(state)) return

    if (state === 'open') {
      const emissionOn = jasperStatus.emissionEnabled
      const warning = emissionOn
        ? 'Emission is ON. Opening the shutter will emit 1030 nm laser. Confirm the beam path is safe.'
        : 'Emission is OFF. Opening the shutter is safe now, but no laser will be emitted until emission is enabled in the Fluence GUI.'
      try {
        await ElMessageBox.confirm(warning, 'Open Jasper Shutter', {
          confirmButtonText: 'Open Shutter',
          cancelButtonText: 'Cancel',
          type: 'warning'
        })
      } catch {
        return
      }
    }

    isJasperShutterLoading.value = true
    try {
      await backendApi.setJasperShutter(state, state === 'open')
      manual.jasperOpen = state === 'open'
      await fetchLaserStatus()
      ElMessage({
        message: state === 'open' ? 'Jasper shutter opened.' : 'Jasper shutter closed.',
        type: state === 'open' ? 'warning' : 'info',
        plain: true
      })
    } catch (error: any) {
      const msg = error.response?.data?.detail || error.message || 'Shutter command failed.'
      ElMessage({ message: msg, type: 'error', plain: true })
      await fetchLaserStatus()
    } finally {
      isJasperShutterLoading.value = false
    }
  }

  const handleJasperPower = async (powerW: number) => {
    if (isJasperPowerLoading.value) return
    if (jasperStatus.shutter === 'OPEN') {
      ElMessage.warning('Close the Jasper shutter before changing power.')
      return
    }
    isJasperPowerLoading.value = true
    try {
      await backendApi.setJasperPower(Number(powerW))
      await fetchLaserStatus()
      ElMessage.success(`Jasper power setpoint: ${Number(powerW).toFixed(1)} W`)
    } catch (error: any) {
      const msg = error.response?.data?.detail || error.message || 'Power command failed.'
      ElMessage({ message: msg, type: 'error', plain: true })
    } finally {
      isJasperPowerLoading.value = false
    }
  }

  const fetchLaserStatus = async () => {
    try {
      const res = await backendApi.getLaserStatus()
      const { is_on, is_connected } = res.data
      laserForm.connected = !!is_connected

      if (laserForm.isOn && (!is_on || !is_connected)) {
        laserForm.isOn = false

        ElMessage({
          message: 'Laser disconnected, switch turned off.',
          type: 'error',
          plain: true
        })

        if (isRecording.value && ['Start with Both', 'Start with Laser'].includes(startMode.value)) {
          ElMessage.error('Laser lost during experiment, stopping.')
          await stopExperiment(false)
        }
      }
      laserForm.isOn = !!is_on
    } catch (err: any) {
      laserForm.connected = false

      if (laserForm.isOn) {
        laserForm.isOn = false

        if (isRecording.value && ['Start with Both', 'Start with Laser'].includes(startMode.value)) {
          ElMessage.error('Connection lost, stopping experiment.')
          await stopExperiment(false)
        }
      }
    }

    try {
      const res = await backendApi.getJasperStatus()
      applyJasperStatus(res.data)
    } catch (err: any) {
      jasperStatus.connected = false
      jasperStatus.state = 'DISCONNECTED'
    }
  }

  const handlePageUnload = () => {
    // Keep the legacy shutdown for hardware this page started. A page observing
    // backend-owned hardware has no local activation to release.
    const send = (path: string, body?: unknown) => fetch(`${BACKEND_URL}${path}`, {
      method: 'POST',
      keepalive: true,
      ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {})
    }).catch(() => {})

    if (manual.experiment && !isTempControlRunning.value) {
      const { planId, channel, usesJasper } = manual.experiment
      manual.experiment = null
      send(`/api/experiment/toggle?run=false&plan_id=${encodeURIComponent(planId)}&channel=${encodeURIComponent(channel)}`)
      if (usesJasper) manual.jasperOpen = true
    }
    if (manual.laserOn) {
      manual.laserOn = false
      send('/api/laser/toggle?state=false')
    }
    if (manual.jasperOpen) {
      manual.jasperOpen = false
      send('/api/lasers/jasper/shutter?state=close')
    }
    if (!isTempControlRunning.value) {
      for (const [channel, deviceId] of manual.powerOutputs) {
        if (deviceId === powerForm.deviceId) {
          send('/api/power/write', { channel, voltage: 0, current: 0, is_on: false })
        }
      }
      manual.powerOutputs.clear()
    }
  }

  onMounted(() => {

    window.addEventListener('beforeunload', handlePageUnload)
    window.addEventListener('pagehide', handlePageUnload)

    let powerPollPending = false
    const pollPower = async () => {
      if (powerPollPending) return
      powerPollPending = true
      try {
        await fetchPowerDevices()
        await fetchPowerStatus()
      } finally {
        powerPollPending = false
      }
    }

    void pollPower()
    void refreshLiveTemperatures()
    setTimer('liveTemperatures', refreshLiveTemperatures, 1000)
    setTimer('powerPollingInterval', pollPower, 1000)
    setTimer('laserPollingInterval', fetchLaserStatus, 1000)
  })

  onUnmounted(() => {

    window.removeEventListener('beforeunload', handlePageUnload)
    window.removeEventListener('pagehide', handlePageUnload)
    handlePageUnload()
    clearAllTimers()
  })

  return {
    handleJasperPower, handleJasperShutter, handleLaserSwitch, handlePowerDeviceSwitch,
    handlePowerSwitch, isJasperPowerLoading, isJasperShutterLoading, isLaserLoading,
    isPowerLoading, markExpectedPowerOff
  }
}
