import { describe, expect, it } from 'vitest'
import { AGENT_URL, BACKEND_URL, resolveServiceUrl } from './endpoints'
import { resolveEndpoints } from '../../../shared/endpoints.mjs'

describe('service endpoints', () => {
  it('come from the shared endpoint source', () => {
    const shared = resolveEndpoints()
    expect(new URL(BACKEND_URL).port).toBe(new URL(shared.backend_url).port)
    expect(new URL(AGENT_URL).port).toBe(new URL(shared.agent_url).port)
  })

  it('replace a loopback host with the page host for LAN access', () => {
    expect(resolveServiceUrl('http://127.0.0.1:8000', '192.168.1.20')).toBe('http://192.168.1.20:8000')
    expect(resolveServiceUrl('http://localhost:3000/', 'lab-pc')).toBe('http://lab-pc:3000')
    expect(resolveServiceUrl('http://127.0.0.1:8000', '[::1]')).toBe('http://[::1]:8000')
  })

  it('keep an explicit non-loopback host and an empty page host', () => {
    expect(resolveServiceUrl('http://10.0.0.5:9000', 'lab-pc')).toBe('http://10.0.0.5:9000')
    expect(resolveServiceUrl('http://127.0.0.1:8000', '')).toBe('http://127.0.0.1:8000')
  })
})
