<template>

  <div class="chart-window">
    <div ref="chartBodyRef" class="chart-body">
      <!-- Chart view -->
      <div v-show="viewMode === 'chart'" class="charts-scroll-container">
        <div
          v-for="(run, index) in experimentRuns"
          :key="run.run_id"
          class="run-chart-wrapper"
          style="margin-bottom: 20px; background: var(--el-bg-color-overlay); border-radius: 8px; padding: 10px; border: 1px solid var(--el-border-color-light);"
        >
          <!-- Card top title bar (left title + center absolutely-centered live config params + right button group) -->
          <div class="run-header" style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; position: relative;">

            <!-- Left title -->
            <div class="run-title" style="font-size: 12px; color: #888;">
              Batch {{ index + 1 }} ({{ run.run_id }})
            </div>

            <!-- center: run params -->
            <div class="run-config-info" style="position: absolute; left: 50%; transform: translateX(-50%); font-size: 12px; color: #888; white-space: nowrap;">
              {{ formatBatchConfig(run) }}
            </div>

            <!-- Right action button group -->
            <div class="run-actions" style="display: flex; gap: 8px; align-items: center;">
              <!-- Download button -->
              <el-tooltip content="Download current batch ZIP package" placement="top" :show-after="300">
                <el-button
                  link
                  class="action-btn download-btn"
                  @click="$emit('download-batch', run.run_id)"
                >
                  <el-icon><Download /></el-icon>
                </el-button>
              </el-tooltip>

              <!-- Delete button -->
              <el-tooltip content="Delete this batch and local data" placement="top" :show-after="300">
                <el-button
                  link
                  class="action-btn delete-btn"
                  @click="$emit('delete-batch', run.run_id, index)"
                >
                  <el-icon><Close /></el-icon>
                </el-button>
              </el-tooltip>
            </div>
          </div>

          <!-- ECharts chart container -->
          <div :id="'chart-' + run.run_id" style="width: 100%; height: 320px;"></div>
        </div>

        <el-empty v-if="experimentRuns.length === 0" description="No measurement data. Click 'Start' to begin." />
      </div>

      <!-- Table view -->
      <div v-if="viewMode === 'table'" class="tables-scroll-container">
        <!-- Case A: show Tabs normally when data exists -->
        <el-tabs
          v-if="experimentRuns.length > 0"
          :model-value="activeTableTab"
          @update:model-value="$emit('update:activeTableTab', $event)"
          class="custom-tabs"
          style="width: 100%; display: flex; flex-direction: column;"
        >
          <el-tab-pane
            v-for="(run, index) in experimentRuns"
            :key="run.run_id"
            :label="`Batch ${index + 1} (${run.run_id})`"
            :name="run.run_id"
          >
            <!-- table column config -->
            <el-table
              :data="run.tableData"
              size="small"
              border
              stripe
              height="calc(100vh - 350px)"
              style="width: 100%;">
              <!-- Time and relative time columns -->
              <el-table-column v-if="selectedColumns.includes('time')" prop="time" label="Time" width="100" />
              <el-table-column v-if="selectedColumns.includes('elapsed')" label="Elapsed" min-width="110">
                <template #default="scope">
                  {{ scope.row.formattedElapsed || formatElapsed(scope.row.elapsed) }}
                </template>
              </el-table-column>

              <!-- Dynamically read custom names for 6 channels -->
              <template v-for="i in 6" :key="i">
                <el-table-column
                  v-if="isDataIndexVisible(i) && selectedColumns.includes('data' + i)"
                  :prop="'t' + i"
                  :label="chartConfig.data_labels[i - 1]"
                  min-width="110">
                  <template #default="scope">
                    <span style="font-family: monospace; font-weight: 500;">
                      {{ Number(scope.row['t' + i] || 0).toFixed(2) }}
                    </span>
                  </template>
                </el-table-column>
              </template>

              <!-- Dynamically read custom voltage and current names -->
              <el-table-column
                v-if="selectedColumns.includes('voltage')"
                prop="voltage"
                :label="chartConfig.voltage_label"
                min-width="100" />

              <el-table-column
                v-if="selectedColumns.includes('current')"
                prop="current"
                :label="chartConfig.current_label"
                min-width="100" />
            </el-table>
          </el-tab-pane>
        </el-tabs>

        <!-- Case B: show empty state when there is no data -->
        <el-empty v-else description="No measurement data. Click 'Start' to begin." />
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import type { PropType } from 'vue'
import type { Row, Callback } from '../types/ui'
import { isDataIndexVisible } from '../composables/cameraList'
import { ref } from 'vue'
import { Download, Close } from '@element-plus/icons-vue'
import { formatElapsed } from '../utils/time'

defineProps({
  experimentRuns: { type: Array as PropType<Row[]>, required: true },
  chartConfig: { type: Object as PropType<Row>, required: true },
  selectedColumns: { type: Array as PropType<string[]>, required: true },
  viewMode: { type: String, required: true },
  activeTableTab: { type: String, required: true },
  formatBatchConfig: { type: Function as PropType<Callback>, required: true }
})

defineEmits(['download-batch', 'delete-batch', 'update:activeTableTab'])

const chartBodyRef = ref<HTMLElement | null>(null)
defineExpose({ chartBodyRef })
</script>

<style scoped>

.chart-window {
  display: flex;
  flex: 60 1 0%;
  min-height: 0;
  min-width: 0;
  overflow: hidden;
}

.chart-body {
  flex: 1;
  min-width: 0;
  padding: 6px;
  overflow: auto;
}

.run-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}

.action-btn {
  width: 24px !important;
  height: 24px !important;
  padding: 0 !important;
  border-radius: 4px !important;
  color: var(--el-text-color-placeholder, #a8abb2) !important;
  background-color: transparent !important;
  transition: all 0.2s cubic-bezier(0.645, 0.045, 0.355, 1) !important;
}

.download-btn:hover {
  color: var(--el-color-primary, #409eff) !important;
  background-color: var(--el-color-primary-light-9, #ecf5ff) !important;
}

.delete-btn:hover {
  color: var(--el-color-danger, #f56c6c) !important;
  background-color: var(--el-color-danger-light-9, #fef0f0) !important;
}

.action-btn:active {
  transform: scale(0.92);
}

.chart-body::-webkit-scrollbar {
  width: 8px;
  height: 8px;
  background: transparent;
}

.chart-body::-webkit-scrollbar-thumb {
  background: rgba(0, 0, 0, 0.08);
  border-radius: 10px;
  transition: background 0.3s ease;
}

.chart-body:hover::-webkit-scrollbar-thumb,
.chart-body::-webkit-scrollbar-thumb:hover {
  background: rgba(0, 0, 0, 0.2);
}

html.light .chart-window { background: #ffffff; border: 1px solid #e4e7ed; border-radius: 2px; }

html.light .chart-body::-webkit-scrollbar-thumb {
  background: rgba(0, 0, 0, 0.15);
}

html.light .chart-body:hover::-webkit-scrollbar-thumb,
html.light .chart-body::-webkit-scrollbar-thumb:hover {
  background: rgba(0, 0, 0, 0.3);
}

html.dark .chart-window { background: #161616; border: 1px solid #282828; border-radius: 2px; }

html.dark .chart-body::-webkit-scrollbar-thumb {
  background: rgba(255, 255, 255, 0.12);
}
html.dark .chart-body:hover::-webkit-scrollbar-thumb,
html.dark .chart-body::-webkit-scrollbar-thumb:hover {
  background: rgba(255, 255, 255, 0.3);
}
</style>
