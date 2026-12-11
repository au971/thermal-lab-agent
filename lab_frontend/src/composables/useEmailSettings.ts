import { ElMessage } from 'element-plus'
import * as backendApi from '../api/backend'
import { computed, ref } from 'vue'
import type { EmailSettings } from '../api/backend'

// Email delivery settings and the notification recipients picker.
export function useEmailSettings() {
  const emptyEmailSettings = (): EmailSettings => ({
    provider: 'resend',
    defaultTo: '',
    recipients: [],
    selectedRecipients: [],
    resend: { from: '', apiKeyConfigured: false, apiKey: '' },
    smtp: {
      host: '', port: 465, secure: true, user: '', from: '',
      passwordConfigured: false, pass: '',
    },
    webhook: { url: '', tokenConfigured: false, token: '' },
    configured: false,
  })

  const showEmailSettings = ref(false)
  const emailSettings = ref(emptyEmailSettings())
  const emailRecipients = computed(() => emailSettings.value.recipients)
  const selectedEmailRecipients = computed({
    get: () => emailSettings.value.selectedRecipients,
    set: (value: string[]) => { emailSettings.value.selectedRecipients = value },
  })

  const applyEmailSettings = (data: Partial<EmailSettings> = {}) => {
    const empty = emptyEmailSettings()
    emailSettings.value = {
      ...empty,
      ...data,
      recipients: (data.recipients || []).map(r => ({ name: r.name || '', email: r.email || '' })),
      selectedRecipients: data.selectedRecipients || [],
      resend: { ...empty.resend, ...(data.resend || {}), apiKey: '' },
      smtp: { ...empty.smtp, ...(data.smtp || {}), pass: '' },
      webhook: { ...empty.webhook, ...(data.webhook || {}), token: '' },
    }
  }

  const fetchEmailRecipients = async () => {
    try {
      const res = await backendApi.getEmailSettings()
      applyEmailSettings(res.data || {})
    } catch (e) {
      console.error('Failed to fetch email settings:', e)
    }
  }

  const openEmailSettings = async () => {
    await fetchEmailRecipients()
    showEmailSettings.value = true
  }

  const emailSettingsPayload = () => {
    const s = emailSettings.value
    return {
      provider: s.provider,
      defaultTo: s.defaultTo,
      recipients: s.recipients.filter(r => (r.name || '').trim() || (r.email || '').trim()),
      selectedRecipients: s.selectedRecipients,
      resend: {
        from: s.resend.from,
        ...(s.resend.apiKey ? { apiKey: s.resend.apiKey } : {}),
        clearApiKey: !!s.resend.clearApiKey,
      },
      smtp: {
        host: s.smtp.host,
        port: Number(s.smtp.port) || 465,
        secure: s.smtp.secure !== false,
        user: s.smtp.user,
        from: s.smtp.from,
        ...(s.smtp.pass ? { pass: s.smtp.pass } : {}),
        clearPass: !!s.smtp.clearPass,
      },
      webhook: {
        url: s.webhook.url,
        ...(s.webhook.token ? { token: s.webhook.token } : {}),
        clearToken: !!s.webhook.clearToken,
      },
    }
  }

  const saveEmailRecipients = async () => {
    const incomplete = emailSettings.value.recipients.find(
      r => (r.name || '').trim() || (r.email || '').trim()
        ? !(r.name || '').trim() || !(r.email || '').trim()
        : false,
    )
    if (incomplete) {
      ElMessage.warning(`Recipient "${incomplete.name || '(unnamed)'}" needs both a name and an email.`)
      return
    }
    try {
      const res = await backendApi.saveEmailSettings(emailSettingsPayload())
      applyEmailSettings(res.data || {})
      ElMessage.success('Email settings saved')
      showEmailSettings.value = false
    } catch (e) {
      ElMessage.error((e as any)?.response?.data?.detail || 'Failed to save email settings')
    }
  }

  const testEmailConfiguration = async () => {
    try {
      const saved = await backendApi.saveEmailSettings(emailSettingsPayload())
      applyEmailSettings(saved.data || {})
      const res = await backendApi.testEmailSettings()
      ElMessage.success(`Test email sent to ${(res.data?.to || []).join(', ')}`)
    } catch (e) {
      ElMessage.error((e as any)?.response?.data?.detail || 'Test email failed')
    }
  }

  const addEmailRecipient = () => {
    emailSettings.value.recipients.push({ name: '', email: '' })
  }

  const removeEmailRecipient = (idx: number) => {
    const removed = emailSettings.value.recipients.splice(idx, 1)[0]
    if (removed && removed.name) {
      selectedEmailRecipients.value = selectedEmailRecipients.value.filter(n => n !== removed.name)
    }
  }

  const handleEmailRecipientChange = async () => {
    try {
      await backendApi.saveEmailSettings({
        selectedRecipients: selectedEmailRecipients.value,
      })
    } catch (e) {
      console.error('Failed to save email recipient selection:', e)
    }
  }

  return {
    addEmailRecipient, emailRecipients, emailSettings, fetchEmailRecipients,
    handleEmailRecipientChange, openEmailSettings, removeEmailRecipient, saveEmailRecipients,
    selectedEmailRecipients, showEmailSettings, testEmailConfiguration
  }
}
