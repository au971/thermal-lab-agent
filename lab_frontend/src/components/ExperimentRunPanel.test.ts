import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { ElButton, ElMessageBox } from 'element-plus'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../api/experimentRuns'
import ExperimentRunPanel from './ExperimentRunPanel.vue'

vi.mock('../api/experimentRuns', () => ({
  getLatestExperimentRun: vi.fn(),
  getExperimentRun: vi.fn(),
  approveExperimentRun: vi.fn(),
  cancelExperimentRun: vi.fn(),
  retryExperimentRun: vi.fn(),
  deleteExperimentRun: vi.fn(),
  downloadExperimentRunSamples: vi.fn(),
}))

const proposal: api.ExperimentRun = {
  run_id: 'run-copper-40',
  status: 'awaiting_approval',
  phase: 'awaiting_approval',
  plan: {
    target_c: 40,
    max_power_w: 1.85,
    trip_power_w: 6,
    max_temp_c: 48,
    device_id: 'mp711057',
    cam_id: 'cam2',
    channel: 'CH1',
    ramp_sec: 150,
    hold_sec: 510,
    sample_sec: 4,
  },
  updated_at: '2026-11-18T14:14:00Z',
}

const queued: api.ExperimentRun = { ...proposal, status: 'queued', phase: 'queued' }

let wrapper: VueWrapper | undefined

function render(props = {}) {
  wrapper = mount(ExperimentRunPanel, {
    attachTo: document.body,
    props: { runId: proposal.run_id, ...props },
    global: { components: { ElButton } },
  })
  return wrapper
}

function button(text: string) {
  const match = wrapper!.findAll('button').find(candidate => candidate.text() === text)
  if (!match) throw new Error(`Missing button: ${text}`)
  return match
}

const approvalPrompt = () => wrapper!.find('.chat-prompt[aria-label="Confirm experiment"]')

beforeEach(() => {
  vi.useFakeTimers()
  vi.resetAllMocks()
  window.history.replaceState(null, '', '/')
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
  vi.useRealTimers()
})

describe('ExperimentRunPanel approval only', () => {
  it('shows the approval prompt and submits one approval for the durable ID', async () => {
    vi.mocked(api.getExperimentRun).mockResolvedValueOnce({ data: proposal } as never)
    vi.mocked(api.approveExperimentRun).mockResolvedValue({ data: queued } as never)

    render()
    await flushPromises()

    expect(approvalPrompt().exists()).toBe(true)
    expect(approvalPrompt().text()).toContain('1.85 W / 48 °C')
    expect(approvalPrompt().text()).toContain('Power trip')
    expect(approvalPrompt().text()).toContain('cam2')
    expect(approvalPrompt().text()).toContain('MP711057')

    await button('Confirm and run').trigger('click')
    await flushPromises()

    expect(api.approveExperimentRun).toHaveBeenCalledExactlyOnceWith(proposal.run_id)
    expect(approvalPrompt().exists()).toBe(false)
    expect(wrapper!.find('.run-status').exists()).toBe(false)
    expect(wrapper!.findAll('button').map(candidate => candidate.text())).toEqual([])
  })

  it('summarizes a pending protocol without spec-only placeholders', async () => {
    const protocol: api.ExperimentRun = {
      ...proposal,
      run_id: 'protocol_20260101_010101_000',
      plan: {
        kind: 'protocol',
        name: 'Steady-state recipe',
        devices: ['dc'],
        safety: { max_power_w: 6 },
        max_duration_sec: 7200,
        max_power_w: undefined as unknown as number,
        max_temp_c: undefined as unknown as number,
        cam_id: undefined as unknown as string,
        channel: undefined as unknown as string,
        ramp_sec: 0,
        hold_sec: 0,
      },
    }
    vi.mocked(api.getExperimentRun).mockResolvedValueOnce({ data: protocol } as never)

    render({ runId: protocol.run_id })
    await flushPromises()

    const text = approvalPrompt().text()
    expect(text).toContain('Steady-state recipe')
    expect(text).toContain('dc')
    expect(text).toContain('Time budget')
    expect(text).not.toContain('Unavailable')
  })

  it('withdraws the run and asks the agent to modify it', async () => {
    vi.mocked(api.getExperimentRun).mockResolvedValueOnce({ data: proposal } as never)
    vi.mocked(api.cancelExperimentRun).mockResolvedValue({
      data: { ...proposal, status: 'cancelled', approved_at: null },
    } as never)
    vi.spyOn(ElMessageBox, 'prompt').mockResolvedValue({ value: 'lower the target', action: 'confirm' } as never)

    const page = render()
    await flushPromises()
    await button('Modify').trigger('click')
    await flushPromises()

    expect(api.cancelExperimentRun).toHaveBeenCalledExactlyOnceWith(proposal.run_id)
    expect(api.approveExperimentRun).not.toHaveBeenCalled()
    expect(page.emitted('modify')?.[0]?.[0]).toEqual({
      runId: proposal.run_id, changes: 'lower the target',
    })
  })

  it('cancels a proposal without approving it', async () => {
    vi.mocked(api.getExperimentRun).mockResolvedValueOnce({ data: proposal } as never)
    vi.mocked(api.cancelExperimentRun).mockResolvedValue({
      data: { ...proposal, status: 'cancelled', approved_at: null },
    } as never)

    render()
    await flushPromises()
    await button('Cancel').trigger('click')
    await flushPromises()

    expect(api.cancelExperimentRun).toHaveBeenCalledExactlyOnceWith(proposal.run_id)
    expect(api.approveExperimentRun).not.toHaveBeenCalled()
    expect(approvalPrompt().exists()).toBe(false)
  })

  it('hides the prompt while another UI dialog is blocking it', async () => {
    vi.mocked(api.getExperimentRun).mockResolvedValue({ data: proposal } as never)
    render({ approvalBlocked: true })
    await flushPromises()
    expect(approvalPrompt().exists()).toBe(false)

    await wrapper!.setProps({ approvalBlocked: false })
    await flushPromises()
    expect(approvalPrompt().exists()).toBe(true)
  })

  it('shows no result card or run actions for a completed run', async () => {
    vi.mocked(api.getExperimentRun).mockResolvedValue({
      data: { ...proposal, status: 'succeeded', phase: 'finished', output: { state: 'off' } },
    } as never)
    render()
    await flushPromises()

    expect(approvalPrompt().exists()).toBe(false)
    expect(wrapper!.find('.run-status').exists()).toBe(false)
    expect(wrapper!.find('details').exists()).toBe(false)
    expect(wrapper!.findAll('button').map(candidate => candidate.text())).toEqual([])
  })
})
