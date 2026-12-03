// executeScript 会序列化函数，所有 DOM 逻辑都必须保留在函数体内。
export function readActiveTable(expectedUrl, columns, limits, automatic = false) {
  if (location.href !== expectedUrl) {
    return { error: '当前页面已切换，请在要读取的页面重新打开扩展。' }
  }
  const pageUrl = new URL(location.href)
  if (pageUrl.protocol !== 'https:' && pageUrl.protocol !== 'http:') {
    return { error: '请在要读取的 HTTP 或 HTTPS 页面打开扩展。' }
  }

  const url = pageUrl.origin + pageUrl.pathname
  if (url.length > limits.urlCharacters) {
    return { error: '页面地址超出快照长度限制。' }
  }
  const title = [...document.title.replace(/\s+/gu, ' ').trim()]
    .slice(0, limits.titleCharacters).join('')
  const tableSelector = 'table,[role="table"],[role="grid"],[role="treegrid"],[data-sequence-read-table]'
  const markerRow = '[data-sequence-read-row]'
  const markerColumn = '[data-sequence-read-column]'
  const nativeRow = 'tr,[role="row"]'
  const nativeCell = 'th,td,[role="columnheader"],[role="rowheader"],[role="cell"],[role="gridcell"]'
  const columnHeader = 'th,[role="columnheader"]'
  const excluded = 'button,input,textarea,select,option,[contenteditable],script,style,noscript,svg,template'
  const hidden = '[hidden],[aria-hidden="true"],[inert]'
  const visibility = new WeakMap()
  const normalize = (value) => value.replace(/\s+/gu, ' ').trim()
  const range = document.createRange()

  function isVisible(element) {
    if (!element) return false
    if (visibility.has(element)) return visibility.get(element)

    const style = getComputedStyle(element)
    const parent = element.parentElement
    const clipRect = /^rect\((-?[\d.]+)px, (-?[\d.]+)px, (-?[\d.]+)px, (-?[\d.]+)px\)$/u.exec(style.clip)
    const emptyClip = clipRect && (Number(clipRect[2]) <= Number(clipRect[4])
      || Number(clipRect[3]) <= Number(clipRect[1]))
    const clipped = emptyClip || /^(?:inset\((?:50|100)%|circle\(0px)/u.test(style.clipPath)
    const shown = !element.matches(hidden) && style.display !== 'none'
      && style.visibility === 'visible' && Number(style.opacity) > 0
      && style.contentVisibility !== 'hidden' && !clipped
      && (!parent || isVisible(parent))
    visibility.set(element, shown)
    return shown
  }

  // 同一地址也可能呈现登录页，自动任务遇到可见密码控件时等待手工操作。
  if (automatic && [...document.querySelectorAll('input[type="password"]')]
    .some((input) => isVisible(input) && input.getClientRects().length)) {
    return { error: '请登录目标网站后手动执行。' }
  }

  function visibleText(element, maxCharacters, table, marked) {
    if (!isVisible(element)) return { text: '', truncated: false }

    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT)
    let text = ''
    let node
    while ((node = walker.nextNode())) {
      const parent = node.parentElement
      if (parent.closest(excluded) || !isVisible(parent) || parent.closest(tableSelector) !== table
        || (marked && parent.closest(markerColumn) !== element)) {
        continue
      }

      // Range 布局框可过滤未实际渲染的文字，并保留内联文字的自然拼接。
      range.selectNodeContents(node)
      if (![...range.getClientRects()].some((rect) => rect.width > 0 && rect.height > 0)) continue
      const display = getComputedStyle(parent).display
      const separator = parent !== element && !display.startsWith('inline') && display !== 'contents' ? ' ' : ''
      text += separator + node.data.replace(/\s+/gu, ' ') + separator
      const normalized = normalize(text)
      if ([...normalized].length > maxCharacters) {
        return { text: [...normalized].slice(0, maxCharacters).join(''), truncated: true }
      }
    }
    return { text: normalize(text), truncated: false }
  }

  function markedReader(table) {
    const declared = table.getAttribute('data-sequence-read-table').split(/[,，]/u).map(normalize)
    const rows = [...table.querySelectorAll(markerRow)]
      .filter((row) => row.closest(tableSelector) === table && isVisible(row))
    function findCells(row) {
      return [...row.querySelectorAll(markerColumn)].filter(
        (cell) => cell.closest(markerRow) === row && cell.closest(tableSelector) === table && isVisible(cell),
      )
    }
    const getName = (cell) => normalize(cell.getAttribute('data-sequence-read-column'))
    if (!columns.every((column) => declared.includes(column))
      && !rows.some((row) => {
        const names = findCells(row).map(getName)
        return columns.every((column) => names.includes(column))
      })) {
      return null
    }
    return {
      rows,
      readRow(row) {
        const cells = findCells(row)
        const selected = columns.map((column) => cells.filter((cell) => getName(cell) === column))
        if (selected.some((matches) => matches.length > 1)) return { ambiguous: true }
        return { cells: selected.map(([cell]) => cell), marked: true }
      },
    }
  }

  function indexedCells(row) {
    const cells = [...row.children].filter((cell) => cell.matches(nativeCell))
    const indexed = new Map()
    let nextIndex = 1
    for (const cell of cells) {
      const rawIndex = cell.getAttribute('aria-colindex')
      const index = rawIndex === null ? nextIndex : Number(rawIndex)
      const spans = ['rowspan', 'colspan', 'aria-rowspan', 'aria-colspan']
      if (!Number.isSafeInteger(index) || index < nextIndex
        || spans.some((attribute) => cell.hasAttribute(attribute) && cell.getAttribute(attribute) !== '1')) {
        return null
      }
      indexed.set(index, cell)
      nextIndex = index + 1
    }
    return indexed
  }

  function isHeading(cell) {
    return cell.matches(columnHeader) && !['row', 'rowgroup'].includes(cell.getAttribute('scope'))
  }

  function tabularReader(table) {
    const rows = [...table.querySelectorAll(nativeRow)]
      .filter((row) => row.closest(tableSelector) === table && isVisible(row))
    const headings = []
    for (const [index, row] of rows.entries()) {
      const cells = indexedCells(row)
      if (!cells) continue
      const names = new Map()
      for (const [position, cell] of cells) {
        if (!isHeading(cell)) continue
        const name = visibleText(cell, limits.columnCharacters, table, false)
        if (!name.text || name.truncated) continue
        const positions = names.get(name.text) ?? []
        positions.push(position)
        names.set(name.text, positions)
      }
      if (columns.every((column) => names.has(column))) {
        headings.push({ index, positions: columns.map((column) => names.get(column)), width: cells.size })
      }
    }
    if (!headings.length) return null
    const [heading] = headings
    if (headings.length > 1 || heading.positions.some((positions) => positions.length !== 1)) {
      return { ambiguous: true }
    }
    return {
      rows: rows.slice(heading.index + 1).filter((row) => !row.closest('thead,tfoot')),
      readRow(row) {
        const cells = indexedCells(row)
        if (!cells || cells.size !== heading.width) return { cells: [] }
        return { cells: heading.positions.map(([position]) => cells.get(position)), marked: false }
      },
    }
  }

  const candidates = []
  for (const table of document.querySelectorAll(tableSelector)) {
    if (!isVisible(table)) continue
    const reader = table.hasAttribute('data-sequence-read-table') ? markedReader(table) : tabularReader(table)
    if (reader?.ambiguous || (reader && candidates.length)) {
      return { error: '列名在页面中匹配多处，请增加可区分表格的列名。' }
    }
    if (reader) candidates.push({ table, reader })
  }
  if (!candidates.length) {
    return { error: '当前页面没有包含所填列名的可见表格，请核对列名。' }
  }

  const [{ table, reader }] = candidates
  const rows = []
  let characters = url.length + [...title].length + columns.reduce((sum, column) => sum + [...column].length, 0)
  let truncated = false
  for (const row of reader.rows) {
    const selected = reader.readRow(row)
    if (selected.ambiguous) {
      return { error: '同一行内存在重复的列名，请核对页面表格。' }
    }
    if (!selected.cells.some((cell) => isVisible(cell))) continue
    if (rows.length === limits.rows) {
      truncated = true
      break
    }
    const values = selected.cells.map((cell) => visibleText(cell, limits.cellCharacters, table, selected.marked))
    const nextRow = values.map((value) => value.text)
    characters += nextRow.reduce((sum, value) => sum + [...value].length, 0)
    if (characters > limits.totalCharacters) {
      truncated = true
      break
    }
    truncated ||= values.some((value) => value.truncated)
    rows.push(nextRow)
  }
  return { snapshot: { url, title, columns, rows }, truncated }
}
