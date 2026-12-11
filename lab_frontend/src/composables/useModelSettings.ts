import { ElMessage } from 'element-plus'
import * as agentApi from '../api/agent'
import * as backendApi from '../api/backend'
import { computed, ref, type Ref } from 'vue'
import { newChatProvider, prepareChatProviders, type ChatProvider } from '../utils/chatProviders'

// Model and provider rows come from the agent and backend APIs as loose records.
type Row = Record<string, any>

export interface ModelSettingsContext {
  compactSession: () => Promise<unknown>
  piVersion: Ref<string>
  setApprovalMode: (mode: 'auto' | 'ask') => Promise<unknown>
}

// Agent model / provider and VLM settings dialogs, approval mode and compaction.
export function useModelSettings(ctx: ModelSettingsContext) {
  const {
    compactSession, piVersion, setApprovalMode
  } = ctx

  const showModelSettings = ref(false)
  const modelList = ref<Row[]>([])
  const selectedModel = ref<Row | null>(null)
  const providers = ref<ChatProvider[]>([])
  const showVlmProviderSettings = ref(false)
  const vlmModelList = ref<Row[]>([])
  const vlmSettings = ref<Row>({ provider: '', model_id: '', providers: [] })
  const vlmProviders = ref<Row[]>([])
  const vlmSaving = ref(false)
  const vlmSwitching = ref(false)
  const vlmModelKey = (provider: string, model: string) => JSON.stringify([provider, model])
  const selectedVlmModel = computed(() => vlmSettings.value.model_id
    ? vlmModelKey(vlmSettings.value.provider, vlmSettings.value.model_id) : '')

  async function fetchVlmSettings() {
    try {
      const { data } = await backendApi.getVlmSettings()
      const rows = data.providers || [{ id: data.provider, base_url: data.base_url, api: data.api, has_api_key: data.has_api_key }]
      vlmSettings.value = { ...data, providers: rows }
      const groups = await Promise.all(rows.map(async (p: Row, index: number) => {
        let models: Row[] = []
        try {
          const response = await backendApi.getVlmModels(p.id)
          models = response.data.models || []
        } catch (error: any) { console.warn('Could not load VLM models', error) }
        if (p.id === data.provider && data.model_id && !models.some((m: Row) => m.id === data.model_id)) {
          models.unshift({ id: data.model_id, name: data.model_id })
        }
        return models.map((m: Row) => ({ ...m, provider: p.id, key: vlmModelKey(p.id, m.id),
          source: rows.filter((row: Row) => row.base_url === p.base_url).length > 1
            ? `${p.base_url} (#${index + 1})` : p.base_url }))
      }))
      const models = groups.flat()
      vlmModelList.value = models.map(m => ({ ...m, label: models.some(other => other.key !== m.key && other.name === m.name)
        ? `${m.name} · ${m.source}` : m.name }))
    } catch (error: any) { console.warn('Could not load VLM settings', error) }
  }

  const fetchModels = async () => {
    try {
      const res = await agentApi.getAgentModels()
      piVersion.value = res.data?.piVersion || ''
      const models = res.data?.models || []
      modelList.value = models.map((m: Row) => ({ ...m, key: `${m.provider}:${m.modelId}` }))
      selectedModel.value = modelList.value.find(m => m.key === selectedModel.value?.key) || modelList.value[0] || null
    } catch (e: any) {
      console.error('Failed to fetch model list:', e)
    }
  }

  const fetchProviders = async () => {
    try {
      const res = await agentApi.getAgentProviders()
      providers.value = (res.data?.providers || []).map((p: Row) => ({ ...p, api: p.api || 'openai', apiKey: '' }))
    } catch (e: any) {
      console.error('Failed to fetch provider config:', e)
    }
  }

  const handleApprovalModeChange = async (mode: 'auto' | 'ask') => {
    try {
      await setApprovalMode(mode)
      if (mode === 'auto') {
        ElMessage.warning('Auto-approval enabled: policy answers hardware confirmations. The backend safety envelope and budgets still apply.')
      }
    } catch (e: any) {
      ElMessage.error(`Could not change approval mode: ${e?.message || e}`)
    }
  }

  const handleCompact = async () => {
    try {
      await compactSession()
      ElMessage.success('Conversation context compacted')
    } catch (e: any) {
      ElMessage.error(`Could not compact the conversation: ${e?.response?.data?.error || e?.message || e}`)
    }
  }

  const openModelSettings = async () => {
    await fetchProviders()
    showModelSettings.value = true
  }

  const saveProviders = async () => {
    let entries
    try {
      entries = prepareChatProviders(providers.value)
    } catch (error: any) {
      ElMessage.warning(error.message)
      return
    }
    try {
      await agentApi.saveAgentProviders(entries)
      ElMessage.success('Providers saved')
      showModelSettings.value = false
      await fetchModels()
    } catch (e: any) {
      ElMessage.error('Failed to save providers')
    }
  }

  const handleVlmModelChange = async (key: string) => {
    const model = vlmModelList.value.find(m => m.key === key)
    if (!model || vlmSwitching.value) return
    vlmSwitching.value = true
    try {
      await backendApi.setVlmSettings({ provider: model.provider, model_id: model.id })
      vlmSettings.value = { ...vlmSettings.value, provider: model.provider, model_id: model.id }
    } catch (error: any) {
      ElMessage.error(error.response?.data?.detail || 'Could not switch the VLM model.')
    } finally {
      vlmSwitching.value = false
    }
  }

  const openVlmProviderSettings = async () => {
    try {
      const { data } = await backendApi.getVlmSettings()
      if (!Array.isArray(data.providers)) throw new Error('Restart the Lab OS backend to enable multiple VLM providers.')
      vlmSettings.value = data
      vlmProviders.value = data.providers.map((p: Row) => ({ id: p.id,
        baseUrl: p.base_url, savedBaseUrl: p.base_url, api: p.api, apiKey: '', hasApiKey: p.has_api_key, autoName: true }))
      showVlmProviderSettings.value = true
    } catch (error: any) { ElMessage.error(error.message || 'Could not load VLM providers.') }
  }

  const saveVlmProviderSettings = async () => {
    if (vlmSaving.value) return
    vlmSaving.value = true
    try {
      const rows = prepareChatProviders(vlmProviders.value)
      await backendApi.setVlmSettings({ providers: rows.map(p => ({ id: p.id, base_url: p.baseUrl, api: p.api, api_key: p.apiKey })) })
      showVlmProviderSettings.value = false
      await fetchVlmSettings()
      ElMessage.success('VLM providers saved')
    } catch (error: any) {
      ElMessage.error(error.response?.data?.detail || error.message || 'Failed to save VLM providers.')
    } finally {
      vlmSaving.value = false
    }
  }

  const addProvider = () => {
    providers.value.push(newChatProvider())
  }

  const removeProvider = (idx: number) => {
    providers.value.splice(idx, 1)
  }

  return {
    addProvider, fetchModels, fetchProviders, fetchVlmSettings, handleApprovalModeChange,
    handleCompact, handleVlmModelChange, modelList, openModelSettings, openVlmProviderSettings,
    providers, removeProvider, saveProviders, saveVlmProviderSettings, selectedModel,
    selectedVlmModel, showModelSettings, showVlmProviderSettings, vlmModelList, vlmProviders,
    vlmSaving, vlmSwitching
  }
}
