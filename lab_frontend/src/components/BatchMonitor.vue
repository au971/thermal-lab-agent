<template>
  <!-- Headless monitor: no UI of its own. It polls the latest experiment run so
       the rest of the app (stop button, recovery card, thermal configs) keeps
       working, while the chart area always shows the project history chart. -->
  <slot :show-history="true" />
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { getExperimentRun, getLatestExperimentRun, type ExperimentRun } from '../api/experimentRuns'

const props = defineProps<{ pinnedRunId?: string }>()
const emit = defineEmits<{ latest: [run: ExperimentRun | null] }>()

const run = ref<ExperimentRun | null>(null)
let mounted = false
let loading = false
let timer: ReturnType<typeof setInterval>
let lastRevision = ''

async function refresh() {
  if (loading) return
  loading = true
  try {
    const latest = (await getLatestExperimentRun()).data
    if (!mounted) return
    const pinned = props.pinnedRunId
    let data = latest
    if (pinned && latest?.run_id !== pinned && !['queued', 'running'].includes(latest?.status || '')) {
      data = (await getExperimentRun(pinned)).data
      if (!mounted || pinned !== props.pinnedRunId) return
    }
    if (!data) {
      run.value = null
      emit('latest', null)
      return
    }
    const revision = `${data.run_id}:${data.status}:${data.updated_at}`
    run.value = data
    if (revision !== lastRevision) {
      lastRevision = revision
      emit('latest', data)
    }
  } catch {
    // Transient backend errors: keep the last known state.
  } finally {
    loading = false
  }
}

onMounted(() => {
  mounted = true
  void refresh()
  timer = setInterval(refresh, 2000)
})

watch(() => props.pinnedRunId, () => {
  lastRevision = ''
  void refresh()
})

onUnmounted(() => {
  mounted = false
  clearInterval(timer)
})
</script>
