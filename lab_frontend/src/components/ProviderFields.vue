<template>
  <el-form label-width="110px" size="small">
    <div v-for="(p, idx) in providers" :key="p.id || idx" style="margin-bottom: 14px; border-bottom: 1px solid var(--el-border-color-lighter); padding-bottom: 10px;">
      <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px;">
        <span style="font-weight: bold; color: var(--el-color-primary); overflow-wrap: anywhere;">{{ titles[idx] }}</span>
        <el-button size="small" type="danger" text @click="$emit('remove', idx)">Delete</el-button>
      </div>
      <el-form-item label="Base URL">
        <el-input v-model="p.baseUrl" placeholder="http://localhost:11434/v1" />
      </el-form-item>
      <el-form-item label="Protocol">
        <el-select v-model="p.api" style="width: 100%;">
          <el-option label="OpenAI-compatible" value="openai" />
          <el-option label="Anthropic Messages" value="anthropic" />
        </el-select>
      </el-form-item>
      <el-form-item label="API Key" @focusin="focusedKey = p.id" @focusout="focusedKey = null">
        <el-input v-model="p.apiKey" type="password"
          :placeholder="p.hasApiKey && !keyHints[idx].changed ? '••••••••' : 'API key'"
          :aria-describedby="keyHints[idx].text ? hintPrefix + idx : undefined" />
        <span v-if="keyHints[idx].text" :id="hintPrefix + idx" class="key-hint">{{ keyHints[idx].text }}</span>
      </el-form-item>
    </div>
    <el-button size="small" @click="$emit('add')" style="width: 100%;">+ Add Provider</el-button>
  </el-form>
</template>

<script setup lang="ts">
import type { PropType } from 'vue'
import type { Row } from '../types/ui'
import { computed, ref, useId } from 'vue'
import { providerTitles, type ChatProvider } from '../utils/chatProviders'

const props = defineProps({ providers: { type: Array as PropType<Row[]>, required: true } })
const titles = computed(() => providerTitles(props.providers as ChatProvider[]))
const focusedKey = ref<string | null>(null)
const hintPrefix = useId() + '-key-hint-'

// Lab OS compares the scheme and literal authority, including an explicit default port.
function keyOrigin(value: any) {
  const match = value?.trim().match(/^(https?):\/\/([^/?#]+)/i)
  return match ? match[1].toLowerCase() + '://' + match[2] : null
}

const keyHints = computed(() => props.providers.map(p => {
  const current = keyOrigin(p.baseUrl)
  const changed = !!(p.hasApiKey && p.savedBaseUrl && current && current !== keyOrigin(p.savedBaseUrl))
  let text = ''
  if (p.hasApiKey && !p.apiKey) {
    if (changed) text = 'Enter a new API key if this endpoint requires one.'
    else if (focusedKey.value === p.id && (!p.savedBaseUrl || current)) text = 'Leave blank to keep the saved key.'
  }
  return { changed, text }
}))
defineEmits(['add', 'remove'])
</script>

<style scoped>
.key-hint {
  margin-top: 4px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
  line-height: 1.5;
}
</style>
