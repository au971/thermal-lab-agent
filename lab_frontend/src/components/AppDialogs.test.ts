import { mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { expect, it } from 'vitest'
import AppDialogs from './AppDialogs.vue'

it('lets the last VLM provider be removed from the draft and cancelled without a save', async () => {
  const dialog = mount(AppDialogs, {
    props: {
      showVlmProviderSettings: true, showModelSettings: false, showEmailSettings: false,
      showCamSettings: false, showChartConfigDialog: false, providers: [], emailRecipients: [],
      cameraConfigs: [], chartConfig: {},
      vlmProviders: [{ id: 'current', baseUrl: 'https://vision.example', api: 'openai' }],
    },
    global: {
      plugins: [ElementPlus],
      stubs: {
        LabIcon: true,
        ElDialog: {
          props: ['modelValue'],
          template: '<section v-if="modelValue"><slot name="header"/><slot/><slot name="footer"/></section>',
        },
      },
    },
  })
  const button = (label: string) => dialog.findAll('button').find(node => node.text() === label)!
  await dialog.setProps({ vlmSaving: true })
  expect(button('Delete').element.disabled).toBe(true)
  expect(button('Cancel').element.disabled).toBe(true)
  await dialog.setProps({ vlmSaving: false })
  await button('Delete').trigger('click')
  expect(dialog.emitted('remove-vlm-provider')).toEqual([[0]])
  await dialog.setProps({ vlmProviders: [] })
  await button('Cancel').trigger('click')
  expect(dialog.emitted('update:showVlmProviderSettings')).toEqual([[false]])
  expect(dialog.emitted('save-vlm-provider')).toBeUndefined()
  dialog.unmount()
})
