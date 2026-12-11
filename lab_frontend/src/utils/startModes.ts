const monitoringMode = 'Start VLM Only'
const deviceModes = {
  [monitoringMode]: [],
  'Start with DC': ['DC'],
  'Start with Laser': ['Laser'],
  'Start with Both': ['DC', 'Laser'],
} satisfies Record<string, string[]>

export function selectedDevices(mode: string) {
  const devices: readonly string[] = deviceModes[manualMode(mode)]
  return { DC: devices.includes('DC'), Laser: devices.includes('Laser') }
}

export function manualMode(mode: string) {
  return Object.hasOwn(deviceModes, mode) ? mode as keyof typeof deviceModes : monitoringMode
}

export function toggleDevice(mode: string, device: 'DC' | 'Laser') {
  const selected = selectedDevices(mode)
  selected[device] = !selected[device]
  if (selected.DC && selected.Laser) return 'Start with Both'
  if (selected.DC) return 'Start with DC'
  return selected.Laser ? 'Start with Laser' : monitoringMode
}

export function deviceLabel(mode: string) {
  return deviceModes[manualMode(mode)].join(' + ')
}
