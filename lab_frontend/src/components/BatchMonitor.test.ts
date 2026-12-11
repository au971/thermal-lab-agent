import { mount, flushPromises } from '@vue/test-utils'
import { h } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'
import BatchMonitor from './BatchMonitor.vue'
import * as api from '../api/experimentRuns'

vi.mock('../api/experimentRuns', () => ({
  getLatestExperimentRun: vi.fn(), getBatchMeasurements: vi.fn(), getExperimentRun: vi.fn(), listProjectBatches: vi.fn()
}))

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('is headless: always shows the project chart and only polls the latest run', async () => {
  vi.useFakeTimers()
  const plan = { name: '35 °C hold', cam_id: 'cam2', sample_interval_sec: 4 }
  vi.mocked(api.getLatestExperimentRun)
    .mockResolvedValueOnce({ data: { run_id: 'first', batch_id: 'first', status: 'running', phase: 'hold', plan, updated_at: 'one' } } as any)
    .mockResolvedValueOnce({ data: { run_id: 'first', batch_id: 'first', status: 'running', phase: 'hold', plan, updated_at: 'one' } } as any)

  const page = mount(BatchMonitor, {
    slots: {
      default: ({ showHistory }) => showHistory ? h('div', { class: 'project-chart' }, 'Table Columns Export') : null
    }
  })
  try {
    await flushPromises()
    expect(page.find('.project-chart').exists()).toBe(true)
    expect(page.find('.batch-plot').exists()).toBe(false)
    expect(page.emitted('latest')?.length).toBe(1)

    await vi.advanceTimersByTimeAsync(2000)
    await flushPromises()
    // Unchanged revision is not re-emitted; the chart stays visible.
    expect(page.emitted('latest')?.length).toBe(1)
    expect(page.get('.project-chart').text()).toContain('Table Columns Export')
    expect(api.getBatchMeasurements).not.toHaveBeenCalled()
  } finally {
    page.unmount()
  }
})
