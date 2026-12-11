/**
 * Backend and agent base URLs for the browser.
 *
 * The values come from the single endpoint source (shared/endpoints.json,
 * overridable in config.local.json or LAB_BACKEND_URL / LAB_AGENT_URL), injected
 * by Vite at build time. A loopback host is replaced by the page's own host so
 * the console keeps working when it is opened from another machine on the LAN.
 */

declare const __LAB_ENDPOINTS__: { backend_url: string; agent_url: string }

const LOOPBACK = new Set(['127.0.0.1', 'localhost', '[::1]', '::1'])

export function resolveServiceUrl(configured: string, pageHost?: string): string {
  const url = new URL(configured)
  const host = pageHost ?? (typeof window !== 'undefined' ? window.location.hostname : '')
  if (host && LOOPBACK.has(url.hostname)) url.hostname = host
  return url.origin
}

export const BACKEND_URL = resolveServiceUrl(__LAB_ENDPOINTS__.backend_url)
export const AGENT_URL = resolveServiceUrl(__LAB_ENDPOINTS__.agent_url)
