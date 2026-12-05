/**
 * Minimal, dependency-free Markdown renderer for report bodies.
 *
 * Reports are assembled server-side from model/user-visible text, so the
 * source is untrusted. Everything is HTML-escaped *before* any formatting
 * is applied, raw HTML is never passed through, and links are restricted to
 * http(s). That keeps `v-html` safe without pulling in a full Markdown parser
 * (and a separate sanitiser) for the small block subset the reports use:
 * headings, paragraphs, fenced code, blockquotes, ordered/unordered lists,
 * horizontal rules, bold/italic and inline code.
 */

const ESCAPES: Record<string, string> = {
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;',
}

function escapeHtml(text: string): string {
  return text.replace(/[&<>"']/g, (c) => ESCAPES[c] ?? c)
}

/** Inline formatting for raw (untrusted) text. */
function renderInline(raw: string): string {
  const codeSpans: string[] = []
  // Protect inline code first so its contents are not interpreted as markup.
  let s = escapeHtml(raw).replace(/`([^`]+)`/g, (_m, code: string) => {
    codeSpans.push(`<code>${code}</code>`)
    return `\uE000${codeSpans.length - 1}\uE000`
  })
  // Only http(s) links are linkified; javascript:/data: stay literal text.
  s = s.replace(
    /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
    (_m, text: string, url: string) =>
      `<a href="${url}" target="_blank" rel="noopener noreferrer">${text}</a>`,
  )
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
  s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>')
  s = s.replace(/\uE000(\d+)\uE000/g, (_m, i: string) => codeSpans[Number(i)] ?? '')
  return s
}

function isOrderedItem(line: string): boolean {
  return /^\s*\d+\.\s+/.test(line)
}

function isUnorderedItem(line: string): boolean {
  return /^\s*[-*+]\s+/.test(line)
}

/** Render a Markdown string to a safe HTML fragment. */
export function renderMarkdown(source: string): string {
  const lines = source.replace(/\r\n?/g, '\n').split('\n')
  const out: string[] = []
  let paragraph: string[] = []
  let i = 0

  const flushParagraph = () => {
    if (!paragraph.length) return
    out.push(`<p>${paragraph.map(renderInline).join('\n')}</p>`)
    paragraph = []
  }

  const collectListItem = (start: number, strip: RegExp): [string[], number] => {
    const item: string[] = [lines[start].replace(strip, '')]
    let j = start + 1
    // Indented continuation lines belong to the same item (report evidence
    // blocks use this shape for "鍐呭:" follow-ups).
    while (
      j < lines.length &&
      /^\s{2,}\S/.test(lines[j]) &&
      !isOrderedItem(lines[j]) &&
      !isUnorderedItem(lines[j])
    ) {
      item.push(lines[j].trim())
      j++
    }
    return [item, j]
  }

  while (i < lines.length) {
    const line = lines[i]

    const fence = line.match(/^\s*```(.*)$/)
    if (fence) {
      flushParagraph()
      const lang = fence[1].trim()
      const body: string[] = []
      i++
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) {
        body.push(lines[i])
        i++
      }
      if (i < lines.length) i++
      const cls = lang ? ` class="language-${escapeHtml(lang)}"` : ''
      out.push(`<pre><code${cls}>${escapeHtml(body.join('\n'))}</code></pre>`)
      continue
    }

    if (!line.trim()) {
      flushParagraph()
      i++
      continue
    }

    if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
      flushParagraph()
      out.push('<hr>')
      i++
      continue
    }

    const heading = line.match(/^\s*(#{1,6})\s+(.*)$/)
    if (heading) {
      flushParagraph()
      const level = heading[1].length
      out.push(`<h${level}>${renderInline(heading[2].trim())}</h${level}>`)
      i++
      continue
    }

    if (/^\s*>\s?/.test(line)) {
      flushParagraph()
      const quote: string[] = []
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        quote.push(renderInline(lines[i].replace(/^\s*>\s?/, '')))
        i++
      }
      out.push(`<blockquote>${quote.join('\n')}</blockquote>`)
      continue
    }

    if (isUnorderedItem(line)) {
      flushParagraph()
      const items: string[][] = []
      while (i < lines.length && isUnorderedItem(lines[i])) {
        const [item, next] = collectListItem(i, /^\s*[-*+]\s+/)
        items.push(item)
        i = next
      }
      out.push(`<ul>${items.map((item) => `<li>${item.map(renderInline).join('<br>')}</li>`).join('')}</ul>`)
      continue
    }

    if (isOrderedItem(line)) {
      flushParagraph()
      const items: string[][] = []
      while (i < lines.length && isOrderedItem(lines[i])) {
        const [item, next] = collectListItem(i, /^\s*\d+\.\s+/)
        items.push(item)
        i = next
      }
      out.push(`<ol>${items.map((item) => `<li>${item.map(renderInline).join('<br>')}</li>`).join('')}</ol>`)
      continue
    }

    paragraph.push(line)
    i++
  }

  flushParagraph()
  return out.join('\n')
}
