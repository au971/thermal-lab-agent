
export type TimerHandle = ReturnType<typeof setInterval> | ReturnType<typeof setTimeout>

type TimerKind = 'interval' | 'timeout'

interface TimerEntry {
  handle: TimerHandle
  kind: TimerKind
}

export interface ExperimentTimerAccessors {
  experimentTimer: TimerHandle | null
  heatTimer: TimerHandle | null
  coolTimer: TimerHandle | null
}

export function useExperimentTimers() {
  const registry = new Map<string, TimerEntry>()

  const clearEntry = (key: string) => {
    const entry = registry.get(key)
    if (!entry) return
    if (entry.kind === 'interval') clearInterval(entry.handle)
    else clearTimeout(entry.handle)
    registry.delete(key)
  }

  const setTimer = (key: string, fn: () => void, intervalMs: number) => {
    clearEntry(key)
    const handle = setInterval(fn, intervalMs)
    registry.set(key, { handle, kind: 'interval' })
    return handle
  }

  const setTimeoutTimer = (key: string, fn: () => void, delayMs: number) => {
    clearEntry(key)
    const handle = setTimeout(fn, delayMs)
    registry.set(key, { handle, kind: 'timeout' })
    return handle
  }

  const clearTimer = (key: string) => clearEntry(key)

  const clearAllTimers = () => {
    for (const key of Array.from(registry.keys())) clearEntry(key)
  }

  const timers: ExperimentTimerAccessors = {
    get experimentTimer() { return registry.get('experimentTimer')?.handle ?? null },
    set experimentTimer(v: TimerHandle | null) {
      if (v == null) clearEntry('experimentTimer')
      else registry.set('experimentTimer', { handle: v, kind: 'interval' })
    },
    get heatTimer() { return registry.get('heatTimer')?.handle ?? null },
    set heatTimer(v: TimerHandle | null) {
      if (v == null) clearEntry('heatTimer')
      else registry.set('heatTimer', { handle: v, kind: 'timeout' })
    },
    get coolTimer() { return registry.get('coolTimer')?.handle ?? null },
    set coolTimer(v: TimerHandle | null) {
      if (v == null) clearEntry('coolTimer')
      else registry.set('coolTimer', { handle: v, kind: 'timeout' })
    }
  }

  return {
    timers,
    setTimer,
    setTimeoutTimer,
    clearTimer,
    clearAllTimers
  }
}
