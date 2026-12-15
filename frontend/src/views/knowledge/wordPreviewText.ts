import type { PDFDocumentProxy } from 'pdfjs-dist'
import type { KnowledgeChunkItem } from '../../api/knowledge'

// 不为长预览自动下载全部页面。跨页定位只保留本次对照的文字，不缓存位图或写入浏览器存储。
const MAX_SEARCH_PAGES = 200
const MAX_SEARCH_CHARS = 2_000_000
const MIN_CAPTION_LENGTH = 8
const MIN_PARAGRAPH_LENGTH = 12

export function normalized(value: string): string {
  return value.normalize('NFKC').replace(/\s+/g, '')
}

export function wordAnchor(chunk: KnowledgeChunkItem): { caption: boolean; text: string } | undefined {
  const pos = chunk.positions?.[0] as Record<string, unknown> | undefined
  if (pos?.kind !== 'docx' && pos?.kind !== 'doc') return
  // 插图只能用关联原文定位，模型输出和屏幕内文字未必出现在预览的文字层。
  if (pos.image) {
    const caption = typeof pos.image_context === 'string' ? pos.image_context : ''
    return { caption: true, text: normalized(caption).length >= MIN_CAPTION_LENGTH ? caption : '' }
  }
  if (pos.ocr || pos.generated || pos.table) return
  const prefix = pos.section ? '章节：' + pos.section + '\n' : ''
  const body = prefix && chunk.content.startsWith(prefix) ? chunk.content.slice(prefix.length) : chunk.content
  return { caption: false, text: body }
}

export class WordPreviewText {
  private readonly pages = new Map<number, Promise<string>>()
  private chars = 0
  private limited = false

  constructor(private readonly pdf: PDFDocumentProxy) {}

  async read(page: number): Promise<string> {
    const cached = this.pages.get(page)
    if (cached) return cached
    const pending = this.pdf.getPage(page).then(sheet => sheet.getTextContent())
      .then(content => content.items.map(item => 'str' in item ? item.str : '').join(''))
    if (this.limited || this.pdf.numPages > MAX_SEARCH_PAGES) return pending
    this.pages.set(page, pending)
    try {
      const text = await pending
      this.chars += text.length
      if (this.chars > MAX_SEARCH_CHARS) {
        this.limited = true
        this.pages.clear()
      }
      return text
    } catch (error) {
      this.pages.delete(page)
      throw error
    }
  }

  async locate(
    chunk: KnowledgeChunkItem, current: number, active: () => boolean,
  ): Promise<number | undefined> {
    const source = wordAnchor(chunk)
    if (!source || this.limited || this.pdf.numPages > MAX_SEARCH_PAGES || this.pdf.numPages <= 1) return
    const key = normalized(source.text)
    if (key.length < (source.caption ? MIN_CAPTION_LENGTH : MIN_PARAGRAPH_LENGTH)) return
    // 本页已经能核对时不做额外加载。页内重复由高亮组件拒绝。
    if (normalized(await this.read(current)).includes(key)) return
    let matched: number | undefined
    for (let page = 1; page <= this.pdf.numPages; page++) {
      if (!active() || this.limited) return
      if (page === current) continue
      const text = normalized(await this.read(page))
      const start = text.indexOf(key)
      if (start < 0) continue
      // 同页出现两次、或不同页有相同原文，都不依据段号猜页码。
      if (matched || text.indexOf(key, start + 1) >= 0) return
      matched = page
    }
    return active() && !this.limited ? matched : undefined
  }
}
