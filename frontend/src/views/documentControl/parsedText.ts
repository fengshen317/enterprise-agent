import { chunkFigureUrl, readChunkFigure, type KnowledgeChunkItem } from '../../api/knowledge'
import { knowledgeLocation } from '../../utils/knowledgeLocation'

type Position = {
  kind?: string; page?: number; slide?: number; section?: string; sheet?: string; table?: number; row_start?: number
  paragraph_start?: number; image?: number; generated?: boolean; figure_id?: string; figure_part?: number
  ocr?: boolean; has_figure?: boolean; preview_jpeg?: string; layout_type?: string; table_source?: string
  fulltext_prefix?: string; fulltext_version?: number; fulltext_body?: string; fulltext_continue?: boolean
  logical_table_id?: string; logical_row_start?: number; logical_row_end?: number; table_row_continuation?: boolean
}
export interface Illustration { src: string; path: string; ordinal: number }
export interface ReadingBlock {
  index: number; end: number; heading: string; context: string; location: string; text: string; markdown: string
  figure?: Illustration; generated: boolean; table: boolean; ocr: boolean; item: KnowledgeChunkItem
}

export function position(item?: KnowledgeChunkItem): Position {
  return (item?.positions?.[0] ?? {}) as Position
}

function body(item: KnowledgeChunkItem, pos: Position, legacy: boolean): string {
  if (pos.fulltext_body != null) return pos.fulltext_body
  const raw = item.content
  if (pos.fulltext_prefix && raw.startsWith(pos.fulltext_prefix)) return raw.slice(pos.fulltext_prefix.length)
  if (!legacy) return raw
  // 旧索引只去掉能由位置还原的完整前缀，不用相似字符串猜测重叠长度。
  const context = [pos.section && '章节：' + pos.section, pos.image ? '图片文字' : pos.table ? '表 ' + pos.table : '']
    .filter(Boolean).join('，')
  const prefix = pos.generated ? '模型生成的图表描述' : context
  return prefix && raw.startsWith(prefix + '\n') ? raw.slice(prefix.length + 1) : raw
}

function tableMarkdown(text: string): string {
  const rows = text.split('\n').map(line => line.split(' | '))
  const width = rows.reduce((max, row) => Math.max(max, row.length), 0)
  if (width < 2 || width > 64) return text
  const lines = rows.map(row => '| ' + Array.from({ length: width }, (_, i) =>
    (row[i] ?? '').replaceAll('|', '\\|')).join(' | ') + ' |')
  lines.splice(1, 0, '|' + ' --- |'.repeat(width))
  return lines.join('\n')
}

export function buildReading(items: KnowledgeChunkItem[], id?: string, run?: string): ReadingBlock[] {
  const images = new Map<string, Illustration>()
  const blocks: ReadingBlock[] = []
  const legacy = !position(items[0]).fulltext_version
  let previous = ''
  let previousPicture = ''
  items.forEach((item, index) => {
    const p = position(item)
    const last = blocks.at(-1)
    let text = body(item, p, legacy)
    if (last && p.fulltext_continue) {
      last.text += text
      last.end = index
      return
    }
    const label = knowledgeLocation(item.positions)
    const context = p.section || p.sheet || (p.page ? '第 ' + p.page + ' 页' : p.slide ? '幻灯片 ' + p.slide : '')
    const section = context.split(' / ').at(-1) ?? ''
    const key = JSON.stringify([p.page, p.slide, context])
    const heading = previous === key ? '' : section
    previous = key
    if (heading && !p.ocr && !p.generated) {
      const first = text.split('\n', 1)[0]
      if ([heading, '章节：' + context].includes(first) || first.replace(/^#{1,6}\s+/, '') === heading) {
        text = text.slice(first.length).trimStart()
      }
    }
    const ordinal = item.ordinal ?? index
    const figureKey = p.figure_id || String(ordinal)
    const picture = JSON.stringify([figureKey, p.page, p.paragraph_start, p.image, p.figure_part])
    if (p.preview_jpeg || (id && run && p.has_figure)) {
      const src = p.preview_jpeg ? 'data:image/jpeg;base64,' + p.preview_jpeg : chunkFigureUrl(id!, run!, ordinal)
      images.set(figureKey, { src, path: 'images/figure-' + (ordinal + 1) + '.jpg', ordinal })
    }
    const figure = previousPicture === picture ? undefined : images.get(figureKey)
    previousPicture = picture
    const table = !!(p.table && !p.image || p.row_start || p.table_source || p.layout_type === 'image_table')
    blocks.push({ index, end: index, heading, context, location: label.label, text, figure, table,
      generated: !!p.generated, ocr: !!p.ocr, markdown: '', item })
  })
  for (const block of blocks) {
    const { heading, text, figure, table, generated, ocr } = block
    const p = position(block.item)
    const level = Math.min(6, (p.section?.split(' / ').length ?? 1) + 1)
    const content = table && p.layout_type !== 'image_table' ? tableMarkdown(text) : text
    block.markdown = [
      heading && '#'.repeat(level) + ' ' + heading,
      figure && '![插图 ' + (figure.ordinal + 1) + '](' + figure.path + ')',
      generated ? '> **模型解读**\n> ' + content.replaceAll('\n', '\n> ') : ocr && !table ? '**图片识别**\n\n' + content : content,
    ].filter(Boolean).join('\n\n')
  }
  return blocks
}

export function readingMarkdownSections(blocks: ReadingBlock[]) {
  // 阅读器仍按物理页定位，全文源码及导出合并已确认的续表。
  const sections = blocks.map(b => ({ text: b.markdown, continuation: false }))
  let active: { id: string; header: string; lastIndex: number; lastRow?: number } | undefined
  blocks.forEach((block, i) => {
    const p = position(block.item)
    const lines = block.text.split('\n')
    if (!p.logical_table_id || p.layout_type !== 'image_table' || block.figure ||
        lines.length < 3 || !/^\|\s*-+/.test(lines[1]) || !lines.every(line => line.startsWith('|') && line.endsWith('|'))) {
      active = undefined
      return
    }
    if (active?.id !== p.logical_table_id || active.header !== lines[0]) {
      active = { id: p.logical_table_id, header: lines[0], lastIndex: i, lastRow: p.logical_row_end }
      return
    }
    const rows = lines.slice(2)
    if (p.table_row_continuation && p.logical_row_start === active.lastRow) {
      const source = sections[active.lastIndex]
      const previous = source.text.split('\n')
      const cells = (line: string) => line.slice(1, -1).split('|').map(cell => cell.trim())
      const left = cells(previous.at(-1) ?? '')
      const right = cells(rows[0])
      if (left.length === right.length && left.every((cell, j) => !cell || !right[j])) {
        previous[previous.length - 1] = '| ' + left.map((cell, j) => cell || right[j]).join(' | ') + ' |'
        source.text = previous.join('\n')
        rows.shift()
      }
    }
    sections[i] = { text: rows.join('\n'), continuation: true }
    if (rows.length) active.lastIndex = i
    active.lastRow = p.logical_row_end
  })
  return sections
}

export async function bundleReading(markdown: string, figures: Illustration[], signal: AbortSignal, id?: string, run?: string) {
  const { zipSync, strToU8 } = await import('fflate')
  const files: Record<string, Uint8Array> = { '全文.md': strToU8(markdown) }
  // 只下载当前批次受控预览或本次试解析返回的 JPEG，不访问正文中出现的 URL。
  for (const image of figures) {
    signal.throwIfAborted()
    if (files[image.path]) continue
    if (id && run) {
      const blob = await readChunkFigure(id, run, image.ordinal, signal)
      files[image.path] = new Uint8Array(await blob.arrayBuffer())
    } else {
      files[image.path] = Uint8Array.from(atob(image.src.split(',')[1]), c => c.charCodeAt(0))
    }
  }
  return new Blob([zipSync(files, { level: 0 })], { type: 'application/zip' })
}
