// Keep existing chat markers, code and common math delimiters as literal text.
// Open code and display-math blocks stay protected while a reply is streaming.
const protectedSpans = new RegExp([
  /(?<ticks>`+)(?!`)[\s\S]*?(?:(?<!`)\k<ticks>(?!`)|(?![\s\S]))/,
  /^ {0,3}(?<fence>~{3,})(?!~)[\s\S]*?(?:^ {0,3}\k<fence>~*[ \t]*(?=\r?$)|(?![\s\S]))/,
  /(?<!\\)\$\$[\s\S]*?(?:\$\$|(?![\s\S]))/,
  /(?<![\\$])\$(?![\s$])[^\r\n$]+?(?<![\\\s])\$(?![\d$])/,
  /\\\([^\r\n]*?\\\)|\\\[[\s\S]*?(?:\\\]|(?![\s\S]))/,
  /\[\[[^\r\n]*?\]\]/,
].map(pattern => pattern.source).join('|'), 'gm')

// A closing delimiter followed by an ASCII identifier is left literal, as in
// `a**b + c**d`. Whitespace before the closing delimiter is tolerated because
// models commonly emit `**Label: `value` **` inside prose.
const strongText = /(?<![\\*])\*\*(?![\s*])((?:(?!\*\*)[^\r\n])+?)(?<![\\*])\*\*(?![\w*])/g

/**
 * Render paired bold delimiters in text that has already been HTML-escaped.
 *
 * Protected spans (code, math, chat markers) are swapped for tokens first so a
 * bold pair may wrap them — `**Profile: `x` **` renders as one <strong> — while
 * delimiters inside the spans stay literal.
 */
export function renderMarkdownStrong(escapedText: string): string {
  const spans: string[] = []
  const tokenized = escapedText.replace(protectedSpans, span => {
    spans.push(span)
    return `\u0000PS${spans.length - 1}\u0000`
  })
  return tokenized
    .replace(strongText, '<strong>$1</strong>')
    .replace(/\u0000PS(\d+)\u0000/g, (_, index: string) => spans[Number(index)])
}

const tableSeparator = /^\s*\|?[\s:|-]+\|?\s*$/
const bulletLine = /^\s{0,3}[-*+]\s+(.+)$/
const orderedLine = /^\s{0,3}\d+[.)]\s+(.+)$/
const headingLine = /^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$/

/**
 * Render a small, safe Markdown subset for escaped chat text: fenced/inline
 * code, HTTP(S) links, pipe tables, bullet/numbered lists and bold emphasis.
 * Input must already be HTML-escaped; the function never unescapes it.
 */
export function renderMarkdown(escapedText: string): string {
  const blocks: string[] = []
  const hold = (html: string) => `\u0000MD${blocks.push(html) - 1}\u0000`
  let text = renderMarkdownStrong(escapedText)

  text = text.replace(/```([\w#+.-]*)\r?\n([\s\S]*?)```/g, (_, language: string, code: string) => {
    const cls = language ? ` class="language-${language}"` : ''
    return hold(`<pre class="md-code"><code${cls}>${code.replace(/\n$/, '')}</code></pre>`)
  })
  text = text.replace(/`([^`\n]+)`/g, (_, code: string) => hold(`<code>${code}</code>`))
  text = text.replace(
    /\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g,
    '<a href="$2" target="_blank" rel="noreferrer noopener">$1</a>',
  )

  const lines = text.split('\n')
  const rendered: string[] = []
  let paragraph: string[] = []
  const flushParagraph = () => {
    if (paragraph.length) rendered.push(`<div class="md-paragraph">${paragraph.join('<br>')}</div>`)
    paragraph = []
  }
  let table: string[] = []
  let list: { type: 'ul' | 'ol'; items: string[] } | null = null

  const flushList = () => {
    if (!list) return
    const items = list.items.map(item => `<li>${item}</li>`).join('')
    rendered.push(`<${list.type} class="md-list">${items}</${list.type}>`)
    list = null
  }
  const flushTable = () => {
    if (table.length < 2 || !tableSeparator.test(table[1])) {
      paragraph.push(...table)
      table = []
      return
    }
    const cells = (line: string) => line.trim().replace(/^\||\|$/g, '').split('|').map(cell => cell.trim())
    const head = cells(table[0]).map(cell => `<th>${cell}</th>`).join('')
    const body = table.slice(2)
      .map(line => `<tr>${cells(line).map(cell => `<td>${cell}</td>`).join('')}</tr>`)
      .join('')
    rendered.push(`<table class="md-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`)
    table = []
  }

  for (const line of lines) {
    if (/^\s*\|.*\|\s*$/.test(line)) {
      flushParagraph()
      flushList()
      table.push(line)
      continue
    }
    if (table.length) flushTable()
    const heading = headingLine.exec(line)
    if (heading) {
      flushParagraph()
      flushList()
      const level = Math.min(heading[1].length, 6)
      rendered.push(`<div class="md-heading md-h${level}">${heading[2]}</div>`)
      continue
    }
    const bullet = bulletLine.exec(line)
    const ordered = orderedLine.exec(line)
    if (bullet || ordered) {
      flushParagraph()
      const type = bullet ? 'ul' : 'ol'
      if (list && list.type !== type) flushList()
      if (!list) list = { type, items: [] }
      list.items.push((bullet || ordered)![1])
      continue
    }
    flushList()
    const block = /^\s*\u0000MD(\d+)\u0000\s*$/.exec(line)
    if (!line.trim()) flushParagraph()
    else if (block && blocks[Number(block[1])]?.startsWith('<pre ')) {
      flushParagraph()
      rendered.push(line.trim())
    } else paragraph.push(line)
  }
  flushList()
  if (table.length) flushTable()
  flushParagraph()

  text = rendered.join('')
  for (let index = 0; index < blocks.length; index += 1) {
    text = text.replace(`\u0000MD${index}\u0000`, () => blocks[index])
  }
  return text
}
