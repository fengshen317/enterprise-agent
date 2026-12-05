export function runReadonlyPageStep(expectedUrl, request = {}) {
  // 在同一文档重新匹配用户可见的控件，避免沿用前一次页面中已失效的位置。
  if (location.href !== expectedUrl) return { error: 'navigation' }
  const clean = (value, limit = 100) => (value ?? '').replace(/[\uE000-\uF8FF]/gu, '')
    .replace(/\s+/gu, ' ').trim().slice(0, limit)
  const visible = (node) => node instanceof HTMLElement && node.isConnected && node.getClientRects().length > 0
    && getComputedStyle(node).visibility === 'visible' && !node.closest('[inert], [aria-hidden="true"], [hidden]')
  const focus = Array.isArray(request.tableFocus) ? request.tableFocus : []
  const score = ({ columns }) => focus.filter((part) => columns.some((column) => column.includes(part))).length
  // 只读取当前可见图例及缩放窗口内的类别，避免返回画布上未展示的序列和历史区间。
  const chartTables = () => {
    if (!focus.length || typeof window.echarts?.getInstanceByDom !== 'function') return []
    const tables = []
    const axisValue = (entry) => entry && typeof entry === 'object' ? entry.value : entry
    const label = (entry) => typeof entry === 'string' || typeof entry === 'number' ? clean(String(entry)) : ''
    for (const node of Array.from(document.querySelectorAll('[_echarts_instance_]')).filter(visible).slice(0, 20)) {
      const { series = [], xAxis = [], yAxis = [], legend = [], dataZoom = [] }
        = window.echarts.getInstanceByDom(node)?.getOption() ?? {}
      if (![series, xAxis, yAxis, legend, dataZoom].every(Array.isArray)) continue
      const matches = series.filter((item) => (item.type === 'line' || item.type === 'bar')
        && typeof item.name === 'string' && focus.some((word) => item.name.includes(word))
        && !legend.some(({ selected }) => selected?.[item.name] === false)
        && Array.isArray(item.data))
      if (!matches.length) continue
      const index = matches[0].xAxisIndex ?? 0
      const axis = xAxis[index]
      if (axis?.type !== 'category' || !Array.isArray(axis.data) || !axis.data.length) continue
      const zoomForAxis = dataZoom.filter((zoom) => {
        const indices = Array.isArray(zoom.xAxisIndex) ? zoom.xAxisIndex : [zoom.xAxisIndex]
        return indices.includes(index) || (indices.every((value) => value == null) && !zoom.yAxisIndex)
      })
      const zoomIndex = (value, percent, fallback, rounding) => {
        if (Number.isInteger(value)) return value
        if (typeof value === 'string') {
          const match = axis.data.findIndex((entry) => axisValue(entry) === value)
          if (match >= 0) return match
        }
        return Number.isFinite(percent) ? rounding((axis.data.length - 1) * percent / 100) : fallback
      }
      const start = Math.max(0, ...zoomForAxis.map((zoom) => zoomIndex(zoom.startValue, zoom.start, 0, Math.ceil)))
      const end = Math.min(axis.data.length - 1, ...zoomForAxis.map((zoom) =>
        zoomIndex(zoom.endValue, zoom.end, axis.data.length - 1, Math.floor)))
      const aligned = matches.filter((item) => (item.xAxisIndex ?? 0) === index && item.data.length === axis.data.length)
        .slice(0, 19)
      if (aligned.some((item) => dataZoom.some((zoom) => {
        const indices = Array.isArray(zoom.yAxisIndex) ? zoom.yAxisIndex : [zoom.yAxisIndex]
        return indices.includes(item.yAxisIndex ?? 0) || Boolean(zoom.yAxisId)
      }))) continue
      const names = aligned.map((item) => clean(item.name))
      if (!names.length || new Set(names).size !== names.length) continue
      const rows = []
      for (let row = start; row <= Math.min(end, start + 11); row += 1) {
        const name = label(axisValue(axis.data[row]))
        if (!name) continue
        const values = aligned.map((item) => {
          const value = axisValue(item.data[row])
          if (typeof value !== 'number' || !Number.isFinite(value)) return ''
          const format = yAxis[item.yAxisIndex ?? 0]?.axisLabel?.formatter
          return label(typeof format === 'string' && format.includes('{value}')
            ? format.replace('{value}', String(value)) : value)
        })
        if (values.some(Boolean)) rows.push([name, ...values])
      }
      if (rows.length) tables.push({ columns: [label(axis.name) || '横轴', ...names], rows, truncated: end > start + 11 })
    }
    let remaining = 6_000
    return tables.sort((left, right) => score(right) - score(left)).slice(0, 4).map((table) => {
      let count = 0
      for (const row of table.rows) {
        const characters = row.reduce((total, item) => total + item.length, 0)
        if (characters > remaining) break
        remaining -= characters
        count += 1
      }
      return { ...table, rows: table.rows.slice(0, count), truncated: table.truncated || count < table.rows.length }
    }).filter((table) => table.rows.length)
  }
  if (request.chartsOnly) return { tables: chartTables() }
  const labelOf = (node) => clean(node.getAttribute('aria-label')
    || Array.from(node.labels ?? []).map((label) => label.innerText).join(' ')
    || node.closest('.el-form-item')?.querySelector('.el-form-item__label')?.innerText
    || node.getAttribute('placeholder') || node.getAttribute('title') || node.innerText)
  const tabPattern = /^(下一页|上一页|查询|筛选|搜索|展开|收起|上一月|下一月|上个月|下个月|上一年|下一年|next( page)?|previous( page)?|search|filter|expand|collapse)$/iu
  const allowedButtons = 'button, [role="button"], a[href], [role="tab"], [role="option"], [aria-expanded]'
    + ', .el-radio-group [role="radio"], [role="radiogroup"] [role="radio"], .el-select input[readonly]'
    + ', .el-date-editor input[type="text"], .el-select [role="combobox"], .el-select-dropdown__item'
    + ', .el-date-picker [aria-label], .el-pagination .btn-next, .el-pagination .btn-prev'
  const allowedFields = 'select, input[type="date"], input[type="month"], input[type="week"]'
    + ', .el-date-editor--date input[type="text"]:not([readonly])'
  const controls = []
  for (const node of document.querySelectorAll(`${allowedButtons}, ${allowedFields}`)) {
    if (controls.length >= 80) break
    if (!visible(node) || node.disabled || node.getAttribute('aria-disabled') === 'true') continue
    const role = node.getAttribute('role')
    const pagination = node.closest('.el-pagination')
    const label = pagination && node.matches('.btn-next') ? '下一页'
      : pagination && node.matches('.btn-prev') ? '上一页' : labelOf(node)
    if (!label) continue
    const isFilter = node.matches(allowedFields)
    const optionsControl = role === 'option' || node.matches('.el-select-dropdown__item')
    const queryPicker = node.matches('.el-date-editor input[type="text"], .el-select [role="combobox"], .el-select input[readonly]')
      || (role === 'combobox' && node.getAttribute('aria-haspopup') === 'listbox')
    const calendarCell = node.closest('.el-date-picker, [role="grid"]')
      && /^\d{4}(?:-\d{1,2}-\d{1,2}|年\d{1,2}月\d{1,2}日)$/u.test(label)
    // 通用按钮只允许有明确的只读查询、翻页或展开语义；表单提交仍由执行端拦截。
    if (!isFilter && role !== 'tab' && role !== 'radio'
      && !optionsControl && !queryPicker && !calendarCell && !tabPattern.test(label)) continue
    if (node instanceof HTMLAnchorElement && new URL(node.href).origin !== location.origin) continue
    if (node instanceof HTMLButtonElement && ((node.form && node.type !== 'button') || node.hasAttribute('formaction'))) continue
    const value = isFilter ? clean(node.value) : undefined
    const options = node instanceof HTMLSelectElement
      ? Array.from(node.options).filter((option) => !option.disabled).slice(0, 40)
        .map((option) => ({ label: clean(option.label), value: clean(option.value) }))
      : undefined
    const control = { kind: isFilter ? 'filter' : 'click', label, value, options }
    controls.push({ node, control })
  }
  if (request.action) {
    const { kind, label, value } = request.action
    const matches = controls.filter((entry) => entry.control.kind === kind && entry.control.label === label)
    if (matches.length !== 1) return { error: 'control_not_found' }
    const { node } = matches[0]
    if (kind === 'click') {
      node.click()
    } else {
      const option = node instanceof HTMLSelectElement
        ? Array.from(node.options).find((item) => !item.disabled && (item.value === value || item.label === value))
        : undefined
      if (node instanceof HTMLSelectElement && !option) return { error: 'filter_value_invalid' }
      if (node instanceof HTMLInputElement && !/^\d{4}-(?:\d{2}(?:-\d{2})?|W\d{2})$/u.test(value)) {
        return { error: 'filter_value_invalid' }
      }
      node.value = option?.value ?? value
      if (!node.value) return { error: 'filter_value_invalid' }
      node.dispatchEvent(new Event('input', { bubbles: true }))
      node.dispatchEvent(new Event('change', { bubbles: true }))
      if (node.closest('.el-date-editor')) node.dispatchEvent(new FocusEvent('blur'))
    }
    return { applied: true }
  }
  const tables = []
  const tableSelector = 'table, [role="table"], [role="grid"], .el-table'
  const candidates = Array.from(document.querySelectorAll(tableSelector)).filter((table) => visible(table)
    && (!table.closest('.el-table') || table.closest('.el-table') === table))
    .map((table) => {
      const headers = Array.from(table.querySelectorAll('thead th, [role="columnheader"]'))
        .filter((cell) => visible(cell) && cell.closest('.el-table, [role="grid"], [role="table"]') === table.closest('.el-table, [role="grid"], [role="table"]')
          && (table.matches('.el-table') || cell.closest(tableSelector) === table))
      const labels = headers.slice(0, 20).map((cell, index) => ({ label: clean(cell.innerText), index }))
        .filter(({ label }) => label && label !== '操作')
      return { table, columns: labels.map(({ label }) => label), labels, size: headers.length }
    }).filter(({ columns }) => columns.length)
  candidates.sort((left, right) => score(right) - score(left))
  const availableHeaders = candidates.slice(0, 12).map(({ columns }) => columns)
  let textBudget = 6_000
  for (const { table, columns, labels, size } of candidates) {
    if (tables.length >= 4) break
    if (focus.length && !score({ columns })) continue
    const rows = []
    let truncated = false
    for (const row of table.querySelectorAll('tbody tr, [role="row"]')) {
      if (!visible(row)) continue
      const cells = Array.from(row.children).filter((cell) => visible(cell)
        && cell.matches('td, [role="cell"], [role="gridcell"]'))
      if (cells.length !== size) continue
      if (rows.length === 12) {
        truncated = true
        break
      }
      const values = labels.map(({ index }) => clean(cells[index].innerText, 100))
      const characters = values.reduce((total, value) => total + value.length, 0)
      if (characters > textBudget) {
        truncated = true
        break
      }
      textBudget -= characters
      rows.push(values)
    }
    tables.push({ columns, rows, truncated })
  }
  return {
    controls: controls.map(({ control }) => control),
    tables: tables.length ? tables : chartTables(),
    available_headers: availableHeaders,
  }
}
