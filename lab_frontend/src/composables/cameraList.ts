import { computed, ref } from 'vue'

// The cameras this installation has, from the backend's `camera_sources`
// config (reported by GET /api/video/status). Until the first status arrives
// the UI assumes the full six. Data columns stay six wide (the CSV keeps
// Temp 1-6); column N belongs to camN and is hidden when camN is not configured.
export const DEFAULT_CAMERAS = ['cam1', 'cam2', 'cam3', 'cam4', 'cam5', 'cam6']

export const configuredCameras = ref<string[]>([...DEFAULT_CAMERAS])

const camNumber = (id: string) => Number(/^cam(\d+)$/i.exec(id)?.[1] || 0)

export function setConfiguredCameras(ids: unknown) {
  if (!Array.isArray(ids)) return
  const clean = [...new Set(ids.map(String).filter(id => camNumber(id) > 0))]
    .sort((a, b) => camNumber(a) - camNumber(b))
  if (clean.length && clean.join() !== configuredCameras.value.join()) configuredCameras.value = clean
}

/** 1-based data column numbers (data1..data6) that belong to a configured camera. */
export const visibleDataIndices = computed(() =>
  configuredCameras.value.map(camNumber).filter(n => n >= 1 && n <= 6))

export const isDataIndexVisible = (i: number) => visibleDataIndices.value.includes(i)

/** False only for a data column (dataN) whose camera is not configured. */
export function isColumnVisible(column: string) {
  const match = /^data(\d)$/.exec(column)
  return !match || isDataIndexVisible(Number(match[1]))
}

export const cameraLabel = (id: string) => `Cam ${camNumber(id) || id}`
