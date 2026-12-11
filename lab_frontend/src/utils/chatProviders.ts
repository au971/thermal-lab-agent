export interface ChatProvider {
  id: string
  baseUrl: string
  api: string
  apiKey: string
  autoName: boolean
  name?: string
}

export function newChatProvider(): ChatProvider {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  const id = 'provider-' + Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
  return { id, baseUrl: '', api: 'openai', apiKey: '', autoName: true }
}

function httpEndpoint(value: string) {
  try {
    const url = new URL(value)
    if (url.protocol === 'http:' || url.protocol === 'https:') return url
  } catch { /* The form may contain a partially typed URL. */ }
  return null
}

export function providerTitles(providers: Pick<ChatProvider, 'baseUrl'>[]) {
  const endpoints = providers.map(p => {
    const url = httpEndpoint(p.baseUrl)
    return url && { host: url.host, path: url.pathname.replace(/\/+$/, '') }
  })
  const pathsByHost = new Map<string, Set<string>>()
  for (const endpoint of endpoints) {
    if (!endpoint) continue
    const { host, path } = endpoint
    if (!pathsByHost.has(host)) pathsByHost.set(host, new Set())
    pathsByHost.get(host)!.add(path)
  }
  const counts = new Map<string, number>()
  return endpoints.map(endpoint => {
    if (!endpoint) return 'New provider'
    const { host, path } = endpoint
    const title = pathsByHost.get(host)!.size > 1 ? host + path : host
    const count = (counts.get(title) || 0) + 1
    counts.set(title, count)
    return count === 1 ? title : `${title} (${count})`
  })
}

export function prepareChatProviders<T extends Partial<ChatProvider>>(providers: T[]): T[] {
  const names = new Set(providers.filter(p => !p.autoName && p.name).map(p => p.name))
  return providers.map((provider, index) => {
    const baseUrl = (provider.baseUrl || '').trim()
    const url = httpEndpoint(baseUrl)
    if (!url) {
      throw new Error(`Enter an HTTP or HTTPS Base URL for provider ${index + 1}.`)
    }
    if (!provider.autoName && provider.name) return { ...provider, baseUrl }

    let name = url.host
    let number = 2
    while (names.has(name)) name = `${url.host} (${number++})`
    names.add(name)
    return { ...provider, baseUrl, name, autoName: true }
  })
}
