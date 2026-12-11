<template>
  <header class="drawer-heading">
    <div>
      <h2>{{ title }}</h2>
      <p>{{ description }}</p>
    </div>
    <div class="actions">
      <button type="button" :disabled="busy" :aria-label="'Refresh ' + title" title="Refresh" @click="$emit('refresh')"><Refresh /></button>
      <button type="button" :aria-label="'Close ' + title" title="Close" @click="$emit('close')"><Close /></button>
    </div>
  </header>
</template>

<script setup lang="ts">
import { Close, Refresh } from '@element-plus/icons-vue'
defineProps({ title: String, description: String, busy: Boolean })
defineEmits(['refresh', 'close'])
</script>

<style scoped>
.drawer-heading { display: flex; align-items: center; justify-content: space-between; flex: none; gap: 12px; padding: 14px 18px; border-bottom: 1px solid var(--el-border-color-lighter); }
h2 { margin: 0; font-size: 17px; line-height: 22px; font-weight: 600; color: var(--el-text-color-primary); }
p { margin: 3px 0 0; font-size: 12px; line-height: 16px; color: var(--el-text-color-regular); }
.actions { display: flex; flex: none; gap: 4px; }
button { display: grid; place-items: center; width: 32px; height: 32px; border: 0; border-radius: 6px; color: var(--el-text-color-regular); background: transparent; cursor: pointer; }
button:enabled:is(:hover, :focus-visible) { color: var(--el-text-color-primary); background: var(--el-fill-color-light); }
button:disabled { opacity: .45; cursor: default; }
svg { width: 16px; height: 16px; }
</style>
