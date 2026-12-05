import { describe, expect, it } from 'vitest'
import { renderMarkdown } from './markdown'

describe('renderMarkdown', () => {
  it('renders headings, paragraphs and emphasis', () => {
    const html = renderMarkdown('# 标题\n\n正文 **加粗** 和 *斜体*。')
    expect(html).toContain('<h1>标题</h1>')
    expect(html).toContain('<strong>加粗</strong>')
    expect(html).toContain('<em>斜体</em>')
  })

  it('escapes raw HTML so v-html cannot inject markup', () => {
    const html = renderMarkdown('<img src=x onerror=alert(1)>\n\n<script>alert(1)</script>')
    expect(html).not.toContain('<img')
    expect(html).not.toContain('<script')
    expect(html).toContain('&lt;img')
    expect(html).toContain('&lt;script&gt;')
  })

  it('does not linkify javascript: urls', () => {
    const html = renderMarkdown('[x](javascript:alert(1))')
    expect(html).not.toContain('href="javascript:')
  })

  it('renders blockquotes, lists, code fences and rules', () => {
    const html = renderMarkdown('> 引用\n\n- 一\n- 二\n\n1. 甲\n2. 乙\n\n```sql\nSELECT 1\n```\n\n---')
    expect(html).toContain('<blockquote>引用</blockquote>')
    expect(html).toContain('<ul><li>一</li><li>二</li></ul>')
    expect(html).toContain('<ol><li>甲</li><li>乙</li></ol>')
    expect(html).toContain('<pre><code class="language-sql">SELECT 1</code></pre>')
    expect(html).toContain('<hr>')
  })

  it('keeps indented continuation lines inside the list item', () => {
    const html = renderMarkdown('1. **来源**: milvus\n   内容: > 引用')
    expect(html).toContain('<li><strong>来源</strong>: milvus<br>内容: &gt; 引用</li>')
  })
})
