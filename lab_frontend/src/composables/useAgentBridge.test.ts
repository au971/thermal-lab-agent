import { expect, it } from 'vitest'
import { runEventPrompt } from './useAgentBridge'

it('turns an anomaly run event into a same-session agent prompt', () => {
  const prompt = runEventPrompt({
    run_id: 'loop_20261208_120000', event: 'awaiting_operator',
    message: 'cooling below 30 °C', needs_agent: true,
  })
  expect(prompt).toContain('loop_20261208_120000')
  expect(prompt).toContain('tool_runs(action="continue")')
  expect(prompt).toContain('Do not ask the user')
})

it('turns a finished run event into a reporting prompt', () => {
  const prompt = runEventPrompt({
    run_id: 'protocol_20261208_120000_123', event: 'finished',
    status: 'failed', reason: 'OCR invalid', needs_agent: true,
  })
  expect(prompt).toContain('status failed')
  expect(prompt).toContain('diagnose')
})

it('turns a campaign decision event into a goal prompt', () => {
  const prompt = runEventPrompt({
    event: 'campaign_decision', campaign_id: 'campaign_1', campaign_name: 'Sweep',
    run_id: 'run_1', run_status: 'succeeded', remaining_runs: 3, needs_agent: true,
  })
  expect(prompt).toContain('campaign_1')
  expect(prompt).toContain('3 run(s) left')
  expect(prompt).toContain('tool_campaign(action="submit"')
  expect(prompt).toContain('inside the approved manifest budget')
})

it('includes the recorded conclusion in a finished prompt', () => {
  const prompt = runEventPrompt({
    run_id: 'protocol_1', event: 'finished', status: 'succeeded',
    reason: 'Protocol completed.',
    conclusion: { action: 'inconclusive', reason: 'target time not recorded' },
    needs_agent: true,
  })
  expect(prompt).toContain('Conclusion: inconclusive')
  expect(prompt).toContain('target time not recorded')
})
