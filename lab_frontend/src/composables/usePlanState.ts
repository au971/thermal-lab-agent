import { ref, nextTick, type Ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import * as backendApi from '../api/backend'

export interface PlanStateContext {

  selectedColumns: Ref<string[]>
  chartConfig: Ref<any>
  experimentRuns: Ref<any[]>
  activeTableTab: Ref<string>

  loadExperimentDefaults: (planId: string) => Promise<void>
  processRunsData: (runs: any[]) => any[]

  disposeAllCharts: () => void
  renderAllCharts: (ctx: any) => void

  chartContext: any
}

export function usePlanState() {

  const planList = ref<any[]>([])
  const currentPlanId = ref('')

  let ctx: PlanStateContext | null = null
  const setPlanContext = (c: PlanStateContext) => { ctx = c }

  const fetchPlans = async () => {
    try {
      const res = await backendApi.getPlans()
      const data = res.data
      planList.value = data.plans

      const stillExists = planList.value.some(p => String(p.id) === String(currentPlanId.value))
      if (!currentPlanId.value || !stillExists) {
        if (planList.value.length > 0) {
          await switchPlan(planList.value[0].id)
        } else {
          currentPlanId.value = ''
        }
      }
    } catch (e) {
      console.error("Failed to load the global plan:", e)
    }
  }

  const switchPlan = async (planId: string) => {
    if (!planId) return
    const safePlanId = String(planId)
    currentPlanId.value = safePlanId

    try {
      const savedCols = localStorage.getItem(`lab_os_columns_${safePlanId}`)
      ctx!.selectedColumns.value = savedCols ? JSON.parse(savedCols) : ['elapsed', 'data1', 'data2', 'data3', 'data4', 'data5', 'data6', 'voltage', 'current']
    } catch (e) {
      ctx!.selectedColumns.value = ['elapsed', 'data1', 'data2', 'data3', 'data4', 'data5', 'data6', 'voltage', 'current']
    }

    await ctx!.loadExperimentDefaults(safePlanId)

    try {
      const response = await backendApi.getPlanData(safePlanId)
      const data = response.data

      if (data.chart_config && Object.keys(data.chart_config).length > 0) {
        ctx!.chartConfig.value = Object.assign({}, ctx!.chartConfig.value, data.chart_config)
      } else {

        ctx!.chartConfig.value = {
          data_labels: ['Cam 1', 'Cam 2', 'Cam 3', 'Cam 4', 'Cam 5', 'Cam 6'],
          voltage_label: 'Voltage (V)',
          current_label: 'Current (A)',
          left_yaxis_label: 'Temp (°C)',
          elapsed_mode: 'independent',
          xaxis_label: 'Time'
        }
      }

      const runs = data.runs || []
      ctx!.experimentRuns.value = ctx!.processRunsData(runs)
      ctx!.activeTableTab.value = ctx!.experimentRuns.value.length > 0 ? ctx!.experimentRuns.value[ctx!.experimentRuns.value.length - 1].run_id : ''

      ctx!.disposeAllCharts()

      await nextTick()
      ctx!.renderAllCharts(ctx!.chartContext)
    } catch (error) {
      console.error(`[ECharts Debug] switchPlan error:`, error)
    }
  }

  const createPlan = async () => {
    let maxIndex = 0
    planList.value.forEach(p => {
      const match = p.name.match(/^New Plan_(\d+)$/)
      if (match) {
        const num = parseInt(match[1])
        if (num > maxIndex) maxIndex = num
      }
    })
    const defaultNextName = `New Plan_${maxIndex + 1}`

    try {
      const { value: customName } = await ElMessageBox.prompt('Please enter a name for the new plan', 'Create Plan', {
        confirmButtonText: 'Confirm',
        cancelButtonText: 'Cancel',
        inputValue: defaultNextName,
        inputValidator: (val) => {
          if (!val || val.trim() === '') {
            return 'The plan name cannot be empty'
          }
          const isDuplicate = planList.value.some(p => p.name === val.trim())
          if (isDuplicate) {
            return 'Plan name already exists. Please try another'
          }
          return true
        }
      })

      const targetName = customName.trim()

      if (planList.value.some(p => p.name === targetName)) {
        ElMessage.error(`Failed to create: The name “${targetName}” already exists!`)
        return
      }

      const response = await backendApi.createPlan({ name: targetName })
      const data = response.data
      if (data.status === 'success') {
        ElMessage.success(`Successfully created: ${data.name}`)
        await fetchPlans()
        try {
          await switchPlan(data.id)
        } catch (switchErr) {
          console.error("Plan created successfully, but auto-switch failed:", switchErr)
        }
      }
    } catch (action) {
      if (action !== 'cancel') {
        ElMessage.error("Failed to connect to the backend. Please check if main.py is running")
      }
    }
  }

  const renamePlan = async () => {
    if (!currentPlanId.value) return
    ElMessageBox.prompt('Please enter a new plan name', 'Rename plan', {
      confirmButtonText: 'Confirm',
      cancelButtonText: 'Cancel',
      inputValue: planList.value.find(p => p.id === currentPlanId.value)?.name || '',
      inputValidator: (val) => {
        if (!val || val.trim() === '') {
          return 'Plan name cannot be empty'
        }
        const isDuplicate = planList.value.some(p => p.id !== currentPlanId.value && p.name === val.trim())
        if (isDuplicate) {
          return 'Plan name already exists. Please try another'
        }
        return true
      }
    }).then(async ({ value }) => {
      if (!value.trim()) return
      await backendApi.renamePlan(currentPlanId.value, value.trim())
      const plan = planList.value.find(p => p.id === currentPlanId.value)
      if (plan) plan.name = value.trim()
      ElMessage.success('Rename successful')
    }).catch(() => {})
  }

  const deletePlan = async () => {
    if (!currentPlanId.value) return
    ElMessageBox.confirm('Delete this plan and related temperature history?', 'Warning', {
      type: 'warning', confirmButtonText: 'Confirm', cancelButtonText: 'Cancel', confirmButtonClass: 'el-button--danger'
    }).then(async () => {
      await backendApi.deletePlan(currentPlanId.value)

      const deletedIndex = planList.value.findIndex(p => p.id === currentPlanId.value)
      planList.value = planList.value.filter(p => p.id !== currentPlanId.value)

      if (planList.value.length > 0) {
        const nextActive = planList.value[deletedIndex] || planList.value[deletedIndex - 1]
        await switchPlan(nextActive.id)
      } else {
        currentPlanId.value = ''
      }
      ElMessage.success('Delete successful')
    }).catch(() => {})
  }

  return {
    planList,
    currentPlanId,
    setPlanContext,
    fetchPlans,
    switchPlan,
    createPlan,
    renamePlan,
    deletePlan
  }
}
