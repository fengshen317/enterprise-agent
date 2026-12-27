import type { ChatReport } from '../api/chatReports'

export interface AnswerCell {
  text: string
  html?: string
  align?: 'center' | 'right'
}
export interface AnswerGrid {
  columns: AnswerCell[]
  rows: AnswerCell[][]
}
export type AnswerPart = { html: string } | { grid: AnswerGrid }

export function reportGrid(report: ChatReport): AnswerGrid {
  // 工具返回的字符串始终按纯文本显示，不能当作清洗后的 Markdown 使用。
  return {
    columns: report.columns.map(text => ({ text })),
    rows: report.rows.map(row => row.map(value => ({
      text: value == null ? '' : String(value), align: typeof value === 'number' ? 'right' : undefined,
    }))),
  }
}

function readCell(cell: HTMLTableCellElement): AnswerCell {
  const align = cell.getAttribute('align')
  const html = cell.childElementCount ? cell.innerHTML : undefined
  cell.querySelectorAll('br').forEach(br => br.replaceWith(' '))
  return {
    text: cell.textContent?.trim() ?? '', html,
    align: align === 'right' || align === 'center' ? align : undefined,
  }
}

// 只拆分已经过白名单清洗和引用校验的顶层 GFM 表，复杂 HTML 保留原有阅读方式。
export function splitAnswerTables(sanitized: string): AnswerPart[] {
  if (!sanitized.includes('<table')) return [{ html: sanitized }]
  const template = document.createElement('template')
  template.innerHTML = sanitized
  const parts: AnswerPart[] = []
  const body = document.createElement('div')
  const flush = () => {
    if (body.innerHTML.trim()) parts.push({ html: body.innerHTML })
    body.replaceChildren()
  }
  for (const node of Array.from(template.content.childNodes)) {
    if (node.nodeName === 'TABLE') {
      const table = node as HTMLTableElement
      const head = table.tHead?.rows[0]
      const rows = Array.from(table.tBodies[0]?.rows ?? [])
      if (head?.cells.length && table.rows.length === rows.length + 1 && !table.querySelector('table, [colspan], [rowspan], caption')
        && rows.every(row => row.cells.length === head.cells.length)) {
        flush()
        parts.push({ grid: { columns: Array.from(head.cells, readCell), rows: rows.map(row => Array.from(row.cells, readCell)) } })
        continue
      }
      const scroll = document.createElement('div')
      scroll.className = 'markdown-body__table'
      scroll.tabIndex = 0
      scroll.append(table)
      body.append(scroll)
    } else body.append(node)
  }
  flush()
  return parts
}

const numeric = /^([+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(%|分钟|小时|秒|元|万元|件|台|次|个|吨|千克|kg|kWh)?$/i
const collator = new Intl.Collator('zh-CN', { numeric: true })

export function asMetric(text: string) {
  const match = numeric.exec(text)
  if (!match) return
  const number = Number(match[1]!.replaceAll(',', '').replace('−', '-'))
  if (Number.isFinite(number)) return { number, unit: match[2] ?? '' }
}

export function compareCells(left: string, right: string): number {
  const a = asMetric(left)
  const b = asMetric(right)
  return a && b && a.unit === b.unit ? a.number - b.number : collator.compare(left, right)
}

export function spreadsheetText(grid: AnswerGrid): string {
  // 制表符和换行会生成新的单元格。保留正常负数，同时阻止电子表格把外部文案识别为公式。
  const escape = ({ text }: AnswerCell) => {
    const flat = text.replace(/\p{Cc}+/gu, ' ').trim()
    return /^[=+@−-]/.test(flat) && !asMetric(flat) ? "'" + flat : flat
  }
  return [grid.columns, ...grid.rows].map(row => row.map(escape).join('\t')).join('\n')
}
