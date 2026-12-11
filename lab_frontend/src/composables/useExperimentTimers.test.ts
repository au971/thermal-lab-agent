import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useExperimentTimers } from './useExperimentTimers'

describe('useExperimentTimers', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('setTimer registers an interval, clearTimer clears it', () => {
    const t = useExperimentTimers()
    const fn = vi.fn()
    t.setTimer('runTimer', fn, 1000)
    vi.advanceTimersByTime(3000)
    expect(fn).toHaveBeenCalledTimes(3)

    t.clearTimer('runTimer')
    vi.advanceTimersByTime(3000)
    expect(fn).toHaveBeenCalledTimes(3)
  })

  it('setTimeoutTimer registers a one-shot timeout', () => {
    const t = useExperimentTimers()
    const fn = vi.fn()
    t.setTimeoutTimer('heatTimer', fn, 5000)
    vi.advanceTimersByTime(5000)
    expect(fn).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(5000)
    expect(fn).toHaveBeenCalledTimes(1)
  })

  it('clearAllTimers clears all timers', () => {
    const t = useExperimentTimers()
    const fn1 = vi.fn()
    const fn2 = vi.fn()
    t.setTimer('a', fn1, 1000)
    t.setTimeoutTimer('b', fn2, 2000)
    t.clearAllTimers()
    vi.advanceTimersByTime(5000)
    expect(fn1).not.toHaveBeenCalled()
    expect(fn2).not.toHaveBeenCalled()
  })

  it('setTimer with the same key clears the old one first', () => {
    const t = useExperimentTimers()
    const fn1 = vi.fn()
    const fn2 = vi.fn()
    t.setTimer('experimentTimer', fn1, 1000)
    t.setTimer('experimentTimer', fn2, 1000)
    vi.advanceTimersByTime(2000)
    expect(fn1).not.toHaveBeenCalled()
    expect(fn2).toHaveBeenCalledTimes(2)
  })

  it('timers getter returns the raw handle', () => {
    const t = useExperimentTimers()
    const handle = t.setTimer('experimentTimer', () => {}, 1000)
    expect(t.timers.experimentTimer).toBe(handle)
  })

  it('timers setter clears when assigned null', () => {
    const t = useExperimentTimers()
    const fn = vi.fn()
    t.timers.experimentTimer = setInterval(fn, 1000) as never
    expect(t.timers.experimentTimer).not.toBeNull()

    t.timers.experimentTimer = null
    expect(t.timers.experimentTimer).toBeNull()
    vi.advanceTimersByTime(2000)
    expect(fn).not.toHaveBeenCalled()
  })
})
