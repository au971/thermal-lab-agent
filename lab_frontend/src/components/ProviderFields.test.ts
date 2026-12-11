import { mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { nextTick } from 'vue'
import { expect, it } from 'vitest'
import ProviderFields from './ProviderFields.vue'

it('places saved-key help on the focused row and updates VLM help when its endpoint changes', async () => {
  const baseUrl = 'https://models.example/v1'
  const saved = { baseUrl, api: 'openai', apiKey: '', hasApiKey: true }
  const form = mount(ProviderFields, {
    attachTo: document.body,
    props: { providers: [{ ...saved, id: 'chat' }, { ...saved, id: 'vision', savedBaseUrl: baseUrl }] },
    global: { plugins: [ElementPlus] },
  })
  const [chatKey, visionKey] = form.findAll('input[type="password"]')
  const visionUrl = form.findAll('input[placeholder="http://localhost:11434/v1"]')[1]
  expect(form.find('.key-hint').exists()).toBe(false)
  ;(chatKey.element as HTMLInputElement).focus()
  await nextTick()
  expect(form.get('.key-hint').text()).toContain('keep the saved key')
  ;(chatKey.element as HTMLInputElement).blur()
  await nextTick()
  await visionUrl.setValue('https://models.example/vision')
  expect(form.find('.key-hint').exists()).toBe(false)
  await visionUrl.setValue('https://models.example:8443/vision')
  expect(form.get('.key-hint').text()).toContain('Enter a new API key')
  expect(visionKey.attributes('placeholder')).toBe('API key')
  await visionUrl.setValue(baseUrl)
  expect(visionKey.attributes('placeholder')).toBe('••••••••')
  expect(form.find('.key-hint').exists()).toBe(false)
  form.unmount()
})
