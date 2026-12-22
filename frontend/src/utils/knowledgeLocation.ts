interface DocumentLocation {
  label: string
  page?: number
}

function positiveInteger(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0 ? value : undefined
}

function range(start: unknown, end: unknown, prefix: string, suffix: string): string {
  const first = positiveInteger(start)
  if (!first) return ''
  const last = positiveInteger(end)
  return prefix + (last && last > first ? first + '–' + last : first) + suffix
}

export function knowledgeLocation(positions: unknown[] = []): DocumentLocation {
  for (const value of positions) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) continue
    const position = value as Record<string, unknown>
    const page = position.kind === 'pdf' ? positiveInteger(position.page) : undefined
    const panel = positiveInteger(position.panel)
    const image = positiveInteger(position.image)
    const ocr = position.ocr === true
      ? image ? `图片 ${image} OCR` : position.ocr_source === 'image' ? '图片 OCR'
        : position.ocr_source === 'vision' ? '视觉 OCR' : 'OCR'
      : ''
    if (page) return {
      label: ['第 ' + page + ' 页', panel ? `区域 ${panel}` : '',
        position.table_continued_from ? '续表' : '',
        range(position.logical_row_start, position.logical_row_end, '逻辑行 ', ''), ocr].filter(Boolean).join(' · '), page,
    }
    const sheet = typeof position.sheet === 'string' ? position.sheet : ''
    const section = typeof position.section === 'string' ? position.section : ''
    const slide = positiveInteger(position.slide)
    const table = positiveInteger(position.table)
    const label = [
      sheet ? '工作表 ' + sheet : '',
      section,
      slide ? '第 ' + slide + ' 张幻灯片' : '',
      table ? '表 ' + table : '',
      range(position.row_start, position.row_end, '第 ', ' 行'),
      range(position.column_start, position.column_end, '第 ', ' 列'),
      range(position.paragraph_start, position.paragraph_end, '第 ', ' 段'),
      range(position.line_start, position.line_end, '第 ', ' 行'),
      ocr,
    ].filter(Boolean).join(' · ')
    if (label) return { label }
  }
  return { label: '' }
}

export function documentSourceRoute(id: string, page?: number): { path: string; query: { page?: string } } {
  return { path: '/knowledge/documents/' + encodeURIComponent(id), query: { page: page?.toString() } }
}
