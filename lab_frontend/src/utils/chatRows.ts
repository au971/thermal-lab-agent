// Chat messages are loosely shaped records from the stream and history.
type Message = Record<string, any>
export type ChatRow = Record<string, any> & { role: string; first: number; blocks: any[] }

function formatThinking(value: unknown): string {
  const text = typeof value === 'string'
    ? value
    : (value && typeof value === 'object' ? ((value as Message).text || (value as Message).thinking || (value as Message).delta || '') : '')
  if (!text) return ''
  if (text.includes('[object Object]')) {
    const cleaned = text.split('[object Object]').join('').trim()
    return cleaned || 'Thinking content was not captured for this legacy message.'
  }
  return text
}

const DEFAULT_LABEL = 'Lab Agent'

const modelMarker = (label: string, index: number): ChatRow =>
  ({ role: 'event', kind: 'model', content: `Switched to ${label}`, first: index, last: index, blocks: [] })

// Build display rows without changing the message indices used by retry and history.
// The chat shows no model name per reply (the picker has it); when the
// answering model differs from the one before, a marker row says so. It sits
// before the user message whose turn the new model answered, and a switch in
// the picker (`currentModel`) that no reply has used yet shows at the end, so
// the marker appears when you switch and stays in place once you send.
export function chatRows(messages: Message[], currentModel = ''): ChatRow[] {
  const rows: ChatRow[] = []
  let lastModel = ''
  for (const [index, message] of messages.entries()) {
    if (message.role !== 'ai') {
      rows.push({ ...message, role: message.role, first: index, last: index, blocks: [] })
      continue
    }
    const modelLabel = message.modelLabel || DEFAULT_LABEL
    let row: ChatRow | undefined = rows.at(-1)
    if (message.startsTurn || row?.role !== 'ai' || row.modelLabel !== modelLabel) {
      if (modelLabel !== DEFAULT_LABEL) {
        if (lastModel && lastModel !== modelLabel) {
          const at = rows.at(-1)?.role === 'user' ? rows.length - 1 : rows.length
          rows.splice(at, 0, modelMarker(modelLabel, index))
        }
        lastModel = modelLabel
      }
      row = { role: 'ai', modelLabel, first: index, content: '', thinking: '', blocks: [] }
      rows.push(row)
    }
    row.last = index
    row.isThinking = !!message.isThinking
    const thinking = formatThinking(message.thinking)
    if (thinking) row.thinking = [row.thinking, thinking].filter(Boolean).join('\n\n')
    const content = message.content || ''
    if (content) row.content = [row.content, content].filter(Boolean).join('\n\n')
    let start = 0
    for (const tool of message.tools || []) {
      // Older snapshots have the message text followed by its tools.
      const offset = Math.max(start, Math.min(tool.contentOffset ?? content.length, content.length))
      const before = content.slice(start, offset)
      if (before.trim()) row.blocks.push({ kind: 'text', text: before })
      let group = row.blocks.at(-1)
      if (group?.kind !== 'tools') {
        group = { kind: 'tools', tools: [] }
        row.blocks.push(group)
      }
      group.tools.push(tool)
      start = offset
    }
    const tail = content.slice(start)
    if (tail.trim()) row.blocks.push({ kind: 'text', text: tail })
    if (message.experimentRunId) row.blocks.push({ kind: 'run', id: message.experimentRunId })
    if (message.images?.length) row.blocks.push({ kind: 'images', images: message.images })
  }
  if (currentModel && lastModel && currentModel !== lastModel) {
    rows.push(modelMarker(currentModel, messages.length))
  }
  return rows
}
