<template>
  <span class="action-icon" :style="{ width: size + 'px', height: size + 'px', marginRight: gap ? gap + 'px' : undefined }">
    <svg v-if="shapes[name]" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      stroke-width="2.25" stroke-linecap="round" stroke-linejoin="round" focusable="false">
      <path :d="shapes[name]" />
    </svg>
    <component v-else :is="icons[name]" :class="{ outlined: !nativeWeightIcons.includes(name) }" />
  </span>
</template>

<script setup lang="ts">
import {
  ArrowDown, Check, Clock, Close, Cpu, Delete, Document, Download, EditPen,
  MoreFilled, Paperclip, Promotion, Tickets,
} from '@element-plus/icons-vue'
import type { Component } from 'vue'

defineProps({
  name: { type: String, required: true },
  size: { type: Number, default: 16 },
  gap: { type: Number, default: 0 },
})

const icons: Record<string, Component> = { ArrowDown, Check, Clock, Close, Cpu, Delete, Document, Download, EditPen, MoreFilled, Paperclip, Promotion, Tickets }
const nativeWeightIcons = ['MoreFilled', 'Promotion', 'Paperclip']
const shapes: Record<string, string> = {
  Palm: 'M8 12V5.75a1.5 1.5 0 0 1 3 0V11 M11 8V3.75a1.5 1.5 0 0 1 3 0V11 M14 8V5a1.5 1.5 0 0 1 3 0v7 M17 9V7.5a1.5 1.5 0 0 1 3 0v6.75c0 4.5-2.5 7.25-6.75 7.25-2.75 0-4.5-1.25-6-3.25L3.5 13a1.6 1.6 0 0 1 2.5-2L8 13.5V12',
  Bolt: 'M14 2.5 4.5 13.5H11L10 21.5l9.5-12H13z',
  Compact: 'M3 3l6 6 M4 9h5V4 M21 21l-6-6 M15 20v-5h5',
}
</script>

<style scoped>
.action-icon { display: inline-flex; flex: none; vertical-align: middle; }
.action-icon :deep(svg) { width: 100%; height: 100%; }
/* Element Plus outlines are filled contours on a 1024-unit grid. */
.outlined :deep(path) { stroke: currentColor; stroke-width: 24; stroke-linejoin: round; }
</style>
