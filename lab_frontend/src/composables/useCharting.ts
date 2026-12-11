import { ref, nextTick, type Ref } from 'vue'
import { isDataIndexVisible } from './cameraList'
import * as echarts from 'echarts'
import { ElMessage } from 'element-plus'
import { formatElapsed } from '../utils/time'

export interface ChartingContext {
  experimentRuns: Ref<any[]>
  chartConfig: Ref<any>
  selectedColumns: Ref<string[]>
  planList: Ref<any[]>
  currentPlanId: Ref<string>
}

const NATURE_PALETTE = [
  '#E64B35', '#4DBBD5', '#00A087', '#3C5488', '#F39B7F', '#8491B4',
  '#E0A800', '#9A60B4'
]

const getBaseChartOption = (isDark: boolean) => {
  const borderColor = isDark ? '#888888' : '#333333'
  const textColor = isDark ? '#b0b0b0' : '#333333'
  const splitColor = isDark ? '#2b2b2b' : '#ebeef5'

  return {
    textStyle: {
      color: textColor,
      fontFamily: 'monospace'
    },
    grid: {
      show: true,
      borderWidth: 1.5,
      borderColor: borderColor,
      left: '10%',
      right: 80,
      bottom: 10,
      top: 60,
      containLabel: true
    }

  }
}

export function useCharting() {

  // Plain object on purpose: ECharts instances must never be wrapped in Vue's
  // deep reactivity, and a per-run signature lets us skip unchanged charts.
  const chartInstances: Record<string, any> = {}
  const renderedVersions: Record<string, string> = {}

  const chartBodyRef = ref<HTMLElement | null>(null)

  let resizeAllChartsRaf: number | null = null

  let chartResizeObserver: ResizeObserver | null = null
  let resizeTimer: ReturnType<typeof setTimeout> | null = null

  const resizeAllCharts = () => {
    Object.values(chartInstances).forEach(chart => {
      if (chart && typeof chart.resize === 'function') {
        chart.resize()
      }
    })
  }

  const scheduleChartResize = () => {
    if (resizeAllChartsRaf) return
    resizeAllChartsRaf = requestAnimationFrame(() => {
      resizeAllChartsRaf = null
      resizeAllCharts()
    })
  }

  // During sidebar motion only the viewport needs to track each frame.
  // Refit the batch canvases once the available width settles.
  const resizeAfterLayout = () => {
    if (resizeTimer !== null) clearTimeout(resizeTimer)
    resizeTimer = setTimeout(() => {
      resizeTimer = null
      scheduleChartResize()
    }, 80)
  }

  const setupChartResize = () => {
    if (chartBodyRef.value) {
      // The batch charts have a fixed height. Folding the video changes
      // how many are visible, but only a width change resizes their canvases.
      let previousWidth: number | undefined
      chartResizeObserver = new ResizeObserver(([entry]) => {
        const width = entry.contentRect.width
        if (width !== previousWidth) {
          previousWidth = width
          resizeAfterLayout()
        }
      })
      chartResizeObserver.observe(chartBodyRef.value)
    }

    window.addEventListener('resize', resizeAfterLayout)
  }

  const teardownChartResize = () => {
    window.removeEventListener('resize', resizeAfterLayout)
    if (resizeTimer !== null) clearTimeout(resizeTimer)
    if (resizeAllChartsRaf !== null) cancelAnimationFrame(resizeAllChartsRaf)
    resizeTimer = null
    resizeAllChartsRaf = null
    if (chartResizeObserver) {
      chartResizeObserver.disconnect()
      chartResizeObserver = null
    }
  }

  const disposeAllCharts = () => {
    Object.values(chartInstances).forEach(chart => { if (chart) chart.dispose() })
    for (const key of Object.keys(chartInstances)) delete chartInstances[key]
    for (const key of Object.keys(renderedVersions)) delete renderedVersions[key]
  }

  const scrollToLatestChart = () => {
    nextTick(() => {
      nextTick(() => {
        if (chartBodyRef.value) {
          chartBodyRef.value.scrollTo({
            top: chartBodyRef.value.scrollHeight,
            behavior: 'smooth'
          })
        }
      })
    })
  }

  function renderAllCharts(ctx: ChartingContext) {

    const isDark = document.documentElement.classList.contains('dark')

    const borderColor = isDark ? '#888888' : '#333333'
    const textColor = isDark ? '#b0b0b0' : '#333333'
    const splitColor = isDark ? '#2b2b2b' : '#ebeef5'

    const activeIds = new Set(ctx.experimentRuns.value.map(run => run.run_id))
    for (const id of Object.keys(chartInstances)) {
      if (activeIds.has(id)) continue
      chartInstances[id]?.dispose()
      delete chartInstances[id]
      delete renderedVersions[id]
    }

    ctx.experimentRuns.value.forEach(run => {
      const domId = `chart-${run.run_id}`
      const chartDom = document.getElementById(domId)
      if (!chartDom) return

      const rows = run.tableData || []
      const lastRow = rows[rows.length - 1]
      const version = [
        rows.length, lastRow?.time ?? '', lastRow?.elapsed ?? '',
        ctx.selectedColumns.value.join(','), isDark ? 'dark' : 'light',
        ctx.chartConfig.value.data_labels?.join('|') ?? '',
        ctx.chartConfig.value.xaxis_label ?? '',
        ctx.chartConfig.value.left_yaxis_label ?? '',
        ctx.chartConfig.value.voltage_label ?? '',
        ctx.chartConfig.value.current_label ?? '',
      ].join('~')
      if (chartInstances[run.run_id] && renderedVersions[run.run_id] === version) return

      let chart = chartInstances[run.run_id]
      if (!chart) {
        chart = echarts.init(chartDom)
        chartInstances[run.run_id] = chart
      }

      const hasAnyDataChecked = [1, 2, 3, 4, 5, 6].some(i => isDataIndexVisible(i) && ctx.selectedColumns.value.includes('data' + i))
      const isVoltChecked = ctx.selectedColumns.value.includes('voltage')
      const isCurrChecked = ctx.selectedColumns.value.includes('current')
      const hasRightData = isVoltChecked || isCurrChecked

      const activeLegendData: string[] = []
      for (let i = 1; i <= 6; i++) {
        if (isDataIndexVisible(i) && ctx.selectedColumns.value.includes('data' + i)) {
          activeLegendData.push(ctx.chartConfig.value.data_labels[i - 1])
        }
      }
      if (isVoltChecked) activeLegendData.push(ctx.chartConfig.value.voltage_label)
      if (isCurrChecked) activeLegendData.push(ctx.chartConfig.value.current_label)

      let rightAxisTitle = ''
      if (isVoltChecked && isCurrChecked) {
        rightAxisTitle = `${ctx.chartConfig.value.voltage_label} / ${ctx.chartConfig.value.current_label}`
      } else if (isVoltChecked) {
        rightAxisTitle = ctx.chartConfig.value.voltage_label
      } else if (isCurrChecked) {
        rightAxisTitle = ctx.chartConfig.value.current_label
      }

      const activeSeries: any[] = []
      for (let i = 1; i <= 6; i++) {
        if (isDataIndexVisible(i) && ctx.selectedColumns.value.includes('data' + i)) {
          activeSeries.push({
            name: ctx.chartConfig.value.data_labels[i - 1],
            type: 'line',
            yAxisIndex: 0,
            smooth: false,
            showSymbol: true,
            symbol: 'emptyCircle',
            symbolSize: 6,
            itemStyle: { borderWidth: 2 },
            lineStyle: { width: 2 },
            data: run[`t${i}`] || []
          })
        }
      }

      if (isVoltChecked) {
        activeSeries.push({
          name: ctx.chartConfig.value.voltage_label,
          type: 'line',
          yAxisIndex: 1,
          smooth: false,
          showSymbol: true,
          symbol: 'emptyCircle',
          symbolSize: 6,
          itemStyle: { borderWidth: 2 },
          lineStyle: { width: 2 },
          data: run.voltages || []
        })
      }

      if (isCurrChecked) {
        activeSeries.push({
          name: ctx.chartConfig.value.current_label,
          type: 'line',
          yAxisIndex: 1,
          smooth: false,
          showSymbol: true,
          symbol: 'emptyCircle',
          symbolSize: 6,
          itemStyle: { borderWidth: 2 },
          lineStyle: { width: 2 },
          data: run.currents || []
        })
      }

      const showTime = ctx.selectedColumns.value.includes('time')
      const showElapsed = ctx.selectedColumns.value.includes('elapsed')
      const showXAxisTicks = showTime || showElapsed

      const xAxisTitle = ctx.chartConfig.value.xaxis_label || 'Time'

      chart.setOption({
        ...getBaseChartOption(isDark),
        backgroundColor: 'transparent',
        color: NATURE_PALETTE,
        legend: {
          show: true,
          type: 'scroll',
          top: 0,
          data: activeLegendData,
          icon: 'circle',
          itemWidth: 8,
          itemHeight: 8,
          textStyle: { color: textColor, fontFamily: 'monospace' }
        },
        tooltip: {
          trigger: 'axis',
          axisPointer: { type: 'cross' },
          formatter: function (params: any) {
            if (!params || params.length === 0) return ''
            const idx = params[0].dataIndex
            const timeVal = run.timeline && run.timeline[idx]
            const lines: string[] = []
            if (timeVal) lines.push(timeVal)
            params.forEach((p: any) => {
              if (p.seriesName != null && p.value != null && p.value !== '') {
                lines.push(`${p.marker}${p.seriesName}: ${p.value}`)
              }
            })
            return lines.join('<br/>')
          }
        },

        xAxis: {
          type: 'category',
          data: (run.tableData || []).map((r: any) => r.elapsed),
          name: xAxisTitle,
          nameLocation: 'end',
          nameGap: 50,
          nameTextStyle: {
            align: 'center',
            verticalAlign: 'top',
            lineHeight: 16,
            color: textColor,
            fontFamily: 'monospace',
            padding: [10, 0, 0, 0]
          },
          axisLine: { show: false },
          axisTick: {
            show: showXAxisTicks,
            alignWithLabel: true,
            inside: false,
            length: 6,
            lineStyle: { color: borderColor, width: 1.5 }
          },
          minorTick: {
            show: showXAxisTicks,
            splitNumber: 2,
            length: 3,
            lineStyle: { color: borderColor, width: 1 }
          },
          axisLabel: {
            show: showXAxisTicks,
            color: textColor,
            fontFamily: 'monospace',
            lineHeight: 18,
            formatter: function (value: any, index: number) {

              const rowData = run.tableData && run.tableData[index]
              const timeVal = run.timeline && run.timeline[index]
              let formattedElap = rowData ? rowData.formattedElapsed : formatElapsed(value)

              const rows = run.tableData || []
              const interval = rows.length > 1 ? ((rows[1].elapsed || 0) - (rows[0].elapsed || 0)) : 0
              if (interval > 0 && interval % 60 === 0 && rowData && Math.round(rowData.elapsed || 0) === 0) {
                formattedElap = '0 m'
              }

              if (showTime && showElapsed) return `${timeVal}\n(${formattedElap})`
              if (showTime && !showElapsed) return `${timeVal}`
              if (!showTime && showElapsed) return formattedElap
              return ''
            }
          }
        },

        yAxis: [
          {
            type: 'value',
            name: hasAnyDataChecked ? ctx.chartConfig.value.left_yaxis_label : '',
            position: 'left',
            nameLocation: 'end',
            nameRotate: 0,
            nameGap: 15,
            nameTextStyle: {
              align: 'center',
              color: textColor,
              fontFamily: 'monospace'
            },
            scale: true,
            boundaryGap: [0, '15%'],
            splitNumber: 5,

            axisLine: { show: false },
            axisTick: { show: hasAnyDataChecked, inside: false, length: 6, lineStyle: { color: borderColor, width: 1.5 } },
            minorTick: { show: hasAnyDataChecked, splitNumber: 2, length: 3, lineStyle: { color: borderColor, width: 1 } },
            axisLabel: { show: hasAnyDataChecked, color: textColor, fontFamily: 'monospace' },

            splitLine: {
              show: hasAnyDataChecked || !hasRightData,
              showMinLine: false,
              showMaxLine: false,
              lineStyle: { type: 'solid', color: splitColor, width: 1 }
            }
          },
          {
            type: 'value',
            name: hasRightData ? rightAxisTitle : '',
            position: 'right',
            show: true,
            nameLocation: 'middle',
            nameRotate: 90,
            nameGap: 35,
            nameTextStyle: {
              fontSize: 12,
              color: textColor,
              fontFamily: 'monospace',
              align: 'center'
            },
            scale: true,
            boundaryGap: [0, '15%'],
            splitNumber: 5,

            axisLine: { show: false },
            axisTick: { show: hasRightData, inside: false, length: 6, lineStyle: { color: borderColor, width: 1.5 } },
            minorTick: { show: hasRightData, splitNumber: 2, length: 3, lineStyle: { color: borderColor, width: 1 } },
            axisLabel: { show: hasRightData, color: textColor, fontFamily: 'monospace' },

            splitLine: {
              show: !hasAnyDataChecked && hasRightData,
              lineStyle: { type: 'solid', color: splitColor, width: 1 }
            }
          }
        ],
        series: activeSeries
      }, true)
      renderedVersions[run.run_id] = version
    })
  }

  const renderChartWithData = (ctx: ChartingContext) => {
    renderAllCharts(ctx)
  }

  const handleSaveImage = (ctx: ChartingContext) => {
    const runs = ctx.experimentRuns.value
    if (!runs || runs.length === 0) {
      ElMessage.warning("No experimental data found to save")
      return
    }

    const planName = ctx.planList.value.find(p => p.id === ctx.currentPlanId.value)?.name || 'Experimental Data'
    let downloadCount = 0

    runs.forEach((run, index) => {
      const chartInstance = chartInstances[run.run_id]

      if (!chartInstance) {
        console.warn(`Chart instance for batch [${run.run_id}] is not rendered yet, export skipped`)
        return
      }

      const imgUrl = chartInstance.getDataURL({
        type: 'png',
        pixelRatio: 2,
        backgroundColor: '#fff'
      })

      setTimeout(() => {
        const downloadLink = document.createElement('a')
        downloadLink.href = imgUrl

        const batchLabel = `Batch_${index + 1}`
        const batchStamp = run.run_id
        downloadLink.download = `${planName}_${batchLabel}_(${batchStamp}).png`

        document.body.appendChild(downloadLink)
        downloadLink.click()
        document.body.removeChild(downloadLink)
      }, index * 150)

      downloadCount++
    })

    if (downloadCount > 0) {
      ElMessage.success(`Exporting ${downloadCount} batch charts...`)
    } else {
      ElMessage.error("No rendered charts found, export failed")
    }
  }

  return {
    chartInstances,
    chartBodyRef,
    renderAllCharts,
    renderChartWithData,
    resizeAllCharts,
    scheduleChartResize,
    disposeAllCharts,
    scrollToLatestChart,
    handleSaveImage,
    setupChartResize,
    teardownChartResize
  }
}
