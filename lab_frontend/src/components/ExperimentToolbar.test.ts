import { enableAutoUnmount, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { afterEach, expect, it } from 'vitest'
import ExperimentToolbar from './ExperimentToolbar.vue'

enableAutoUnmount(afterEach)

function render() {
  return mount(ExperimentToolbar, {
    attachTo: document.body,
    props: {
      chartConfig: { data_labels: ['Imager'], voltage_label: 'Voltage', current_label: 'Current' },
      selectedColumns: ['data1'], viewMode: 'chart', isRecording: false,
      heatMin: 1, heatSec: 30, coolMin: 0, coolSec: 0, sampleSec: 5, startMode: 'Start VLM Only'
    },
    global: { plugins: [ElementPlus] }
  })
}

it('selects either, both or neither device without starting hardware', async () => {
  const page = render()
  const [dc, laser] = page.get('[aria-label="Heating devices"]').findAll<HTMLInputElement>('input[type="checkbox"]')
  expect(page.get('.start').text()).toBe('Monitor')
  expect(page.get('.start').attributes('title')).toBe('Start temperature monitoring only')
  for (const [checkbox, mode] of [[dc, 'Start with DC'], [laser, 'Start with Both'],
    [dc, 'Start with Laser'], [laser, 'Start VLM Only']] as const) {
    await checkbox.setValue(!checkbox.element.checked)
    expect(page.emitted('start-mode-change')?.at(-1)).toEqual([mode])
    await page.setProps({ startMode: mode })
    expect(page.get('.start').text()).toBe(mode === 'Start VLM Only' ? 'Monitor' : 'Start')
    if (mode === 'Start with Both') expect(dc.element.checked && laser.element.checked).toBe(true)
  }
  expect(page.emitted('start-experiment')).toBeUndefined()
  await page.get('.start').trigger('click')
  expect(page.emitted('start-experiment')).toEqual([[]])
  await page.setProps({ isRecording: true, runLabel: 'Agent · DC' })
  expect(page.get('[role="status"]').text()).toBe('Agent · DC')
  expect(page.find('[aria-label="Heating devices"]').exists()).toBe(false)
  expect(page.findAll('input[type="number"]').every(input => input.attributes('disabled') !== undefined)).toBe(true)
  await page.get('.stop').trigger('click')
  expect(page.emitted('stop-experiment')).toEqual([[]])
})

it('edits the same timing values from the compact control and keeps the selected data view explicit', async () => {
  const page = render()
  await page.get('.timing-trigger').trigger('click')
  expect(page.get('.timing-trigger').attributes('aria-expanded')).toBe('true')
  const sample = page.get('input[aria-label="Sample interval in seconds"]')
  await sample.setValue('7')
  expect(page.emitted('update:sampleSec')).toEqual([['7']])
  await sample.trigger('keydown', { key: 'Escape' })
  expect(page.get('.timing-trigger').attributes('aria-expanded')).toBe('false')
  const views = page.get('[aria-label="Data view"]').findAll('button')
  expect(views.map(view => view.attributes('aria-pressed'))).toEqual(['true', 'false'])
  await views[1].trigger('click')
  expect(page.emitted('update:viewMode')).toEqual([['table']])
  await page.setProps({ viewMode: 'table' })
  expect(views.map(view => view.attributes('aria-pressed'))).toEqual(['false', 'true'])
})
