<template>
  <section class="chat-prompt" :aria-label="title">
    <h3 class="chat-prompt-title">{{ title }}</h3>
    <div class="chat-prompt-body"><slot /></div>
    <div class="chat-prompt-actions"><slot name="actions" /></div>
  </section>
</template>

<script setup lang="ts">
defineProps<{ title: string }>()
</script>

<style scoped>
.chat-prompt {
  padding: 10px 12px;
  border: 1px solid var(--el-border-color);
  border-radius: 8px;
  background: var(--el-bg-color-overlay);
  color: var(--el-text-color-primary);
  font-size: 13px;
  overflow-wrap: anywhere;
}

.chat-prompt-title {
  margin: 0 0 8px;
  font-size: inherit;
  font-weight: 600;
}

.chat-prompt-body {
  max-height: min(32vh, 240px);
  overflow-y: auto;
  scrollbar-width: thin;
}

.chat-prompt-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 10px;
}

.chat-prompt-actions :slotted(button) { margin-left: 0; }
</style>
