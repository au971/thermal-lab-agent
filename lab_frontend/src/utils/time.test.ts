import { describe, it, expect } from 'vitest'
import { parseToSeconds, formatCompactDuration, formatElapsed, parseClock, formatDuration } from './time'

describe('time utils', () => {
  it('parseToSeconds parses m/s format', () => {
    expect(parseToSeconds('1 m 30 s')).toBe(90)
    expect(parseToSeconds('45 s')).toBe(45)
    expect(parseToSeconds('2 m')).toBe(120)
  })

  it('parseToSeconds parses plain numbers and empty values', () => {
    expect(parseToSeconds(90)).toBe(90)
    expect(parseToSeconds('')).toBe(0)
    expect(parseToSeconds(null)).toBe(0)
  })

  it('formatCompactDuration formats with spaces', () => {
    expect(formatCompactDuration(90)).toBe('1 m 30 s')
    expect(formatCompactDuration(60)).toBe('1 m')
    expect(formatCompactDuration(45)).toBe('45 s')
  })

  it('formatElapsed handles whole-minute intervals', () => {
    expect(formatElapsed(0, 60)).toBe('0 m')
    expect(formatElapsed(90)).toBe('1 m 30 s')
  })

  it('parseClock parses HH:MM:SS', () => {
    expect(parseClock('13:03:30')).toBe(13 * 3600 + 3 * 60 + 30)
    expect(parseClock('13:03')).toBe(13 * 3600 + 3 * 60)
  })

  it('formatDuration formats without spaces', () => {
    expect(formatDuration(90)).toBe('1m 30s')
    expect(formatDuration(60)).toBe('1m')
    expect(formatDuration(45)).toBe('45s')
  })
})
