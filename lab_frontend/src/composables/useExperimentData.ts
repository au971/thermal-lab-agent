import { ElMessage, ElMessageBox } from 'element-plus'
import { isDataIndexVisible } from './cameraList'
import * as backendApi from '../api/backend'
import { formatDurationStr, formatElapsed, parseClock, parseToSeconds } from '../utils/time'
import { manualMode } from '../utils/startModes'
import { nextTick, onUnmounted, ref, watch } from 'vue'

// Experiment data for the selected plan: batches, chart config and live
// polling, plan defaults (heat/cool/sample), batch download/delete and CSV export.
// A batch/run row as the plan APIs return it, plus the fields processRunData adds.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Run = Record<string, any>
// `ctx` is App.vue's shared state bag, passed through as one loose object.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Context = Record<string, any>

export function useExperimentData(ctx: Context) {
  const {
    batchRunning, clearTimer, coolMin, coolSec, currentPlanId, deletePlan, experimentActive,
    handleSaveImage, heatMin, heatSec, isRecording, isTempControlRunning, manualStartMode,
    planList, renamePlan, renderAllCharts, runningPlanId, scrollToLatestChart, setTimer, startMode
  } = ctx

  const experimentRuns = ref<Run[]>([])
  const activeTableTab = ref('')

  const selectedColumns = ref(['elapsed', 'data1', 'data2', 'data3', 'data4', 'data5', 'data6', 'voltage', 'current'])

  const showChartConfigDialog = ref(false)
  const chartConfig = ref({
    data_labels: ['Cam 1', 'Cam 2', 'Cam 3', 'Cam 4', 'Cam 5', 'Cam 6'],
    voltage_label: 'Voltage (V)',
    current_label: 'Current (A)',
    left_yaxis_label: 'Temp (°C)',
    elapsed_mode: 'independent',
    xaxis_label: 'Time'
  })

  const chartContext = {
    experimentRuns,
    chartConfig,
    selectedColumns,
    planList,
    currentPlanId
  }

  const processRunData = (run: Run, index: number, totalRuns: number, projectStartSec: number | null): Run => {

    const isIndependent = chartConfig.value.elapsed_mode === 'independent'

      const tLine = run.timeline || []
      const eLine = run.elapsed_sec || []
      const vArray = run.voltages || []
      const cArray = run.currents || []

      const t1Array = run.t1 || []
      const t2Array = run.t2 || []
      const t3Array = run.t3 || []
      const t4Array = run.t4 || []
      const t5Array = run.t5 || []
      const t6Array = run.t6 || []

      const interval = eLine.length > 1 ? ((eLine[1] ?? 0) - (eLine[0] ?? 0)) : 0

      const rows = []

      for (let i = 0; i < tLine.length; i++) {

        let finalElap
        if (isIndependent) {
          finalElap = eLine[i] ?? 0
        } else {
          const clockSec = parseClock(tLine[i])
          finalElap = clockSec - (projectStartSec ?? 0)
          if (finalElap < 0) finalElap += 86400
        }

        rows.push({
          time: tLine[i] || '',
          elapsed: finalElap,
          formattedElapsed: formatElapsed(finalElap, interval),
          voltage: vArray[i] ?? 0,
          current: cArray[i] ?? 0,
          t1: t1Array[i] ?? 0.0,
          t2: t2Array[i] ?? 0.0,
          t3: t3Array[i] ?? 0.0,
          t4: t4Array[i] ?? 0.0,
          t5: t5Array[i] ?? 0.0,
          t6: t6Array[i] ?? 0.0
        })
      }

      let runElapsedSec = 0
      const isLatestBatch = index === totalRuns - 1

      if (isRecording.value && isLatestBatch && run.start_time_stamp) {
        const diffMs = nowTimestamp.value - run.start_time_stamp
        runElapsedSec = Math.max(0, Math.floor(diffMs / 1000))
      }

      else if (rows.length > 0) {
        const startSec = parseToSeconds(rows[0].elapsed)
        const endSec = parseToSeconds(rows[rows.length - 1].elapsed)
        runElapsedSec = Math.max(0, Math.round(endSec - startSec))
      }

      const fallbackHeatSec = Number(heatMin.value || 0) * 60 + Number(heatSec.value || 0)
      const fallbackCoolSec = Number(coolMin.value || 0) * 60 + Number(coolSec.value || 0)

      const rawHeat = run.heat_duration_sec ?? run.heatDurationSec ?? run.heat_duration ?? run.heatDuration ?? fallbackHeatSec
      const rawCool = run.cool_duration_sec ?? run.coolDurationSec ?? run.cool_duration ?? run.coolDuration ?? fallbackCoolSec

      const plannedHeatSec = parseToSeconds(rawHeat)
      const plannedCoolSec = parseToSeconds(rawCool)

      let actualHeatSec = 0
      let actualCoolSec = 0

      if (plannedHeatSec === 0 && plannedCoolSec === 0) {
        actualHeatSec = runElapsedSec
      } else {
        actualHeatSec = Math.min(runElapsedSec, plannedHeatSec)
        const remainingSec = Math.max(0, runElapsedSec - plannedHeatSec)
        actualCoolSec = Math.min(remainingSec, plannedCoolSec)
      }

      return {
        ...run,
        display_heat: formatDurationStr(actualHeatSec),
        display_cool: formatDurationStr(actualCoolSec),
        tableData: rows
      }
  }

  const processRunsData = (runs: Run[]) => {
    if (!Array.isArray(runs)) return []
    const projectStartSec = (runs[0]?.timeline?.length > 0) ? parseClock(runs[0].timeline[0]) : 0
    return runs.map((run, index) => processRunData(run, index, runs.length, projectStartSec))
  }

  const formatBatchConfig = (run: Run) => {
    if (!run) return ''

    const rawMode = run.start_mode ?? run.startMode ?? startMode.value
    const modeMap: Record<string, string> = {
      'Start with DC': 'DC',
      'Start with Laser': 'Laser',
      'Start with Both': 'DC & Laser',
      'Start VLM Only': 'VLM', 'Agent Control': 'Agent'
    }
    const modeText = modeMap[rawMode] || rawMode || 'DC'

    const heatText = run.display_heat || '0 s'
    const coolText = run.display_cool || '0 s'
    const sSec = run.sample_interval_sec ?? run.sampleIntervalSec ?? sampleSec.value

    return `${modeText} | Heat ${heatText} | Cool ${coolText} | Sample ${sSec} s`
  }

  watch(selectedColumns, () => {
    renderAllCharts(chartContext)

    if (currentPlanId.value) {
      localStorage.setItem(`lab_os_columns_${currentPlanId.value}`, JSON.stringify(selectedColumns.value))
      backendApi.setPlanColumns(currentPlanId.value, {
        columns: selectedColumns.value
      }).catch(() => {})
    }
  }, { deep: true })

  watch(
    () => experimentRuns.value.length,
    (newLen, oldLen) => {
      if (newLen > oldLen) {
        setTimeout(() => {
          scrollToLatestChart()
        }, 150)
      }
    }
  )

  const isPlanRunning = (target: string | { id: string }) => {
    if (!target) return false;
    const targetId = typeof target === 'object' ? target.id : target;

    return String(targetId) === String(runningPlanId.value);
  };

  const nowTimestamp = ref(Date.now())

  const startRunTimer = () => {
    nowTimestamp.value = Date.now()
    setTimer('runTimer', () => {
      nowTimestamp.value = Date.now()
    }, 1000)
  }

  const stopRunTimer = () => {
    clearTimer('runTimer')
  }

  const handlePlanCommand = async (command: string) => {
    if (!currentPlanId.value) return

    if (command === 'customChart') {
      showChartConfigDialog.value = true
      return
    }

    if (command === 'rename') {
      await renamePlan()
    } else if (command === 'delete') {
      await deletePlan()
    } else if (command === 'export') {
      try {

        const elapsedMode = chartConfig.value?.elapsed_mode || 'independent'

        const response = await backendApi.exportPlanProject(currentPlanId.value, elapsedMode)
        const blob = response.data
        const currentPlanName = planList.value.find((p: { id: string }) => p.id === currentPlanId.value)?.name || 'Project'

        const url = window.URL.createObjectURL(blob)
        const link = document.createElement('a')
        link.href = url
        link.setAttribute('download', `${currentPlanName}.zip`)
        document.body.appendChild(link)
        link.click()

        document.body.removeChild(link)
        window.URL.revokeObjectURL(url)
        ElMessage.success('Project folder exported successfully!')
      } catch (error: any) {
        console.error(error)
        ElMessage.error('Failed to export project folder')
      }
    }
  }

  const saveChartConfig = async () => {
    if (!currentPlanId.value) return

    try {

      const tagsPayload = [
        ...chartConfig.value.data_labels,
        chartConfig.value.voltage_label,
        chartConfig.value.current_label,
        chartConfig.value.left_yaxis_label,
        chartConfig.value.elapsed_mode,
        chartConfig.value.xaxis_label
      ]

      const labelsPayload = {
        data1: chartConfig.value.data_labels[0],
        data2: chartConfig.value.data_labels[1],
        data3: chartConfig.value.data_labels[2],
        data4: chartConfig.value.data_labels[3],
        data5: chartConfig.value.data_labels[4],
        data6: chartConfig.value.data_labels[5],
        voltage: chartConfig.value.voltage_label,
        current: chartConfig.value.current_label
      }

      const [resTags, resSync] = await Promise.all([
        backendApi.setPlanTags(currentPlanId.value, { tags: tagsPayload }),
        backendApi.syncPlanLabels(currentPlanId.value, labelsPayload)
      ])

      if (resTags.status >= 200 && resTags.status < 300 && resSync.status >= 200 && resSync.status < 300) {
        ElMessage.success('Chart configuration & CSV headers synced successfully!')
        showChartConfigDialog.value = false

        experimentRuns.value = processRunsData(experimentRuns.value)

        renderAllCharts(chartContext)
      } else {
        ElMessage.error('Failed to sync chart configuration or CSV headers')
      }
    } catch (e: any) {
      console.error(e)
      ElMessage.error('Network error while saving chart tags')
    }
  }

  const sampleSec = ref(2)

  let defaultsSave = Promise.resolve()
  let defaultsEdit = 0
  let defaultsTimer: ReturnType<typeof setTimeout> | null = null
  let defaultsResolve: (() => void) | null = null
  const saveExperimentDefaults = () => {
    const planId = currentPlanId.value
    if (!planId || experimentActive.value) return
    defaultsEdit++
    const payload = {
      heat_duration_sec: Number(heatMin.value) * 60 + Number(heatSec.value),
      cool_duration_sec: Number(coolMin.value) * 60 + Number(coolSec.value),
      sample_interval_sec: Number(sampleSec.value),
      start_mode: manualStartMode.value,
      manual_start_mode: manualStartMode.value
    }
    if (defaultsTimer) {
      clearTimeout(defaultsTimer)
      defaultsTimer = null
      defaultsResolve?.()
      defaultsResolve = null
    }
    const task = new Promise<void>(resolve => {
      defaultsResolve = resolve
      defaultsTimer = setTimeout(async () => {
        defaultsTimer = null
        defaultsResolve = null
        try {
          await backendApi.setPlanDefaults(planId, payload)
        } catch (e: any) {
          ElMessage.warning('Could not save experiment defaults.')
        } finally {
          resolve()
        }
      }, 400)
    })
    defaultsSave = defaultsSave.then(() => task)
  }

  const loadExperimentDefaults = async (planId: string) => {
    const edit = defaultsEdit
    try {
      await defaultsSave
      const res = await backendApi.getPlanDefaults(planId)
      if (currentPlanId.value !== planId || edit !== defaultsEdit) return
      const d = res.data || {}
      manualStartMode.value = manualMode(d.manual_start_mode ?? d.start_mode)
      if (experimentActive.value) return
      const totalHeat = Number(d.heat_duration_sec || 0)
      const totalCool = Number(d.cool_duration_sec || 0)
      heatMin.value = Math.floor(totalHeat / 60)
      heatSec.value = totalHeat % 60
      coolMin.value = Math.floor(totalCool / 60)
      coolSec.value = totalCool % 60
      sampleSec.value = d.sample_interval_sec != null ? d.sample_interval_sec : 2
    } catch (e: any) {}
  }

  // Live chart polling: while a run is active only the newest batch changes, so
  // fetch that one run and patch the list instead of transferring and rebuilding
  // the whole project history every tick.
  let chartPollInFlight = false
  let lastChartPollAt = 0
  let projectStartPlanId = ''
  let liveProjectStartSec = 0

  const fetchExperimentChartData = async (force = false) => {
    if (!currentPlanId.value) return
    if (chartPollInFlight) return
    if (!force && (document.hidden || Date.now() - lastChartPollAt < 1200)) return
    chartPollInFlight = true
    lastChartPollAt = Date.now()
    try {
      const live = isRecording.value || isTempControlRunning.value || batchRunning.value
      if (live && projectStartPlanId === currentPlanId.value && experimentRuns.value.length > 0) {
        const response = await backendApi.getPlanLatestRun(currentPlanId.value)
        const rawRun = response.data?.run
        if (!rawRun) return
        const total = experimentRuns.value.length
        const last = experimentRuns.value[total - 1]
        if (last && last.run_id === rawRun.run_id) {
          const processed = processRunData(rawRun, total - 1, total, liveProjectStartSec)
          processed.start_time_stamp = last.start_time_stamp
          experimentRuns.value.splice(total - 1, 1, processed)
        } else {
          const processed = processRunData(rawRun, total, total + 1, liveProjectStartSec)
          if (isRecording.value) processed.start_time_stamp = Date.now()
          experimentRuns.value.push(processed)
          activeTableTab.value = processed.run_id
        }
      } else {
        const response = await backendApi.getPlanData(currentPlanId.value)
        const runs = response.data?.runs || []
        const lastStamp = (isRecording.value && experimentRuns.value.length > 0)
          ? experimentRuns.value[experimentRuns.value.length - 1].start_time_stamp
          : null

        projectStartPlanId = currentPlanId.value
        liveProjectStartSec = (runs[0]?.timeline?.length > 0) ? parseClock(runs[0].timeline[0]) : 0
        experimentRuns.value = processRunsData(runs)

        if (isRecording.value && experimentRuns.value.length > 0 && lastStamp) {
          experimentRuns.value[experimentRuns.value.length - 1].start_time_stamp = lastStamp
        }
        if (experimentRuns.value.length > 0 && !activeTableTab.value) {
          activeTableTab.value = experimentRuns.value[experimentRuns.value.length - 1].run_id
        }
      }
      await nextTick()
      renderAllCharts(chartContext)
    } catch (error: any) {
      console.warn("Failed to poll and synchronize multi-metric data", error)
    } finally {
      chartPollInFlight = false
    }
  }

  // Timers skip while the tab is hidden; catch up once it is visible again.
  const onChartVisibilityChange = () => {
    if (!document.hidden) void fetchExperimentChartData(true)
  }
  document.addEventListener('visibilitychange', onChartVisibilityChange)
  onUnmounted(() => document.removeEventListener('visibilitychange', onChartVisibilityChange))

  const handleDownloadBatch = (folderName: string, targetPlanId?: string) => {
    const planId = targetPlanId || currentPlanId.value || 'plan_1'

    const elapsedMode = chartConfig.value?.elapsed_mode || 'independent'
    const downloadUrl = backendApi.getBatchDownloadUrl(folderName, planId, elapsedMode)

    const link = document.createElement('a')
    link.href = downloadUrl
    link.setAttribute('download', `${folderName}.zip`)
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)

    ElMessage.info(`Generating and downloading [${folderName}] data package...`)
  }

  const handleDeleteBatch = (folderName: string, index: number, targetPlanId?: string) => {
    const planId = targetPlanId || currentPlanId.value || 'plan_1'

    ElMessageBox.confirm(
      `Delete this batch [${folderName}] ?`,
      'Warning',
      {
        confirmButtonText: 'Confirm',
        cancelButtonText: 'Cancel',
        type: 'warning',
        confirmButtonClass: 'el-button--danger'
      }
    ).then(async () => {
      try {
        const res = await backendApi.deleteBatch(folderName, planId)
        if (res.data.status === 'success') {
          ElMessage.success('Batch folder successfully deleted')
          experimentRuns.value.splice(index, 1)
        }
      } catch (err: any) {
        console.error(err)
        ElMessage.error(err.response?.data?.detail || 'Failed to delete the data folder')
      }
    }).catch(() => {})
  }

  const handleColumnsChange = () => {
    console.log("Currently checked columns:", selectedColumns.value)
    renderAllCharts(chartContext)
  }

  const handleExportCommand = (command: string) => {
    if (command === 'csv') {
      handleExportCSV()
    } else if (command === 'image') {
      handleSaveImage(chartContext)
    }
  }

  const handleExportCSV = () => {
    if (!experimentRuns.value || experimentRuns.value.length === 0) {
      ElMessage.warning("No experimental data found to export")
      return
    }

    let headers = ['Batch No.', 'Run ID']
    const hasTime = selectedColumns.value.includes('time')
    const hasElapsed = selectedColumns.value.includes('elapsed')

    if (hasTime) headers.push('Time')
    if (hasElapsed) {
      headers.push('Elapsed', 'Start Mode', 'Heat', 'Cool', 'Sample(s)')
    }

    for (let i = 1; i <= 6; i++) {
      if (isDataIndexVisible(i) && selectedColumns.value.includes(`data${i}`)) {
        const customLabel = chartConfig.value?.data_labels?.[i - 1] || `Cam ${i}`
        headers.push(`"${customLabel}"`)
      }
    }

    if (selectedColumns.value.includes('voltage')) {
      headers.push(`"${chartConfig.value?.voltage_label || 'Voltage (V)'}"`)
    }
    if (selectedColumns.value.includes('current')) {
      headers.push(`"${chartConfig.value?.current_label || 'Current (A)'}"`)
    }

    let csvContent = "\uFEFF" + headers.join(",") + "\n"
    let totalRowsCount = 0

    experimentRuns.value.forEach((run, index) => {
      const tableData = run.tableData || []

      const interval = tableData.length > 1 ? ((tableData[1].elapsed ?? 0) - (tableData[0].elapsed ?? 0)) : 0
      const runId = run.run_id || 'unknown'
      const batchName = `Batch ${index + 1}`

      const startModeVal = run.start_mode || 'VLM'
      const heatVal = run.display_heat || '0 s'
      const coolVal = run.display_cool || '0 s'
      const sampleVal = run.sample_interval_sec ?? run.sampleIntervalSec ?? 0

      tableData.forEach((row: Run) => {
        let lineData = [batchName, runId]

        if (hasTime) lineData.push(row.time)
        if (hasElapsed) {
          lineData.push(
            formatElapsed(row.elapsed, interval),
            `"${startModeVal}"`,
            `"${heatVal}"`,
            `"${coolVal}"`,
            sampleVal
          )
        }

        for (let i = 1; i <= 6; i++) {
          if (isDataIndexVisible(i) && selectedColumns.value.includes(`data${i}`)) {
            lineData.push(row[`t${i}`] ?? 0)
          }
        }
        if (selectedColumns.value.includes('voltage')) lineData.push(row.voltage ?? 0)
        if (selectedColumns.value.includes('current')) lineData.push(row.current ?? 0)

        csvContent += lineData.join(",") + "\n"
        totalRowsCount++
      })
    })

    if (totalRowsCount === 0) {
      ElMessage.warning("All runs are empty. No data to export.")
      return
    }

    const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement("a")
    const currentPlanName = planList.value.find((p: { id: string }) => p.id === currentPlanId.value)?.name || 'Project'

    link.href = url
    link.download = `${currentPlanName}_All_Runs.csv`
    link.style.display = 'none'
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)

    ElMessage.success(`All data (${totalRowsCount} rows) exported successfully!`)
  }

  return {
    activeTableTab, chartConfig, chartContext, experimentRuns, fetchExperimentChartData,
    formatBatchConfig, handleColumnsChange, handleDeleteBatch, handleDownloadBatch,
    handleExportCommand, handlePlanCommand, isPlanRunning, loadExperimentDefaults, processRunsData,
    sampleSec, saveChartConfig, saveExperimentDefaults, selectedColumns, showChartConfigDialog,
    startRunTimer, stopRunTimer
  }
}
