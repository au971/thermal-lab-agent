<template>
  <component
    :is="iconComp"
    v-if="iconComp"
    class="lab-icon"
    :size="size"
    theme="filled"
    :fill="fillColor"
    :spin="spin"
    :style="gapStyle"
  />
</template>

<script setup lang="ts">
import { computed } from 'vue'
import {
  Left,
  Right,
  Down,
  More,
  Plus,
  Download,
  EnergySocket,
  ChartRing,
  Plan,
  Camera,
  Server,
  Setting,
  Remind,
  Caution,
  Edit,
  ChartLine,
  FolderDownload,
  Delete,
  SunOne,
  Moon,
  Contrast
} from '@icon-park/vue-next'
import type { Icon } from "@icon-park/vue-next/lib/runtime"

const props = defineProps({
  name: { type: String, required: true },
  size: { type: [Number, String], default: 16 },

  color: { type: String, default: undefined },
  spin: { type: Boolean, default: false },

  gap: { type: [Number, String], default: undefined }
})

const ICONS: Record<string, Icon> = {
  Left, Right, Down, More, Plus, Download,
  EnergySocket, ChartRing, Plan, Camera,
  Server, Setting,
  Remind, Caution,
  Edit, ChartLine, FolderDownload, Delete,
  SunOne, Moon, Contrast
}

const PRESETS: Record<string, string> = {

  EnergySocket:      '#FFA500',
  ChartRing:         '#F56C6C',
  Plan:              '#409EFF',
  Camera:            '#409EFF',
  Server:            '#409EFF',
  Remind:            '#E6A23C',

  Delete:            '#F56C6C',
  Caution:           '#909399'
}

const fillColor = computed(() => props.color || PRESETS[props.name] || 'currentColor')
const gapStyle = computed(() => (props.gap ? { marginRight: `${props.gap}px` } : undefined))
const iconComp = computed(() => ICONS[props.name] || null)
</script>

<style scoped>

.lab-icon {
  display: inline-block;
  line-height: 0;
  vertical-align: -0.125em;
}

</style>

<style>

html.dark .lab-icon svg [fill='#FFF'] {
  fill: #1a1a1a;
}
html.dark .lab-icon svg [stroke='#FFF'] {
  stroke: #1a1a1a;
}
</style>
