import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import ElementPlus, { ElMessageBox } from 'element-plus'
import { afterEach, expect, it, vi } from 'vitest'
import ActivityPanel from './ActivityPanel.vue'
import {
  deleteExperimentRun, getBatchMeasurements, getExperimentRun, listExperimentRuns,
} from '../api/experimentRuns'
import { campaignAction, deleteCampaign, getCampaign } from '../api/campaigns'
import { getActivity, handBack, runCommand, takeOver } from '../api/activity'

vi.mock('../api/experimentRuns', () => ({
  listExperimentRuns: vi.fn(),
  getExperimentRun: vi.fn(),
  getBatchMeasurements: vi.fn(),
  downloadExperimentRunSamples: vi.fn(),
  deleteExperimentRun: vi.fn(),
}))
vi.mock('../api/campaigns', () => ({
  getCampaign: vi.fn(),
  getCampaignReport: vi.fn(),
  getCampaignBundle: vi.fn(),
  campaignAction: vi.fn(),
  deleteCampaign: vi.fn(),
}))

vi.mock('../api/activity', () => ({
  getActivity: vi.fn(async () => ({ data: { scope: {}, items: [], total: 0 } })),
  takeOver: vi.fn(async () => ({ data: {} })),
  handBack: vi.fn(async () => ({ data: {} })),
  runCommand: vi.fn(async () => ({ data: {} })),
}))

enableAutoUnmount(afterEach)
afterEach(() => {
  vi.restoreAllMocks()
  vi.mocked(getActivity).mockResolvedValue({ data: { scope: {}, items: [], total: 0 } } as never)
})

const SUMMARY = {
  run_id: '20261207_120000',
  name: 'Loop 2 rounds · plan_1',
  status: 'succeeded',
  kind: 'autonomous_loop',
  created_at: '2026-12-07T12:00:00Z',
  plan_id: 'plan_1',
}

const DETAIL = {
  run_id: SUMMARY.run_id,
  status: 'succeeded',
  kind: 'autonomous_loop',
  created_at: SUMMARY.created_at,
  updated_at: '2026-12-07T12:05:00Z',
  reason: 'Autonomous loop completed.',
  plan: {
    name: SUMMARY.name,
    plan_id: 'plan_1',
    rounds: [{ cam: 'cam2', heat: { mode: 'time', duration_sec: 60 }, cool: { mode: 'time', duration_sec: 30 } }],
  },
  outcome: { metrics: { rounds_done: 2, total_rounds: 2, final_temp_c: 41.2, sample_count: 2 } },
  events: [
    { at: '2026-12-07T12:00:00Z', type: 'started', detail: {} },
    { at: '2026-12-07T12:05:00Z', type: 'finished', detail: { status: 'succeeded' } },
  ],
  science: { hypothesis: 'steady hold is repeatable', decision: 'accept', uncertainty: '0.4 °C' },
}

function render() {
  return mount(ActivityPanel, {
    attachTo: document.body,
    props: { modelValue: true },
    global: { plugins: [ElementPlus] },
  })
}

it('lists recorded runs and shows a read-only loop detail with its activity', async () => {
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [SUMMARY] } as never)
  vi.mocked(getActivity).mockResolvedValue({ data: {
    scope: { run_id: SUMMARY.run_id, status: 'succeeded' }, total: 2,
    items: [
      { id: 'run_event:1', at: '2026-12-07T12:00:00Z', source: 'run_event', kind: 'started', title: 'Started', summary: '' },
      { id: 'run_event:2', at: '2026-12-07T12:05:00Z', source: 'run_event', kind: 'finished', title: 'Finished', summary: 'succeeded' },
    ],
  } } as never)
  vi.mocked(getExperimentRun).mockResolvedValue({ data: DETAIL } as never)
  render()
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Loop 2 rounds'))

  const row = document.body.querySelector('.run-row')
  expect(row).not.toBeNull()
  row!.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Autonomous loop completed.'))

  const text = document.body.textContent || ''
  expect(text).toContain('Rounds')
  expect(text).toContain('cam2 · heat time 60 · cool time 30')
  expect(text).toContain('Timeline')
  expect(Array.from(document.body.querySelectorAll('.timeline-title')).map(n => n.textContent)).toEqual(['Started', 'Finished'])
  expect(getActivity).toHaveBeenCalledWith('run', SUMMARY.run_id)
  // The hypothesis is a setting; the raw record is a download, not a dump.
  expect(text).toContain('Hypothesis')
  expect(text).toContain('steady hold is repeatable')
  expect(text).not.toContain('Science record')
  // Read-only: the only control is the download.
  expect(Array.from(document.body.querySelectorAll('.runs-detail button')).map(b => b.textContent?.trim()))
    .toEqual(['Download full record (JSON)'])
})

it('groups child runs under their parent protocol', async () => {
  const parent = {
    run_id: 'protocol_20261208_120000_000', name: 'Parent protocol',
    status: 'succeeded', kind: 'protocol', created_at: '2026-12-08T12:00:00Z',
  }
  const child = {
    run_id: 'loop_20261208_120001', name: 'Child loop', status: 'succeeded',
    kind: 'autonomous_loop', created_at: '2026-12-08T12:00:01Z',
    parent_run_id: parent.run_id,
  }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [child, parent] } as never)
  vi.mocked(getExperimentRun).mockImplementation(async id => ({
    data: id === parent.run_id
      ? { ...parent, plan: { name: parent.name }, events: [], observations: [] }
      : { ...child, plan: { name: child.name, rounds: [] }, events: [], observations: [] },
  }) as never)
  render()
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Child loop'))
  expect(document.body.querySelector('.child-run')).not.toBeNull()
  expect(document.body.textContent).toContain('Child')

  document.body.querySelector('.child-run')?.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Parent run'))
  expect(document.body.textContent).toContain(parent.run_id)
})

it('opens with the Activity title', async () => {
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [] } as never)
  render()
  await flushPromises()
  expect(document.body.textContent).toContain('Activity')
  expect(document.body.textContent).not.toContain('Experiments')
})

it('shows a campaign as a run-tree parent and approves it from the detail', async () => {
  const campaign = {
    run_id: 'campaign_1', name: 'Sweep', status: 'draft', kind: 'campaign',
    created_at: '2026-12-08T12:00:00Z', campaign_id: 'campaign_1',
  }
  const child = {
    run_id: '20261208_120001', name: 'Candidate run', status: 'succeeded',
    kind: 'spec', created_at: '2026-12-08T12:00:01Z', campaign_id: 'campaign_1',
    parent_run_id: 'campaign_1',
  }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [child, campaign] } as never)
  vi.mocked(getCampaign).mockResolvedValue({
    data: {
      ...campaign,
      manifest: { objective: { metric: 'score' }, budget: { max_runs: 3, used_runs: 1 } },
      candidates: [{ candidate_id: 'c1', status: 'completed', parameters: {}, run_id: child.run_id }],
      counters: { runs_started: 1 },
      events: [],
    },
  } as never)
  vi.mocked(campaignAction).mockResolvedValue({ data: {} } as never)

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Sweep'))
  expect(document.body.querySelector('.child-run')).not.toBeNull()

  document.body.querySelector('.run-row')?.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('1 / 3 runs'))
  expect(document.body.textContent).toContain('Candidates (1)')
  expect(document.body.textContent).toContain('c1')
  expect(document.body.textContent).toContain('Manifest')

  const approve = Array.from(document.body.querySelectorAll('button'))
    .find(button => button.textContent?.trim() === 'Approve')
  expect(approve).toBeDefined()
  approve!.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  expect(campaignAction).toHaveBeenCalledWith('campaign_1', 'approve')
})

it('shows one row per protocol and lists its execution records in the detail', async () => {
  const parent = {
    run_id: 'protocol_1', name: 'Loss point 45 °C', status: 'succeeded', kind: 'protocol',
    created_at: '2026-12-08T12:00:00Z', role: 'experiment',
    conclusion: { action: 'accept', reason: 'stable hold' },
    linked_runs: [{ kind: 'target', run_id: 'controller_1' }],
  }
  const child = {
    run_id: 'spec_1', name: 'Child spec', status: 'succeeded', kind: 'spec',
    created_at: '2026-12-08T12:00:01Z', parent_run_id: 'protocol_1', role: 'execution',
  }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [child, parent] } as never)
  vi.mocked(getExperimentRun).mockImplementation(async id => ({
    data: id === parent.run_id
      ? {
          ...parent, plan: { name: parent.name }, events: [], observations: [],
          created_at: '2026-12-08T12:00:00Z', updated_at: '2026-12-08T12:06:15Z',
          science: {
            observed: { hold_end_temp_c: 46.7, hold_mean_deviation_c: 1.0 },
            decision: { action: 'accept', reason: 'stable hold' },
          },
        }
      : { ...child, plan: { name: child.name }, events: [], observations: [] },
  }) as never)

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Loss point 45 °C'))
  const rows = Array.from(document.body.querySelectorAll('.run-row'))
  expect(rows.length).toBe(1)

  rows[0].dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Download CSV'))
  const text = document.body.textContent || ''
  expect(text).toContain('Goal met')
  expect(text).toContain('spec_1')
  expect(text).toContain('controller_1')
  expect(document.body.querySelectorAll('.execution-row').length).toBe(2)
  expect(text).toContain('Measured')
  expect(text).toContain('46.7')
  expect(text).toContain('Duration')
  expect(text).toContain('6m 15s')
})

it('groups repeated measurements that share a task id', async () => {
  const first = {
    run_id: 'protocol_a', name: 'Loss point 45 °C', status: 'succeeded', kind: 'protocol',
    created_at: '2026-12-08T12:00:00Z', role: 'experiment', task_id: 'loss-45c',
  }
  const second = {
    run_id: 'protocol_b', name: 'Loss point 45 °C (retry)', status: 'succeeded', kind: 'protocol',
    created_at: '2026-12-08T12:10:00Z', role: 'experiment', task_id: 'loss-45c',
  }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [second, first] } as never)
  vi.mocked(getExperimentRun).mockImplementation(async id => ({
    data: (id === first.run_id ? first : second),
  }) as never)

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('loss-45c'))
  expect(document.body.querySelector('.task-row')?.textContent).toContain('2 runs')
  expect(document.body.querySelectorAll('.child-run').length).toBe(2)

  document.body.querySelector('.child-run')?.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('loss-45c'))
})

it('keeps each task header adjacent to its attempts', async () => {
  const make = (id: string, task: string, time: string) => ({
    run_id: id, name: `${task} ${id}`, status: 'succeeded', kind: 'protocol',
    created_at: time, role: 'experiment', task_id: task, conclusion: true,
  })
  const a1 = make('a1', 'task-a', '2026-12-08T12:00:00Z')
  const b1 = make('b1', 'task-b', '2026-12-08T12:01:00Z')
  const a2 = make('a2', 'task-a', '2026-12-08T12:02:00Z')
  const b2 = make('b2', 'task-b', '2026-12-08T12:03:00Z')
  const a3 = make('a3', 'task-a', '2026-12-08T12:04:00Z')
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [a1, b1, a2, b2, a3] } as never)
  vi.mocked(getExperimentRun).mockImplementation(async id => ({
    data: [a1, b1, a2, b2, a3].find(item => item.run_id === id),
  }) as never)

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('task-a'))
  const rows = Array.from(document.body.querySelectorAll('.runs-list .run-row'))
  const labels = rows.map(row => row.textContent?.replace(/\s+/g, ' ').trim())
  expect(labels.length).toBe(7)
  expect(labels[0]).toContain('task-a')
  expect(labels[0]).toContain('3 runs')
  expect(labels[1]).toContain('a1')
  expect(labels[2]).toContain('a2')
  expect(labels[3]).toContain('a3')
  expect(labels[4]).toContain('task-b')
  expect(labels[4]).toContain('2 runs')
  expect(labels[5]).toContain('b1')
  expect(labels[6]).toContain('b2')

  document.body.querySelector('.task-row')?.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Runs (3)'))
  expect(document.body.textContent).not.toContain('reason not recorded')
})


it('shows the chart for the selected measurement and reports missing data', async () => {
  const parent = {
    run_id: 'protocol_chart', name: 'Chart experiment', status: 'succeeded',
    kind: 'protocol', created_at: '2026-12-08T12:00:00Z', role: 'experiment',
    linked_runs: [
      { kind: 'target', run_id: 'controller_a' },
      { kind: 'target', run_id: 'controller_b' },
      { kind: 'target', run_id: 'controller_c' },
    ],
  }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [parent] } as never)
  vi.mocked(getExperimentRun).mockResolvedValue({
    data: { ...parent, plan: { name: parent.name }, events: [], observations: [] },
  } as never)
  vi.mocked(getBatchMeasurements).mockImplementation(async (_id, batchId) => {
    if (batchId === 'controller_b') {
      return { data: { batch_id: 'controller_b', points: [[0, 40], [10, 50]] } } as never
    }
    if (batchId === 'controller_c') {
      return { data: { batch_id: 'controller_c', points: [] } } as never
    }
    return { data: { batch_id: 'controller_a', points: [[0, 20], [10, 30]] } } as never
  })

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Chart experiment'))
  document.body.querySelector('.run-row')?.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('controller_a'))
  const svg = document.body.querySelector('.temp-chart')!
  expect(svg).not.toBeNull()
  // Fixed units, aspect kept: one line width, with labelled axes.
  expect(svg.getAttribute('preserveAspectRatio')).toBeNull()
  expect(svg.textContent).toContain('°C')

  const rows = Array.from(document.body.querySelectorAll('.execution-row'))
  expect(rows.length).toBe(3)
  expect(rows[0].classList.contains('active')).toBe(true)
  const chartButtons = rows.map(row => row.querySelector('button.batch-pick'))
  chartButtons[1]!.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('controller_b'))

  chartButtons[2]!.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('No samples are available'))
})

it('keeps the selected measurement batch across polls', async () => {
  const parent = {
    run_id: 'protocol_poll', name: 'Poll experiment', status: 'succeeded',
    kind: 'protocol', created_at: '2026-12-08T12:00:00Z', role: 'experiment',
    linked_runs: [
      { kind: 'target', run_id: 'controller_a' },
      { kind: 'target', run_id: 'controller_b' },
    ],
  }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [parent] } as never)
  vi.mocked(getExperimentRun).mockResolvedValue({
    data: { ...parent, plan: { name: parent.name }, events: [], observations: [] },
  } as never)
  vi.mocked(getBatchMeasurements).mockImplementation(async (_id, batchId) => {
    const batch = batchId === 'controller_b' ? 'controller_b' : 'controller_a'
    return { data: { batch_id: batch, points: [[0, 30], [10, 55]] } } as never
  })

  const page = render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Poll experiment'))
  document.body.querySelector('.run-row')?.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('controller_a'))

  const rows = Array.from(document.body.querySelectorAll('.execution-row'))
  const chart = rows[1].querySelector('button.batch-pick')
  chart!.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('controller_b'))

  await (page.vm as any).refreshAll()
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('controller_b'))
  expect(vi.mocked(getBatchMeasurements).mock.calls.at(-1)?.[1]).toBe('controller_b')
})

it('does not claim same parameters when attempt plans are not comparable', async () => {
  const a = {
    run_id: 'proto_a', name: 'Protocol A', status: 'succeeded', kind: 'protocol',
    created_at: '2026-12-08T12:00:00Z', role: 'experiment', task_id: 'proto-task',
  }
  const b = {
    run_id: 'proto_b', name: 'Protocol B', status: 'succeeded', kind: 'protocol',
    created_at: '2026-12-08T12:05:00Z', role: 'experiment', task_id: 'proto-task',
  }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [b, a] } as never)
  vi.mocked(getExperimentRun).mockImplementation(async id => ({
    data: { ...(id === a.run_id ? a : b), plan: { source: 'lab.record("x", 1)' } },
  }) as never)

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('proto-task'))
  document.body.querySelector('.task-row')?.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Runs (2)'))
  expect(document.body.textContent).toContain('parameters not comparable')
})

it('ignores a stale run-detail response after the selection moved on', async () => {
  const a = {
    run_id: 'race_a', name: 'Race A', status: 'succeeded', kind: 'protocol',
    created_at: '2026-12-08T12:00:00Z', role: 'experiment',
  }
  const b = {
    run_id: 'race_b', name: 'Race B', status: 'succeeded', kind: 'protocol',
    created_at: '2026-12-08T12:01:00Z', role: 'experiment',
  }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [b, a] } as never)
  const pending: Record<string, (value: any) => void> = {}
  vi.mocked(getExperimentRun).mockImplementation((id: string) =>
    new Promise(resolve => { pending[id] = resolve }) as never)

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Race A'))
  const rows = Array.from(document.body.querySelectorAll('.run-row'))
  const rowA = rows.find(row => row.textContent?.includes('Race A'))
  const rowB = rows.find(row => row.textContent?.includes('Race B'))
  rowA!.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  rowB!.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  expect(Object.keys(pending).sort()).toEqual(['race_a', 'race_b'])

  pending['race_b']!({ data: { ...b, plan: { name: 'B detail' } } })
  await flushPromises()
  pending['race_a']!({ data: { ...a, plan: { name: 'A detail' } } })
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('B detail'))
  expect(document.body.textContent).not.toContain('A detail')
})

it('compares later steps of a multi-step plan', async () => {
  const make = (id: string, time: string) => ({
    run_id: id, name: id, status: 'succeeded', kind: 'protocol',
    created_at: time, role: 'experiment', task_id: 'steps-task',
  })
  const runs = [
    make('multi_a', '2026-12-08T12:00:00Z'),
    make('multi_b', '2026-12-08T12:05:00Z'),
    make('multi_c', '2026-12-08T12:10:00Z'),
  ]
  const steps: Record<string, { target_c: number }[]> = {
    multi_a: [{ target_c: 40 }, { target_c: 55 }],
    multi_b: [{ target_c: 40 }, { target_c: 55 }],
    multi_c: [{ target_c: 40 }, { target_c: 65 }],
  }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [...runs] } as never)
  vi.mocked(getExperimentRun).mockImplementation(async id => ({
    data: { ...runs.find(run => run.run_id === id), plan: { spec: { steps: steps[id] } } },
  }) as never)

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('steps-task'))
  document.body.querySelector('.task-row')?.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Runs (3)'))
  const text = document.body.textContent || ''
  expect(text).toContain('same parameters')
  expect(text).toContain('step2.target_c: 55 → 65')
})

it('compares a changed hold deadline in a multi-step plan', async () => {
  const make = (id: string, time: string) => ({
    run_id: id, name: id, status: 'succeeded', kind: 'protocol',
    created_at: time, role: 'experiment', task_id: 'hold-task',
  })
  const runs = [
    make('hold_a', '2026-12-08T12:00:00Z'),
    make('hold_b', '2026-12-08T12:05:00Z'),
  ]
  const steps: Record<string, any[]> = {
    hold_a: [
      { type: 'hold_temp', target_c: 40, until: { max_sec: 60 } },
      { type: 'hold_temp', target_c: 45, until: { max_sec: 60 } },
    ],
    hold_b: [
      { type: 'hold_temp', target_c: 40, until: { max_sec: 60 } },
      { type: 'hold_temp', target_c: 45, until: { max_sec: 120 } },
    ],
  }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [...runs] } as never)
  vi.mocked(getExperimentRun).mockImplementation(async id => ({
    data: { ...runs.find(run => run.run_id === id), plan: { spec: { steps: steps[id] } } },
  }) as never)

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('hold-task'))
  document.body.querySelector('.task-row')?.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Runs (2)'))
  expect(document.body.textContent).toContain('step2.until.max_sec: 60 → 120')
})

it('compares a changed step type in a multi-step plan', async () => {
  const make = (id: string, time: string) => ({
    run_id: id, name: id, status: 'succeeded', kind: 'protocol',
    created_at: time, role: 'experiment', task_id: 'type-task',
  })
  const runs = [
    make('type_a', '2026-12-08T12:00:00Z'),
    make('type_b', '2026-12-08T12:05:00Z'),
  ]
  const steps: Record<string, any[]> = {
    type_a: [
      { type: 'hold_temp', target_c: 40, until: { max_sec: 60 } },
      { type: 'hold_temp', target_c: 55, until: { max_sec: 60 } },
    ],
    type_b: [
      { type: 'hold_temp', target_c: 40, until: { max_sec: 60 } },
      { type: 'ramp_temp', target_c: 55, until: { max_sec: 60 } },
    ],
  }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [...runs] } as never)
  vi.mocked(getExperimentRun).mockImplementation(async id => ({
    data: { ...runs.find(run => run.run_id === id), plan: { spec: { steps: steps[id] } } },
  }) as never)

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('type-task'))
  document.body.querySelector('.task-row')?.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Runs (2)'))
  expect(document.body.textContent).toContain('step2.type: hold_temp → ramp_temp')
})

it('deletes a finished run and disables delete for an active one', async () => {
  const active = { ...SUMMARY, run_id: 'run_active', name: 'Active run', status: 'running' }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [active, SUMMARY] } as never)
  vi.mocked(getExperimentRun).mockResolvedValue({ data: DETAIL } as never)
  vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as never)
  vi.mocked(deleteExperimentRun).mockResolvedValue({
    data: { status: 'deleted', run_id: SUMMARY.run_id },
  } as never)

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Active run'))
  const entries = Array.from(document.body.querySelectorAll('.runs-list .run-entry'))
  const activeEntry = entries.find(node => node.textContent?.includes('Active run'))!
  const doneEntry = entries.find(node => node.textContent?.includes(SUMMARY.name))!
  const activeTrash = activeEntry.querySelector('.row-action') as HTMLButtonElement
  expect(activeTrash.disabled).toBe(true)
  expect(activeTrash.title).toContain('finish')

  const trash = doneEntry.querySelector('.row-action') as HTMLElement
  expect(trash).not.toBeNull()
  trash.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(deleteExperimentRun).toHaveBeenCalledWith(SUMMARY.run_id))
})

it('deletes every attempt from a repeated experiment group', async () => {
  const make = (id: string, time: string) => ({
    run_id: id, name: `Attempt ${id}`, status: 'succeeded', kind: 'protocol',
    created_at: time, role: 'experiment', task_id: 'repeat-task',
  })
  const first = make('rep_a', '2026-12-08T12:00:00Z')
  const second = make('rep_b', '2026-12-08T12:05:00Z')
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [second, first] } as never)
  vi.mocked(getExperimentRun).mockImplementation(async id => ({
    data: [first, second].find(run => run.run_id === id),
  }) as never)
  vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as never)
  vi.mocked(deleteExperimentRun).mockResolvedValue({ data: { status: 'deleted' } } as never)

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('repeat-task'))
  const trash = document.body.querySelector('.group-entry .row-action') as HTMLButtonElement
  expect(trash).not.toBeNull()
  expect(trash.disabled).toBe(false)
  trash.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(deleteExperimentRun).toHaveBeenCalledTimes(2))
  expect(deleteExperimentRun).toHaveBeenCalledWith('rep_a')
  expect(deleteExperimentRun).toHaveBeenCalledWith('rep_b')
})

it('names a request group after the message and filters to the open chat', async () => {
  const run = (id: string, time: string, extra: Record<string, unknown>) => ({
    run_id: id, name: `Run ${id}`, status: 'succeeded', kind: 'protocol',
    created_at: time, role: 'experiment', ...extra,
  })
  const request = { task_id: 'req-t1', task_title: 'Find the minimum power for 50 °C', session_id: 'web-a' }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [
    run('p1', '2026-12-10T01:15:00Z', request),
    run('p2', '2026-12-10T01:25:00Z', { ...request, status: 'failed' }),
    run('other', '2026-12-10T01:30:00Z', { session_id: 'web-b' }),
  ] } as never)
  vi.mocked(getExperimentRun).mockResolvedValue({ data: {} } as never)

  const wrapper = mount(ActivityPanel, {
    attachTo: document.body,
    props: { modelValue: true, sessionId: 'web-a' },
    global: { plugins: [ElementPlus] },
  })
  await vi.waitFor(() => expect(document.body.textContent).toContain('Find the minimum power for 50 °C'))
  const header = document.body.querySelector('.task-row')
  expect(header?.textContent).toContain('2 runs')
  // One failed run marks the whole request; a finished run has no label.
  expect(header?.querySelector('.status-dot')?.classList.contains('status-failed')).toBe(true)
  expect(document.body.textContent).not.toContain('Run other')
  expect(document.body.textContent).not.toContain('Repeated experiment')

  const all = [...document.body.querySelectorAll('.filter-btn')].find(b => b.textContent === 'All') as HTMLButtonElement
  all.click()
  await flushPromises()
  expect(document.body.textContent).toContain('Run other')
  wrapper.unmount()
})

it('deletes a draft campaign through the campaign API', async () => {
  const campaign = {
    run_id: 'campaign_1', name: 'Sweep', status: 'draft', kind: 'campaign',
    created_at: '2026-12-08T12:00:00Z', campaign_id: 'campaign_1',
  }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [campaign] } as never)
  vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as never)
  vi.mocked(deleteCampaign).mockResolvedValue({ data: { status: 'deleted' } } as never)

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Sweep'))
  const trash = document.body.querySelector('.runs-list .row-action') as HTMLElement
  trash.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(deleteCampaign).toHaveBeenCalledWith('campaign_1'))
})

const CAMPAIGN_ROW = {
  run_id: 'campaign_9', name: 'Hottest safe plate', status: 'running', kind: 'campaign',
  created_at: '2026-12-09T10:00:00Z', campaign_id: 'campaign_9',
}
const CANDIDATE_ROW = {
  run_id: 'protocol_60', name: 'Candidate 60 °C', status: 'succeeded', kind: 'protocol',
  created_at: '2026-12-09T10:01:00Z', campaign_id: 'campaign_9', parent_run_id: 'campaign_9',
}
const at = (minute: number) => `2026-12-09T10:${String(minute).padStart(2, '0')}:00.000+00:00`
const CAMPAIGN_ITEMS = [
  { id: 'run_event:1', at: at(0), source: 'run_event', kind: 'created', title: 'Created', summary: '' },
  { id: 'run_event:2', at: at(0), source: 'run_event', kind: 'approved', title: 'Approved', summary: '' },
  { id: 'run_event:3', at: at(0), source: 'run_event', kind: 'started', title: 'Started', summary: '' },
  { id: 'agent_event:1', at: at(1), source: 'agent_event', kind: 'campaign_decision', title: 'Agent woken: next candidate',
    summary: 'waiting_for_first_candidate · agent handled it', session_id: 'web-1' },
  { id: 'run_event:4', at: at(1), source: 'run_event', kind: 'candidate_submitted', title: 'Candidate submitted',
    summary: 'target_c=60 · middle of the range first', actor: 'agent' },
  { id: 'run_event:5', at: at(2), source: 'run_event', kind: 'started', title: 'Started', summary: '',
    run_id: 'protocol_60', run_name: 'Candidate 60 °C' },
  { id: 'note:1', at: at(5), source: 'note', kind: 'note', title: 'Note: Candidate 60 °C',
    summary: 'accept: held within 1 °C', run_id: 'protocol_60', actor: 'protocol' },
  { id: 'run_event:6', at: at(5), source: 'run_event', kind: 'finished', title: 'Finished',
    summary: 'succeeded', run_id: 'protocol_60', run_name: 'Candidate 60 °C' },
  { id: 'run_event:7', at: at(6), source: 'run_event', kind: 'candidate_observed', title: 'Candidate observed', summary: 'final_temp_c=59.6' },
  { id: 'run_event:8', at: at(7), source: 'run_event', kind: 'completed', title: 'Completed', summary: 'budget used' },
]

it('shows the whole campaign process on its timeline: what, why and what came of it', async () => {
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [CANDIDATE_ROW, { ...CAMPAIGN_ROW, status: 'succeeded' }] } as never)
  vi.mocked(getCampaign).mockResolvedValue({ data: { ...CAMPAIGN_ROW, status: 'completed', manifest: {}, candidates: [] } } as never)
  vi.mocked(getExperimentRun).mockResolvedValue({ data: { ...CANDIDATE_ROW, plan: { name: 'Candidate 60 °C' } } } as never)
  vi.mocked(getActivity).mockImplementation(async (kind: string) => ({ data: {
    scope: { campaign_id: 'campaign_9', status: 'completed', name: 'Hottest safe plate' },
    items: kind === 'campaign' ? CAMPAIGN_ITEMS : [], total: CAMPAIGN_ITEMS.length,
  } }) as never)

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Hottest safe plate'))
  const campaignRow = Array.from(document.body.querySelectorAll('.run-row'))
    .find(row => row.textContent?.includes('Hottest safe plate'))!
  campaignRow.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.querySelectorAll('.timeline-item').length).toBe(CAMPAIGN_ITEMS.length))

  expect(getActivity).toHaveBeenCalledWith('campaign', 'campaign_9')
  const titles = Array.from(document.body.querySelectorAll('.timeline-title')).map(n => n.textContent)
  expect(titles).toEqual(CAMPAIGN_ITEMS.map(item => item.title))
  const text = document.body.querySelector('.activity-timeline')?.textContent || ''
  expect(text).toContain('middle of the range first')   // why
  expect(text).toContain('accept: held within 1 °C')     // what it concluded
  expect(text).toContain('agent handled it')            // what came of the wake-up
  // Times read from the start; the wall clock is in the tooltip.
  const times = Array.from(document.body.querySelectorAll('.timeline-time')).map(n => n.textContent)
  expect(times[0]).toBe('+0s')
  expect(times.at(-1)).toBe('+7m 00s')
  expect(text).toContain('Started 2026-12-09')
  // Activity sits over the chat: no links back into it.
  expect(document.body.querySelectorAll('.activity-timeline .chat-link').length).toBe(0)
  // A finished campaign offers no steering controls.
  expect(document.body.querySelector('.timeline-controls button')).toBeNull()

  // Run chips jump to the candidate run, whose own timeline loads.
  const chip = document.body.querySelector('.run-chip') as HTMLElement
  expect(chip.textContent).toContain('Candidate 60 °C')
  chip.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(getActivity).toHaveBeenCalledWith('run', 'protocol_60'))
})

it('pauses, takes over and hands back a running campaign from the timeline', async () => {
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [CAMPAIGN_ROW] } as never)
  vi.mocked(getCampaign).mockResolvedValue({ data: { ...CAMPAIGN_ROW, manifest: {}, candidates: [] } } as never)
  vi.mocked(campaignAction).mockResolvedValue({ data: {} } as never)
  let scope: any = { campaign_id: 'campaign_9', status: 'running' }
  vi.mocked(getActivity).mockImplementation(async () => ({ data: { scope, items: CAMPAIGN_ITEMS.slice(0, 3), total: 3 } }) as never)
  vi.mocked(takeOver).mockImplementation(async () => {
    scope = { ...scope, status: 'paused', operator_control: { by: 'web', at: at(9) } }
    return { data: {} } as never
  })
  vi.mocked(handBack).mockImplementation(async () => {
    scope = { campaign_id: 'campaign_9', status: 'running', operator_control: null }
    return { data: {} } as never
  })
  const button = (label: string) => Array.from(document.body.querySelectorAll('.timeline-controls button'))
    .find(node => node.textContent?.trim() === label) as HTMLButtonElement | undefined

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Hottest safe plate'))
  document.body.querySelector('.run-row')?.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(button('Take over')).toBeDefined())
  expect(document.body.textContent).toContain('Agent driving')
  expect(button('Pause')).toBeDefined()
  expect(button('Stop')).toBeDefined()

  button('Pause')!.click()
  await flushPromises()
  expect(campaignAction).toHaveBeenCalledWith('campaign_9', 'pause')

  button('Take over')!.click()
  await flushPromises()
  expect(takeOver).toHaveBeenCalledWith('campaign', 'campaign_9')
  await vi.waitFor(() => expect(document.body.textContent).toContain('Operator in control'))
  expect(button('Resume')).toBeUndefined()   // resuming means handing back
  expect(button('Take over')).toBeUndefined()

  button('Hand back')!.click()
  await flushPromises()
  expect(handBack).toHaveBeenCalledWith('campaign', 'campaign_9')
  await vi.waitFor(() => expect(document.body.textContent).toContain('Agent driving'))
})

it('steers a running protocol run through its command endpoint and shows a refusal', async () => {
  const run = { ...SUMMARY, run_id: 'protocol_live', name: 'Live protocol', status: 'running', kind: 'protocol' }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [run] } as never)
  vi.mocked(getExperimentRun).mockResolvedValue({ data: { ...run, plan: { name: run.name } } } as never)
  vi.mocked(getActivity).mockResolvedValue({ data: { scope: { run_id: run.run_id, status: 'running' }, items: [], total: 0 } } as never)
  vi.mocked(runCommand).mockRejectedValueOnce({ response: { data: { detail: 'run is not running' } } })

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Live protocol'))
  document.body.querySelector('.run-row')?.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Agent driving'))
  const stop = Array.from(document.body.querySelectorAll('.timeline-controls button'))
    .find(node => node.textContent?.trim() === 'Stop') as HTMLButtonElement
  stop.click()
  await flushPromises()
  expect(runCommand).toHaveBeenCalledWith('protocol_live', 'stop')
  await vi.waitFor(() => expect(document.body.querySelector('.timeline-error')?.textContent).toContain('run is not running'))
})

it('shows one timeline for a request, a live row while it runs, and links back to the chat', async () => {
  const request = { task_id: 'req-t1', task_title: 'Find the minimum power for 50 °C', session_id: 'web-a', role: 'experiment' }
  const first = { run_id: 'protocol_r1', name: 'Run 1', status: 'succeeded', kind: 'protocol', created_at: at(0), ...request }
  const second = { run_id: 'protocol_r2', name: 'Run 2', status: 'running', kind: 'protocol', created_at: at(5), ...request }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [second, first] } as never)
  vi.mocked(getExperimentRun).mockImplementation(async id => ({
    data: { ...(id === first.run_id ? first : second), plan: { name: 'Run', session_id: 'web-a' }, events: [] },
  }) as never)
  vi.mocked(getActivity).mockImplementation(async (kind: string) => ({ data: {
    scope: { task_id: 'req-t1', status: 'running', name: request.task_title, session_id: 'web-a' },
    items: kind === 'task' ? [
      { id: 'run_event:1', at: at(0), source: 'run_event', kind: 'started', title: 'Started',
        summary: 'heat/cool loop', run_id: 'protocol_r1', run_name: 'Run 1',
        merged: [{ run_id: 'loop_r1', label: 'heat/cool loop' }] },
      { id: 'measurement:protocol_r1:target_reached', at: at(3), source: 'measurement', kind: 'target_reached',
        title: 'Reached 50 °C', summary: 'after 3m 0s', run_id: 'protocol_r1', run_name: 'Run 1' },
      { id: 'agent_event:1', at: at(4), source: 'agent_event', kind: 'finished', title: 'Agent replied',
        summary: '50 °C reached; trying 4 W next.', run_id: 'protocol_r1', run_name: 'Run 1', session_id: 'web-a', status: 'acked' },
      { id: 'run_event:2', at: at(5), source: 'run_event', kind: 'started', title: 'Started', summary: '',
        run_id: 'protocol_r2', run_name: 'Run 2' },
    ] : [],
    total: 4,
  } }) as never)

  const wrapper = mount(ActivityPanel, {
    attachTo: document.body,
    props: { modelValue: true, sessionId: 'web-a' },
    global: { plugins: [ElementPlus] },
  })
  await vi.waitFor(() => expect(document.body.querySelector('.task-row')).not.toBeNull())
  document.body.querySelector('.task-row')!.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(getActivity).toHaveBeenCalledWith('task', 'req-t1'))
  await vi.waitFor(() => expect(document.body.textContent).toContain('Reached 50 °C'))

  const timeline = document.body.querySelector('.activity-timeline')!
  // Each item names its run; folded child runs are chips too.
  const chips = Array.from(timeline.querySelectorAll('.run-chip')).map(n => n.textContent)
  expect(chips).toEqual(['Run 1', 'heat/cool loop', 'Run 1', 'Run 1', 'Run 2'])
  expect(timeline.querySelector('.source-measurement')).not.toBeNull()
  expect(timeline.textContent).toContain('50 °C reached; trying 4 W next.')
  // A request is steered run by run: no controls, but a live row.
  expect(timeline.querySelector('.timeline-controls button')).toBeNull()
  expect(timeline.querySelector('.live-item')?.textContent).toContain('Running')
  // Activity sits over the chat: no links back into it.
  expect(timeline.querySelector('.chat-link')).toBeNull()
  wrapper.unmount()
})

it('opens on the run a chat link names', async () => {
  const run = { run_id: 'protocol_x', name: 'Linked run', status: 'succeeded', kind: 'protocol',
    created_at: at(0), role: 'experiment', session_id: 'web-a' }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [run] } as never)
  vi.mocked(getExperimentRun).mockResolvedValue({ data: { ...run, plan: { name: run.name, session_id: 'web-a' }, events: [] } } as never)

  const wrapper = mount(ActivityPanel, {
    attachTo: document.body,
    props: { modelValue: false, sessionId: 'web-a', focusRunId: 'protocol_x' },
    global: { plugins: [ElementPlus] },
  })
  await wrapper.setProps({ modelValue: true })
  await vi.waitFor(() => expect(document.body.querySelector('.result-card')).not.toBeNull())
  expect(document.body.querySelector('.run-entry.active')?.textContent).toContain('Linked run')
  expect(document.body.querySelector('.result-card button')).toBeNull()
  wrapper.unmount()
})

it('shows the per-round facts a loop recorded', async () => {
  const run = { run_id: 'protocol_loop', name: '3 cycles 50 to 35 °C', status: 'succeeded', kind: 'protocol',
    created_at: at(0), role: 'experiment' }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [run] } as never)
  vi.mocked(getExperimentRun).mockResolvedValue({ data: { ...run, plan: { name: run.name }, events: [],
    science: { observed: { rounds_done: 2, total_rounds: 2, rounds: [
      { round: 1, start_temp_c: 33.6, peak_temp_c: 51.4, peak_at_sec: 40, heat_sec: 40,
        mean_heat_power_w: 7.28, heat_target_c: 50, heat_target_reached_at_sec: 30, end_temp_c: 34.9 },
      { round: 2, start_temp_c: 34.8, peak_temp_c: 36.8, peak_at_sec: 180, heat_sec: 180,
        mean_heat_power_w: 0.9, heat_target_c: 50, end_temp_c: 35.1 },
    ] } } } } as never)

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('3 cycles 50 to 35 °C'))
  document.body.querySelector('.run-row')!.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.querySelectorAll('.round-table tbody tr').length).toBe(2))
  const rows = Array.from(document.body.querySelectorAll('.round-table tbody tr')).map(r => r.textContent)
  expect(rows[0]).toContain('51.4 °C')
  expect(rows[0]).toContain('50 °C at 30s')
  expect(rows[1]).toContain('50 °C not reached')
  expect(rows[1]).toContain('0.9 W')
})

it('shows one batch as plain data with a target line and grouped details', async () => {
  const run = { run_id: 'protocol_one', name: 'Cu plate 45 °C', status: 'succeeded', kind: 'protocol',
    created_at: '2026-12-09T10:00:00Z', updated_at: '2026-12-09T10:01:48Z', role: 'experiment',
    linked_runs: [{ kind: 'target', run_id: '20261210_101815' }] }
  vi.mocked(listExperimentRuns).mockResolvedValue({ data: [run] } as never)
  vi.mocked(getExperimentRun).mockResolvedValue({ data: { ...run, events: [], output: { state: 'unknown' },
    plan: { name: run.name, plan_id: 'plan_x', source: 'lab.controlled_heat()' },
    observations: [
      { name: 'controlled_heat', value: { run_id: '20261210_101815', control_tuning: { kp: 0.02 } } },
      { name: 'science', value: { observed: { target_c: 45 } } },
      { name: 'plate_resistance', value: 27.3, unit: 'ohm' },
    ],
    science: { observed: { target_c: 45, reached_at_sec: 62.3, peak_temp_c: 47.8, peak_at_sec: 66.3 },
      uncertainty: 1.45 } } } as never)
  vi.mocked(getBatchMeasurements).mockResolvedValue(
    { data: { batch_id: '20261210_101815', points: [[0, 22], [60, 44.5], [66, 47.8], [100, 45]] } } as never)

  render()
  await vi.waitFor(() => expect(document.body.textContent).toContain('Cu plate 45 °C'))
  document.body.querySelector('.run-row')!.dispatchEvent(new MouseEvent('click', { bubbles: true }))
  await flushPromises()
  await vi.waitFor(() => expect(document.body.querySelector('.temp-chart polyline')).not.toBeNull())
  const svg = document.body.querySelector('.temp-chart')!
  expect(svg.querySelector('.target')).not.toBeNull()
  expect(svg.textContent).toContain('target 45 °C')
  expect(svg.textContent).toContain('1m 40s')
  // A single batch is not a choice: plain text, no chart button, no batch id in the title.
  const row = document.body.querySelector('.execution-row')!
  expect(row.querySelector('button.batch-pick')).toBeNull()
  expect(row.textContent).toContain('Download CSV')
  expect(document.body.querySelector('.detail-card .card-title')?.textContent).not.toContain('20261210_101815')
  // One time format; no internal fields; raw data folded at the bottom.
  const result = document.body.querySelector('.result-card')!.textContent
  expect(result).toContain('1m 02s')
  expect(result).toContain('1m 48s')
  const labels = Array.from(document.body.querySelectorAll('.detail-group .block-label')).map(n => n.textContent)
  expect(labels).toEqual(['Settings', 'Data', 'Record'])
  expect(result).toContain('± 1.45 °C')
  // A value the protocol recorded is a result; the bookkeeping copies are not shown.
  expect(result).toContain('plate_resistance')
  expect(result).toContain('27.3 ohm')
  const text = document.body.textContent || ''
  expect(text).not.toContain('Final output')
  expect(text).not.toContain('control_tuning')
  expect(text).not.toContain('Observations')
  expect(Array.from(document.body.querySelectorAll('.nested-details summary')).map(n => n.textContent))
    .toEqual(['Protocol source'])
  expect(text).toContain('Download full record (JSON)')
})
