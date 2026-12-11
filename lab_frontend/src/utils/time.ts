
export const parseToSeconds = (val: any) => {
  if (val === null || val === undefined) return 0
  if (typeof val === 'number') return val

  const str = String(val).trim()
  let total = 0
  const mMatch = str.match(/(\d+)\s*m/i)
  const sMatch = str.match(/(\d+)\s*s/i)

  if (mMatch || sMatch) {
    if (mMatch) total += parseInt(mMatch[1], 10) * 60
    if (sMatch) total += parseInt(sMatch[1], 10)
    return total
  }

  const num = Number(str)
  return isNaN(num) ? 0 : num
}

export const formatCompactDuration = (secondsVal: any) => {
  const totalSeconds = Math.max(0, Math.round(Number(secondsVal) || 0))
  const m = Math.floor(totalSeconds / 60)
  const r = totalSeconds % 60
  if (m > 0 && r > 0) return `${m} m ${r} s`
  if (m > 0) return `${m} m`
  return `${r} s`
}

export const formatDurationStr = (totalSec: any) => formatCompactDuration(totalSec)

export const formatElapsed = (secondsVal: any, interval = 0) => {
  if (secondsVal === undefined || secondsVal === null || isNaN(secondsVal)) return '0 s'
  const totalSeconds = Math.round(Number(secondsVal) || 0)
  if (totalSeconds === 0 && interval > 0 && interval % 60 === 0) return '0 m'
  return formatCompactDuration(secondsVal)
}

export const parseClock = (str: any) => {
  if (!str) return 0
  const m = String(str).match(/(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?/)
  if (!m) return 0
  return (parseInt(m[1], 10) * 3600) + (parseInt(m[2], 10) * 60) + (parseInt(m[3] || '0', 10))
}

export const formatDuration = (totalSec: any) => {
  const m = Math.floor(totalSec / 60)
  const s = totalSec % 60
  if (m > 0 && s > 0) return `${m}m ${s}s`
  if (m > 0) return `${m}m`
  return `${s}s`
}

export function formatLocalTime(value: string, withSeconds = false) {
  const date = new Date(value)
  if (!value || Number.isNaN(date.getTime())) return value || '—'
  const twoDigits = (number: number) => String(number).padStart(2, '0')
  return `${date.getFullYear()}-${twoDigits(date.getMonth() + 1)}-${twoDigits(date.getDate())} ${twoDigits(date.getHours())}:${twoDigits(date.getMinutes())}${withSeconds ? ':' + twoDigits(date.getSeconds()) : ''}`
}
