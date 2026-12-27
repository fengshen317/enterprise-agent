import DOMPurify from 'dompurify'
import type { highlightCode } from './codeHighlight'

const LANGUAGE_CLASS = /^language-([a-z\d.+#_-]{1,32})$/i
const DRAFT_HEADINGS = new Set(['可直接替换的文案', '可直接使用的文案'])

export function decorateMarkdownBlocks(sanitizedHtml: string, canCopy: boolean, highlight?: typeof highlightCode): string {
  const template = document.createElement('template')
  template.innerHTML = sanitizedHtml

  for (const heading of Array.from(template.content.children)) {
    const quote = heading.nextElementSibling
    if (heading.tagName !== 'H3' || !DRAFT_HEADINGS.has(heading.textContent?.trim() ?? '')
      || quote?.tagName !== 'BLOCKQUOTE' || !quote.textContent?.trim()) continue
    // 只包装约定标题和紧邻的引用块，让稿件以外的说明、出处留在正常正文里。
    const draft = document.createElement('section')
    draft.className = 'markdown-body__draft'
    const header = document.createElement('div')
    header.className = 'markdown-body__draft-header'
    heading.before(draft)
    header.append(heading)
    if (canCopy) {
      const button = document.createElement('button')
      button.type = 'button'
      button.className = 'markdown-body__copy-draft'
      button.textContent = '复制文案'
      header.append(button)
    }
    draft.append(header, quote)
  }

  const first = template.content.firstElementChild
  const emphasis = first?.firstElementChild
  if (first?.tagName === 'P' && emphasis?.tagName === 'STRONG' && template.content.querySelector('button[data-cite], .markdown-body__draft, table')) {
    const wholeConclusion = Array.from(first.childNodes).every(node => node === emphasis
      || !node.textContent?.trim() || (node instanceof Element && node.matches('button[data-cite]')))
    if (wholeConclusion) first.classList.add('markdown-body__lead')
  }

  for (const pre of template.content.querySelectorAll('pre')) {
    const code = pre.querySelector<HTMLElement>(':scope > code')
    if (!code) continue
    pre.tabIndex = 0

    const language = Array.from(code.classList).map(name => LANGUAGE_CLASS.exec(name)?.[1]).find(Boolean)
    const text = code.textContent ?? ''
    const highlighted = language && highlight?.(text, language)
    if (highlighted) {
      code.innerHTML = DOMPurify.sanitize(highlighted, { ALLOWED_TAGS: ['span'], ALLOWED_ATTR: ['class'] })
    }

    const block = document.createElement('div')
    block.className = 'markdown-body__code'
    const header = document.createElement('div')
    header.className = 'markdown-body__code-header'
    const label = document.createElement('span')
    label.textContent = language ?? '代码'
    header.append(label)
    if (canCopy && text.trim()) {
      const button = document.createElement('button')
      button.type = 'button'
      button.className = 'markdown-body__copy'
      button.textContent = '复制代码'
      header.append(button)
      const wrap = document.createElement('button')
      wrap.type = 'button'
      wrap.className = 'markdown-body__wrap'
      wrap.setAttribute('aria-pressed', 'false')
      wrap.textContent = '换行'
      const download = document.createElement('button')
      download.type = 'button'
      download.className = 'markdown-body__download'
      download.textContent = '下载'
      download.title = '保存代码为文本文件'
      header.append(wrap, download)
    }
    pre.before(block)
    block.append(header, pre)
  }

  for (const table of template.content.querySelectorAll('table')) {
    if (table.parentNode === template.content) continue
    const scroll = document.createElement('div')
    scroll.className = 'markdown-body__table'
    scroll.tabIndex = 0
    scroll.setAttribute('role', 'region')
    scroll.setAttribute('aria-label', '表格')
    table.before(scroll)
    scroll.append(table)
  }

  return template.innerHTML
}
