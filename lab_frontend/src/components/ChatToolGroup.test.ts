import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import ChatToolGroup from './ChatToolGroup.vue'

it('links a started run to Activity and leaves other tools alone', async () => {
  const wrapper = mount(ChatToolGroup, { props: { tools: [
    { id: '1', name: 'tool_run', status: 'ok', command: 'target 50 °C',
      result: 'Target 50 °C started as protocol protocol_20261210_015205_820. Wait for it.' },
    { id: '2', name: 'tool_runs', status: 'ok', command: 'wait', result: 'protocol_20261210_015205_820 succeeded' },
    { id: '3', name: 'tool_run', status: 'error', command: 'x', error: 'refused',
      result: 'protocol_20261210_015205_999' },
  ] } })
  const links = wrapper.findAll('.activity-link')
  expect(links.length).toBe(1)
  await links[0].trigger('click')
  expect(wrapper.emitted('open-run')?.[0]).toEqual(['protocol_20261210_015205_820'])
})
