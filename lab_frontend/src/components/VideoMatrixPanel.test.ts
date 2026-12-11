import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import VideoMatrixPanel from './VideoMatrixPanel.vue'

it('keeps monitored temperatures visible when the video is folded and clears them when monitoring ends', async () => {
  const panel = mount(VideoMatrixPanel, {
    props: {
      activeDisplayCells: [{ id: 'cam1', name: 'Preview only' }],
      runStream: {}, camRotation: {}, isVideoCollapsed: false,
      readings: [
        { camId: 'cam2', label: 'Imager', value: 0 },
        { camId: 'cam3', label: 'Plate edge', value: null },
      ],
    },
    global: { stubs: { LabIcon: true } },
  })

  const temperatures = panel.get('dl')
  expect(temperatures.findAll('dt').map(label => label.text())).toEqual(['Imager', 'Plate edge'])
  expect(temperatures.findAll('dd').map(value => value.text())).toEqual(['0.0 °C', '—'])

  await panel.get('button[aria-label="Collapse live stream"]').trigger('click')
  expect(panel.emitted('toggle-collapse')).toHaveLength(1)
  await panel.setProps({ isVideoCollapsed: true })
  expect(panel.get('.video-wrapper').attributes('inert')).toBeDefined()
  expect(temperatures.isVisible()).toBe(true)
  expect(panel.get('button[aria-label="Expand live stream"]').attributes('aria-expanded')).toBe('false')

  await panel.setProps({ readings: [] })
  expect(panel.find('dl').exists()).toBe(false)
  panel.unmount()
})
