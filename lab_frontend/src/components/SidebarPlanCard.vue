<template>
  <!-- Experiment plan card (second position) -->
  <el-card class="box-card" shadow="never" :body-style="{ paddingBottom: '10px' }">
    <template #header><div class="card-header"><span class="icon-label"><LabIcon name="Plan" :size="18" />Project Planner</span></div></template>
    <div class="setting-item">
      <div style="display: flex; gap: 8px; align-items: center; width: 100%;">
        <el-select
          :model-value="currentPlanId"
          @update:model-value="emit('update:currentPlanId', $event)"
          @change="emit('switch-plan', $event)"
          size="small"
          placeholder="Select a plan"
          style="width: 100%;"
        >
          <!-- 1. Selected-state prefix: breathing dot on the left of the input box -->
          <template #prefix>
            <span v-if="isPlanRunning(currentPlanId)" class="running-dot-mini"></span>
          </template>

          <el-option
            v-for="item in planList"
            :key="item.id"
            :label="item.name"
            :value="item.id"
          >
            <div class="plan-option-row">
              <!-- Container that always occupies the same width to keep alignment -->
              <span class="dot-placeholder">
                <span v-if="isPlanRunning(item.id)" class="running-dot-option"></span>
              </span>
              <span class="plan-name-text">{{ item.name }}</span>
            </div>
          </el-option>
        </el-select>

        <!-- Menu dropdown items -->
        <el-dropdown trigger="click" @command="emit('plan-command', $event)">
          <el-button size="small" style="width: 32px; padding: 0; display: flex; align-items: center; justify-content: center; flex-shrink: 0;">
            <LabIcon name="More" :size="18" />
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="rename"><LabIcon name="Edit" :size="14" gap="8" />Rename Plan</el-dropdown-item>
              <el-dropdown-item command="customChart"><LabIcon name="ChartLine" :size="14" gap="8" />Custom Chart</el-dropdown-item>
              <el-dropdown-item command="export"><LabIcon name="FolderDownload" :size="14" gap="8" />Export Project</el-dropdown-item>
              <el-dropdown-item command="delete" divided style="color: #F56C6C;"><LabIcon name="Delete" :size="14" gap="8" />Delete Plan</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>

      <el-button size="middle" type="primary" plain style="width: 100%; margin-top: 20px;" @click="emit('create-plan')">
        <LabIcon name="Plus" :size="14" gap="8" />New Plan
      </el-button>
    </div>
  </el-card>
</template>

<script setup lang="ts">
import type { PropType } from 'vue'
import type { Row, Callback } from '../types/ui'
import LabIcon from './LabIcon.vue'

// Experiment plan picker and plan actions.
// Part of SidebarPanel; it receives the sidebar's props and events through $attrs.
defineOptions({ inheritAttrs: false })

const props = defineProps({
  planList: { type: Array as PropType<Row[]>, required: true },
  currentPlanId: { type: [String, Number], default: '' },
  isPlanRunning: { type: Function as PropType<Callback>, required: true }
})
const emit = defineEmits([
  'update:currentPlanId',
  'switch-plan',
  'plan-command',
  'create-plan'
])
</script>

<style scoped>
.icon-label {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.box-card {
  margin-bottom: 10px;
  border-radius: 2px;
}
.card-header {
  font-size: 14px !important;
  display: flex;
  align-items: center;
  margin-top: 5px !important;
  margin-bottom: 5px !important;
  font-weight: 500;
  color: #3d4a5c;
  letter-spacing: 0.5px;
  line-height: 1.2;
}
.setting-item {
  display: flex;
  flex-direction: column;
  margin-bottom: 12px;
}
.plan-option-row {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
}
.dot-placeholder {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 7px;
  height: 7px;
  flex-shrink: 0;
}
.plan-name-text {
  font-size: 13px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.running-dot-mini,
.running-dot-option {
  display: inline-block;
  width: 7px;
  height: 7px;
  flex-shrink: 0;
  border-radius: 50%;
  background-color: #67c23a;
  box-shadow: 0 0 6px #67c23a;
  animation: pulse-green 1.5s infinite ease-in-out;
}
.running-dot-mini {
  margin-right: 2px;
}
html.light .box-card { background-color: #ffffff; border: 1px solid #e4e7ed; color: #1c1c1c; }
html.dark .box-card { background-color: #1a1a1a; border: 1px solid #282828; color: #ffffff; }
html.dark .card-header { color: #e5e7eb; }
@keyframes pulse-green {
  0% {
    transform: scale(0.9);
    opacity: 0.6;
    box-shadow: 0 0 0 0 rgba(103, 194, 58, 0.7);
  }
  70% {
    transform: scale(1.1);
    opacity: 1;
    box-shadow: 0 0 0 4px rgba(103, 194, 58, 0);
  }
  100% {
    transform: scale(0.9);
    opacity: 0.6;
    box-shadow: 0 0 0 0 rgba(103, 194, 58, 0);
  }
}
</style>
