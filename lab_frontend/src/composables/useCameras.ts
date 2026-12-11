import { BACKEND_URL } from '../api/endpoints'
import { ElMessage } from 'element-plus'
import axios from 'axios'
import * as backendApi from '../api/backend'
import { computed, reactive, ref, watch, type Ref } from 'vue'
import { cameraLabel, configuredCameras } from './cameraList'

// Camera matrix: selection, grid layout, names/units/rotation and snapshots.
export interface CamerasContext {
  fetchVideoStatus: () => Promise<boolean>
  liveTemperatures: Ref<Record<string, number | null>>
  runStream: Record<string, boolean>
}

export interface CameraConfig {
  id: string
  name: string
  unit: string
  url: string
}

export function useCameras(ctx: CamerasContext) {
  const {
    fetchVideoStatus, liveTemperatures, runStream
  } = ctx

  const isVideoCollapsed = ref(false)
  const selectedCamera = ref(['cam1', 'cam2'])
  const showCamSettings = ref(false)

  const streamNonce = ref(0)

  // One settings object per camera, kept while the configured list changes,
  // so names and units edited in the UI stay with their camera.
  const configCache = new Map<string, CameraConfig>()
  function configFor(id: string): CameraConfig {
    if (!configCache.has(id)) {
      configCache.set(id, reactive({
        id, name: cameraLabel(id), unit: '°C',
        url: `${BACKEND_URL}/api/video/stream/${id}?token=${window.__LAB_OS_TOKEN__ || ''}`
      }))
    }
    return configCache.get(id)!
  }
  // Only the cameras in the backend's camera_sources config.
  const cameraConfigs = computed(() => configuredCameras.value.map(configFor))

  const camRotation = reactive<Record<string, number>>({
    cam1: 0, cam2: 0, cam3: 0, cam4: 0, cam5: 0, cam6: 0
  })

  const liveReadings = computed(() => cameraConfigs.value
    .filter(cam => Object.hasOwn(liveTemperatures.value, cam.id))
    .map(cam => ({
      camId: cam.id,
      label: cam.name,
      unit: cam.unit || '°C',
      value: liveTemperatures.value[cam.id]
    })))

  async function rotateCam(camId: string) {
    const next = ((camRotation[camId] || 0) + 90) % 360
    camRotation[camId] = next
    try {
      await backendApi.setVideoRotation({ cam_id: camId, rotation: next })
    } catch (e) {
      console.warn('[rotateCam] failed to sync to backend', e)
    }
  }

  async function fetchCamRotations() {
    try {
      const res = await backendApi.getVideoRotations()
      const rotations = res.data?.rotations || {}
      Object.keys(camRotation).forEach(k => {
        if (rotations[k] != null) camRotation[k] = rotations[k]
      })
    } catch (e) {
      console.warn('[fetchCamRotations] fetch failed', e)
    }
  }

  async function fetchCameraSettings() {
    try {
      const res = await backendApi.getVideoNames()
      const names = res.data?.names || {}
      cameraConfigs.value.forEach(cam => {
        if (names[cam.id]) cam.name = names[cam.id]
      })
    } catch (e) {
      console.warn('[fetchCameraSettings] name fetch failed', e)
    }
    try {
      const res = await backendApi.getVideoUnits()
      const units = res.data?.units || {}
      cameraConfigs.value.forEach(cam => {
        if (units[cam.id]) cam.unit = units[cam.id]
      })
    } catch (e) {
      console.warn('[fetchCameraSettings] unit fetch failed', e)
    }
  }

  async function saveCamSettings() {
    try {
      for (const cam of cameraConfigs.value) {
        await backendApi.setVideoName({ cam_id: cam.id, name: cam.name })
        await backendApi.setVideoUnit({ cam_id: cam.id, unit: cam.unit || '°C' })
      }
      showCamSettings.value = false
      ElMessage.success('Camera settings saved')
    } catch (e) {
      ElMessage.error('Failed to save camera settings')
    }
  }

  const handleCameraChange = (val: string[]) => {

    if (val.includes('all')) {
      selectedCamera.value = cameraConfigs.value.map(cam => cam.id)
      return
    }

    if (val.length === 0) {
      selectedCamera.value = cameraConfigs.value.map(cam => cam.id)
      return
    }

    const allIds = cameraConfigs.value.map(c => c.id)
    selectedCamera.value = allIds.filter(id => val.includes(id))
  }

  watch(selectedCamera, (val) => {
    if (Array.isArray(val) && val.length) {
      localStorage.setItem('lab_os_selected_cameras', JSON.stringify(val))
    }
  })

  const currentGridClass = computed(() => {
    const count = selectedCamera.value.length
    if (count === 1) return 'grid-1'
    if (count === 2) return 'grid-2'
    if (count === 3 || count === 4) return 'grid-4'
    if (count === 5 || count === 6) return 'grid-6'
    return 'grid-4'
  })

  const activeDisplayCells = computed(() => {
    const allCams = cameraConfigs.value || []
    const selectedIds = selectedCamera.value
    const selectedCamObjs = allCams.filter(c => selectedIds.includes(c.id))
    const count = selectedCamObjs.length

    if (count === 1 || count === 2 || count === 4) {
      return selectedCamObjs
    }

    if (count === 3) {
      return [
        ...selectedCamObjs,
        { id: 'placeholder_blank', name: 'Cam', isPlaceholder: true, url: '' }
      ]
    }

    if (count === 5) {
      const unselectedCam = allCams.find(c => !selectedIds.includes(c.id))
      return [
        ...selectedCamObjs,
        unselectedCam || { id: 'placeholder_blank_6', name: 'Cam 6', isPlaceholder: true, url: '' }
      ]
    }

    if (count === 6) {
      return allCams
    }

    return selectedCamObjs
  })
  const toggleSingleStream = async (camId: string, val: boolean) => {
    try {
      const res = await backendApi.toggleVideo({ cam_id: camId, run: val })
      if (res.data?.status !== 'success') {
        ElMessage.warning(res.data?.detail || `Camera ${camId.toUpperCase()} did not change state.`)
        return
      }
      runStream[camId] = val
      streamNonce.value++
      ElMessage({ message: `${camId.toUpperCase()} ${val ? 'started' : 'stopped'}`, type: 'success', duration: 1200 })
    } catch (error) {
      if (axios.isCancel(error)) return
      console.warn(`[Video Stream] ${camId} communication error:`, error)
      ElMessage.error((error as any)?.response?.data?.detail || `Communication error (${camId.toUpperCase()})`)
    } finally {
      await fetchVideoStatus()
    }
  }

  const captureVideoFrame = async () => {
    const count = selectedCamera.value.length
    const camParam = count === 6 ? 'all' : selectedCamera.value.join(',')
    const cols = currentGridClass.value === 'grid-6' ? 6 : (currentGridClass.value === 'grid-2' ? 2 : (currentGridClass.value === 'grid-1' ? 1 : 4))

    try {
      const response = await backendApi.getVideoFrame({ cam_id: camParam, cols })
      {
        const blob = response.data
        const url = window.URL.createObjectURL(blob)

        const now = new Date()
        const timeStamp = [
          now.getFullYear(),
          String(now.getMonth() + 1).padStart(2, '0'),
          String(now.getDate()).padStart(2, '0'),
          '_',
          String(now.getHours()).padStart(2, '0'),
          String(now.getMinutes()).padStart(2, '0'),
          String(now.getSeconds()).padStart(2, '0')
        ].join('')

        const fileNamePrefix = count === 6 ? `Matrix_Grid_${cols}x` : `Snapshot_${camParam}`

        const link = document.createElement('a')
        link.href = url
        link.download = `${fileNamePrefix}_${timeStamp}.jpg`

        document.body.appendChild(link)
        link.click()

        document.body.removeChild(link)
        window.URL.revokeObjectURL(url)

        ElMessage({ message: 'Snapshot downloaded!', type: 'success', plain: true })
      }
    } catch (err) {
      console.error('Snapshot failed:', err)
      ElMessage({ message: 'Failed to connect to backend API', type: 'error', plain: true })
    }
  }

  return {
    activeDisplayCells, camRotation, cameraConfigs, captureVideoFrame, currentGridClass,
    fetchCamRotations, fetchCameraSettings, handleCameraChange, isVideoCollapsed, liveReadings,
    rotateCam, saveCamSettings, selectedCamera, showCamSettings, streamNonce, toggleSingleStream
  }
}
