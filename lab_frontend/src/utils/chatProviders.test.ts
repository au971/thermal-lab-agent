import { expect, it } from 'vitest'
import { newChatProvider, prepareChatProviders, providerTitles } from './chatProviders'

it('previews both provider forms from their current URLs, disambiguating only within the list', () => {
  const chat = { name: 'Legacy name', baseUrl: 'https://api.deepseek.com/v1' }
  const vlm = { name: chat.baseUrl, baseUrl: chat.baseUrl }
  expect(providerTitles([chat])).toEqual(['api.deepseek.com'])
  expect(providerTitles([vlm])).toEqual(['api.deepseek.com'])

  const local = { baseUrl: 'http://localhost:8000/vision/' }
  expect(providerTitles([local])).toEqual(['localhost:8000'])
  expect(providerTitles([local, { baseUrl: 'http://localhost:8000/chat' },
    { baseUrl: 'http://localhost:8000/vision?key=example' }, { baseUrl: 'https://' }]))
    .toEqual(['localhost:8000/vision', 'localhost:8000/chat', 'localhost:8000/vision (2)', 'New provider'])
})

it('keeps legacy routing IDs, names and the blank-key value used to retain saved credentials', () => {
  const legacy = { id: '1', name: 'Qwen', baseUrl: 'http://localhost:8000/v1', apiKey: '', hasApiKey: true }
  expect(prepareChatProviders([legacy])).toEqual([legacy])
})

it('distinguishes two providers on the same host and preserves their IDs across edits', () => {
  const first = { ...newChatProvider(), baseUrl: 'http://localhost:8000/v1' }
  const second = { ...newChatProvider(), baseUrl: first.baseUrl }
  expect(first.id).not.toBe(second.id)
  const prepared = prepareChatProviders([first, second])
  expect(prepared.map(p => p.name)).toEqual(['localhost:8000', 'localhost:8000 (2)'])
  prepared[0].baseUrl = 'https://models.example/v1'
  expect(prepareChatProviders(prepared)[0]).toMatchObject({ id: first.id, name: 'models.example' })
  expect(() => prepareChatProviders([newChatProvider()])).toThrow('Base URL')
})
