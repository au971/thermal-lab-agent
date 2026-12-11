<template>
  <!-- Video capture controller card (third position) -->
  <el-card class="box-card" shadow="never" :body-style="{ paddingBottom: '10px' }">
    <template #header>
      <div class="card-header">
        <span class="icon-label"><LabIcon name="Camera" :size="18" />Video Controller</span>
      </div>
    </template>

    <div class="setting-item">
      <!-- Top: multi-select dropdown and settings button -->
      <div style="display: flex; gap: 8px; align-items: center; width: 100%; margin-bottom: 16px;">
        <el-select
          :model-value="selectedCamera"
          @update:model-value="emit('update:selectedCamera', $event)"
          multiple
          collapse-tags
          collapse-tags-tooltip
          size="small"
          style="flex: 1; width: 100%;"
          placeholder="Select Camera(s)"
          @change="emit('camera-change', $event)"
        >
          <el-option label="All (Grid)" value="all" />
          <el-option
            v-for="cam in cameraConfigs"
            :key="cam.id"
            :label="cam.name"
            :value="cam.id"
          />
        </el-select>

        <el-button
          size="small"
          @click="emit('open-cam-settings')"
          style="width: 32px; padding: 0; display: flex; align-items: center; justify-content: center; flex-shrink: 0;"
        >
          <LabIcon name="Setting" :size="14" color="#909399" />
        </el-button>
      </div>

      <!-- 6 camera toggle buttons -->
      <div class="cam-toggles-grid">
        <div v-for="cam in cameraConfigs" :key="cam.id" class="cam-toggle-col">
          <el-switch
            :model-value="runStream[cam.id]"
            size="small"
            class="rect-mini-switch"
            @change="(val: any) => emit('toggle-single-stream', cam.id, val)"
          />
          <span class="cam-label-text">{{ cam.name }}</span>
        </div>
      </div>
    </div>
  </el-card>
</template>

<script setup lang="ts">
import type { PropType } from 'vue'
import type { Row } from '../types/ui'
import LabIcon from './LabIcon.vue'

// Camera selection and per-camera stream switches.
// Part of SidebarPanel; it receives the sidebar's props and events through $attrs.
defineOptions({ inheritAttrs: false })

const props = defineProps({
  selectedCamera: { type: Array as PropType<Row[]>, required: true },
  cameraConfigs: { type: Array as PropType<Row[]>, required: true },
  runStream: { type: Object as PropType<Row>, required: true }
})
const emit = defineEmits([
  'update:selectedCamera',
  'camera-change',
  'open-cam-settings',
  'toggle-single-stream'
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
.cam-toggles-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 16px 8px;
  width: 100%;
  margin-top: 6px;
  padding: 4px 0;
  box-sizing: border-box;
}
.cam-toggle-col {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
}
.rect-mini-switch {
  height: 20px !important;
}
.rect-mini-switch :deep(.el-switch__core) {
  border-radius: 4px !important;
  min-width: 36px !important;
  height: 20px !important;
  border: 1px solid var(--el-border-color-darker, #dcdfe6);
}
.rect-mini-switch :deep(.el-switch__core .el-switch__action) {
  border-radius: 3px !important;
  width: 16px !important;
  height: 16px !important;
  left: 1px !important;
}
.rect-mini-switch.is-checked :deep(.el-switch__core .el-switch__action) {
  left: calc(100% - 17px) !important;
}
.cam-label-text {
  font-size: 11px;
  color: #606266;
  font-weight: 500;
  margin-top: 6px;
  line-height: 1;
  text-align: center;
  user-select: none;
  white-space: nowrap;
}
html.light .box-card { background-color: #ffffff; border: 1px solid #e4e7ed; color: #1c1c1c; }
html.dark .box-card { background-color: #1a1a1a; border: 1px solid #282828; color: #ffffff; }
html.dark .card-header { color: #e5e7eb; }
</style>
