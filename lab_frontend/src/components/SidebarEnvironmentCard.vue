<template>
  <!-- environment config card -->
  <el-card class="box-card" shadow="never" :body-style="{ paddingBottom: '22px' }">
    <template #header>
      <div class="card-header">
        <span class="icon-label"><LabIcon name="Server" :size="18" />Server Configuration</span>
      </div>
    </template>

    <!-- VLM / temperature-OCR model -->
    <div>
      <div style="font-size: 12px; color: #606266; font-weight: 500; margin-bottom: 6px;">VLM Model</div>
      <div style="display: flex; gap: 8px; align-items: center; width: 100%;">
        <el-select
          :model-value="selectedVlmModel"
          :disabled="vlmSwitching"
          size="small"
          placeholder="No model selected"
          style="flex: 1;"
          @change="emit('vlm-model-change', $event)"
        >
          <el-option
            v-for="m in vlmModelList"
            :key="m.key"
            :label="m.label"
            :value="m.key"
          />
        </el-select>

        <!-- VLM provider (Lab OS) configuration -->
        <el-button
          size="small"
          @click="emit('open-vlm-settings')"
          aria-label="Configure VLM providers"
          title="Configure VLM providers"
          style="width: 32px; padding: 0; display: flex; align-items: center; justify-content: center; flex-shrink: 0;"
        >
          <LabIcon name="Setting" :size="14" color="#909399" />
        </el-button>
      </div>
    </div>

    <!-- Thin divider -->
    <el-divider style="margin: 16px 0;" />

    <!-- Email recipient selection -->
    <div>
      <div style="font-size: 12px; color: #606266; font-weight: 500; margin-bottom: 6px;">Email Recipients</div>
      <div style="display: flex; gap: 8px; align-items: center; width: 100%;">
        <el-select
          :model-value="selectedEmailRecipients"
          @update:model-value="emit('update:selectedEmailRecipients', $event)"
          size="small"
          multiple
          collapse-tags
          placeholder="Select recipients"
          style="flex: 1;"
          @change="emit('email-recipient-change')"
        >
          <el-option
            v-for="r in emailRecipients"
            :key="r.email"
            :label="r.name"
            :value="r.name"
          />
        </el-select>

        <el-button
          size="small"
          @click="emit('open-email-settings')"
          style="width: 32px; padding: 0; display: flex; align-items: center; justify-content: center; flex-shrink: 0;"
        >
          <LabIcon name="Setting" :size="14" color="#909399" />
        </el-button>
      </div>
    </div>
  </el-card>
</template>

<script setup lang="ts">
import type { PropType } from 'vue'
import type { Row } from '../types/ui'
import LabIcon from './LabIcon.vue'

// VLM model and email recipients.
// Part of SidebarPanel; it receives the sidebar's props and events through $attrs.
defineOptions({ inheritAttrs: false })

const props = defineProps({
  vlmModelList: { type: Array as PropType<Row[]>, required: true },
  selectedVlmModel: { type: String, default: '' },
  vlmSwitching: Boolean,
  emailRecipients: { type: Array as PropType<Row[]>, required: true },
  selectedEmailRecipients: { type: Array as PropType<Row[]>, required: true }
})
const emit = defineEmits([
  'vlm-model-change',
  'open-vlm-settings',
  'update:selectedEmailRecipients',
  'email-recipient-change',
  'open-email-settings'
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
html.light .box-card { background-color: #ffffff; border: 1px solid #e4e7ed; color: #1c1c1c; }
html.dark .box-card { background-color: #1a1a1a; border: 1px solid #282828; color: #ffffff; }
html.dark .card-header { color: #e5e7eb; }
</style>
