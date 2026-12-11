import { describe, expect, it } from 'vitest'
import { renderMarkdown, renderMarkdownStrong } from './chatFormatting'

describe('renderMarkdownStrong', () => {
  it('renders paired bold markers in Chinese and English prose', () => {
    const reply = '- **实验类型**：恒温\n当前计划是 **New Plan_3**。'
    expect(renderMarkdownStrong(reply)).toBe('- <strong>实验类型</strong>：恒温\n当前计划是 <strong>New Plan_3</strong>。')
  })

  it('preserves code and internal chat markers', () => {
    const reply = '`x**n + y**m`\n```python\n**literal**\n```\n~~~\n**also literal**\n~~~\n[[IMG:http://localhost/plot**a**.png]]\n**Result**'
    expect(renderMarkdownStrong(reply)).toBe(reply.replace('**Result**', '<strong>Result</strong>'))
  })

  it('preserves math, escaped markers, and incomplete streamed text', () => {
    const reply = String.raw`$a**b + c**d$ \(a**b + c**d\) \[x**2 + y**2\] $$a**b + c**d$$ 2 ** 3, x**2 + y**2, \**literal**, *single*`
    expect(renderMarkdownStrong(`${reply}\n**partial`)).toBe(`${reply}\n**partial`)
    expect(renderMarkdownStrong('```python\n**partial**')).toBe('```python\n**partial**')
  })

  it('retains HTML escaping and renders bold text between prices', () => {
    expect(renderMarkdownStrong('$2, **&lt;script&gt;** costs $3.')).toBe('$2, <strong>&lt;script&gt;</strong> costs $3.')
  })

  it('renders bold that wraps inline code or a trailing space', () => {
    expect(renderMarkdownStrong('**Profile: `x` ** rest'))
      .toBe('<strong>Profile: `x` </strong> rest')
    expect(renderMarkdownStrong('a**b + c**d')).toBe('a**b + c**d')
  })
})

describe('renderMarkdown', () => {
  it('renders fenced code and inline code without interpreting their contents', () => {
    const html = renderMarkdown('Run:\n```python\nx = **2**\n```\nUse `a**b` here.')
    expect(html).toContain('<pre class="md-code"><code class="language-python">x = **2**</code></pre>')
    expect(html).toContain('<code>a**b</code>')
    expect(html).not.toContain('<strong>')
  })

  it('renders safe links and leaves unsafe schemes literal', () => {
    expect(renderMarkdown('[plot](https://example.com/a?b=1)'))
      .toContain('<a href="https://example.com/a?b=1" target="_blank" rel="noreferrer noopener">plot</a>')
    expect(renderMarkdown('[bad](javascript:alert(1))')).toBe('<div class="md-paragraph">[bad](javascript:alert(1))</div>')
  })

  it('groups bullet and numbered lines into lists', () => {
    expect(renderMarkdown('- one\n- two\n\n1. first\n2. second'))
      .toBe('<ul class="md-list"><li>one</li><li>two</li></ul><ol class="md-list"><li>first</li><li>second</li></ol>')
  })

  it('uses block spacing around lists and preserves single line breaks inside prose', () => {
    expect(renderMarkdown('\n\nHello\nthere\n\n- `sample`\n\n\nNext\n')).toBe(
      '<div class="md-paragraph">Hello<br>there</div><ul class="md-list"><li><code>sample</code></li></ul><div class="md-paragraph">Next</div>',
    )
  })

  it('renders pipe tables with a separator row', () => {
    const html = renderMarkdown('| A | B |\n| --- | --- |\n| 1 | 2 |')
    expect(html).toContain('<table class="md-table">')
    expect(html).toContain('<th>A</th>')
    expect(html).toContain('<td>2</td>')
    expect(html).not.toContain('---')
  })

  it('keeps unfinished code fences literal while streaming', () => {
    expect(renderMarkdown('```python\n**partial**')).toContain('```python<br>**partial**')
  })

  it('renders heading lines instead of leaving the hash marks literal', () => {
    const html = renderMarkdown('## 待确认：硬件在环（HIL）验证\n正文')
    expect(html).toContain('<div class="md-heading md-h2">待确认：硬件在环（HIL）验证</div>')
    expect(html).not.toContain('## ')
  })

  it('renders a bold label that wraps inline code', () => {
    const html = renderMarkdown('**Profile: `multicomp-pro-mp711057` **（status: proposed）')
    expect(html).toContain('<strong>Profile: <code>multicomp-pro-mp711057</code> </strong>')
    expect(html).not.toContain('**')
  })
})
