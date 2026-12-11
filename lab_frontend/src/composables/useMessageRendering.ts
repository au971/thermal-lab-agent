import { renderMarkdown } from '../utils/chatFormatting'

// Turns chat message text (markdown plus tool markers) into safe HTML.
export function useMessageRendering() {
  const renderFormattedContent = (content: string | null | undefined, isAgentMessage: boolean) => {
    if (!content) return ''

    let formatted = content
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;')

    formatted = isAgentMessage
      ? renderMarkdown(formatted)
      : formatted.replace(/\n/g, '<br>')

    // 2. Clean up unfinished tool elapsed placeholder (prevent code from showing in the UI while still running)
    formatted = formatted.replace(/\[\[TOOK_.*?\]\]/g, '')

    // 2.5 Convert [[DOT_BLINK:color]] / [[DOT:color]] markers into colored dots (slow-blink while running / static when done)
    const safeColor = (c: string) => (/^#[0-9a-fA-F]{3,8}$|^[a-zA-Z]+$/.test(c) ? c : 'inherit')
    formatted = formatted.replace(
      /\[\[DOT_BLINK:(.*?)\]\]/g,
      (_: string, c: string) => `<span class="tool-dot-blink" style="color:${safeColor(c)}">●</span>`
    )
    formatted = formatted.replace(
      /\[\[DOT:(.*?)\]\]/g,
      (_: string, c: string) => `<span style="color:${safeColor(c)}">●</span>`
    )

    // 2.6 Convert [[B:...]] markers into semi-bold titles (500, inherit body 13px)
    formatted = formatted.replace(/\[\[B:(.*?)\]\]/g, '<span style="font-weight:500">$1</span>')

    // 3. Images are uniformly rendered from the [[IMG:url]] marker in the tool_end event, converted to <img> tags
    formatted = formatted.replace(
      /\[\[IMG:(.*?)\]\]/g,
      '<div class="chat-image-wrapper">' +
        '<img src="$1" alt="Experiment data chart" class="chat-rendered-img" onclick="window.open(this.src)" title="Click to view full size" />' +
      '</div>'
    )

    // 3.5 Strip residual markdown images from model text (the model may restate old images; uniformly discard to avoid duplication/stale images)
    formatted = formatted.replace(/!\[[^\]]*\]\([^)]*\)/g, '')

    return formatted
  }

  return { renderFormattedContent }
}
