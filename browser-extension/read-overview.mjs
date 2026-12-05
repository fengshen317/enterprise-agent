// Chrome 扩展和云端 Chromium 都会序列化此函数，页面读取逻辑留在函数内。
export function collectPageOverview(expectedUrl, limits) {
  if (location.href !== expectedUrl || !['http:', 'https:'].includes(location.protocol)) {
    return { error: 'target_unavailable' }
  }
  if (expectedUrl.length > limits.urlCharacters) {
    return { error: 'overview_url_limit' }
  }

  const tableSelector = 'table,[role="table"],[role="grid"],[role="treegrid"],[data-sequence-read-table]'
  const excluded = 'button,input,textarea,select,option,datalist,[contenteditable],script,style,noscript,svg,template,iframe,object,embed,canvas,[role="textbox"],[role="searchbox"],[role="combobox"],[role="spinbutton"],[role="listbox"]'
  const hidden = '[hidden],[aria-hidden="true" i],[inert]'
  const styles = new WeakMap()
  const visible = new WeakMap()
  const range = document.createRange()
  const hasArea = (rect) => rect.width > 0 && rect.height > 0
  const clipsOverflow = /^(?:clip|hidden)$/u
  const closedDetails = 'details:not([open])'

  function styleFor(element) {
    if (!styles.has(element)) styles.set(element, getComputedStyle(element))
    return styles.get(element)
  }

  function isVisible(element) {
    if (!element) return true
    if (visible.has(element)) return visible.get(element)

    const style = styleFor(element)
    const parent = element.parentElement
    // Range 仍会返回折叠内容的坐标，需要识别关闭的详情和被裁成零尺寸的容器。
    const outOfDetails = parent?.matches(closedDetails) && parent.querySelector(':scope > summary') !== element
    const clippedContainer = !['inline', 'contents'].includes(style.display)
      && ((clipsOverflow.test(style.overflowX) && element.clientWidth === 0)
        || (clipsOverflow.test(style.overflowY) && element.clientHeight === 0))
    const clip = /^rect\((-?[\d.]+)px, (-?[\d.]+)px, (-?[\d.]+)px, (-?[\d.]+)px\)$/u.exec(style.clip)
    const clipIsEmpty = clip && (Number(clip[2]) <= Number(clip[4]) || Number(clip[3]) <= Number(clip[1]))
    const shown = !element.matches(hidden) && style.display !== 'none' && style.visibility === 'visible'
      && Number(style.opacity) > 0 && style.contentVisibility !== 'hidden'
      && !outOfDetails && !clippedContainer
      && !clipIsEmpty && !/^(?:inset\((?:50|100)%|circle\(0px)/u.test(style.clipPath)
      && isVisible(parent)
    visible.set(element, shown)
    return shown
  }

  // 登录表单可以与目标页面共用地址，发现可见密码控件时交给用户登录。
  if ([...document.querySelectorAll('input[type="password"]')].some(
    (input) => isVisible(input) && [...input.getClientRects()].some(hasArea),
  )) {
    return { error: 'login_required' }
  }

  function textBuffer(maxCharacters) {
    const characters = []
    let spacePending = false
    let truncated = false
    return {
      separate() {
        spacePending = true
      },
      add(value) {
        // 逐个码点累计，以免在上限处切断代理对或复制整段超长文字。
        for (const character of value) {
          if (/\s/u.test(character)) {
            spacePending = true
            continue
          }
          if (spacePending && characters.length && characters.length < maxCharacters) characters.push(' ')
          spacePending = false
          if (characters.length >= maxCharacters) {
            truncated = true
            return false
          }
          characters.push(character)
        }
        return true
      },
      result() {
        const text = characters.join('').trimEnd()
        return { text, size: characters.length - Number(characters.at(-1) === ' '), truncated }
      },
    }
  }

  function visibleText(root, maxCharacters) {
    const output = textBuffer(maxCharacters)
    if (!root || !isVisible(root) || root.closest(excluded)) return output.result()

    // 剪掉整个表格和控件子树，遍历表头时也不会进入嵌套表格。
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, (node) => {
      if (node.nodeType === Node.TEXT_NODE) {
        return node.parentElement.matches(closedDetails) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT
      }
      if (node.matches(excluded) || node.matches(tableSelector) || !isVisible(node)) {
        return NodeFilter.FILTER_REJECT
      }
      return node.localName === 'br' ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP
    })

    function blockParent(element) {
      let parent = element
      while (parent !== root && /^(?:inline|contents)/u.test(styleFor(parent).display)) {
        parent = parent.parentElement
      }
      return parent
    }

    let previousBlock
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (node.nodeType !== Node.TEXT_NODE) {
        output.separate()
        continue
      }
      range.selectNodeContents(node)
      if (![...range.getClientRects()].some(hasArea)) continue

      const block = blockParent(node.parentElement)
      if (block !== previousBlock) output.separate()
      previousBlock = block
      if (!output.add(node.data)) break
    }
    return output.result()
  }

  const main = [...document.querySelectorAll('main,[role="main"]')].find((element) => (
    isVisible(element) && !element.closest(excluded) && !element.closest(tableSelector)
    && (styleFor(element).display === 'contents' || [...element.getClientRects()].some(hasArea))
  ))
  const root = main ?? document.body
  const body = visibleText(root, limits.textCharacters)
  const titleBuffer = textBuffer(limits.titleCharacters)
  titleBuffer.add(document.title)
  const title = titleBuffer.result()
  const tableHeaders = []
  let remainingHeaderCharacters = limits.totalHeaderCharacters
  let truncated = title.truncated || body.truncated
  for (const table of root?.querySelectorAll(tableSelector) ?? []) {
    if (!isVisible(table) || table.closest(excluded)) continue
    const headers = []
    const firstRow = table.localName === 'table' ? table.rows[0] : undefined
    const implicitHeaders = firstRow && [...firstRow.cells].every((cell) => cell.localName === 'th')
    for (const heading of table.querySelectorAll('th,[role="columnheader"]')) {
      if (heading.closest(tableSelector) !== table
        || heading.matches('[role="rowheader"],th[scope="row" i],th[scope="rowgroup" i]')
        || heading.parentElement.closest('td,[role="cell"],[role="gridcell"],[role="rowheader"]')) {
        continue
      }
      // 只接收有列标题语义的单元格，普通数据行中的行标题也可能包含数据。
      if (!heading.matches('[role="columnheader"],th[scope="col" i],th[scope="colgroup" i]')
        && heading.closest('thead')?.closest(tableSelector) !== table
        && (!implicitHeaders || heading.parentElement !== firstRow)) continue

      const available = Math.min(limits.headerCharacters, remainingHeaderCharacters)
      const header = visibleText(heading, available)
      if (tableHeaders.length === limits.tables && (header.text || header.truncated)) {
        truncated = true
        break
      }
      if (headers.length === limits.headersPerTable && (header.text || header.truncated)) {
        truncated = true
        break
      }
      truncated ||= header.truncated
      if (header.text) {
        headers.push(header.text)
        remainingHeaderCharacters -= header.size
      }
    }
    if (headers.length) tableHeaders.push(headers)
    if (truncated && (tableHeaders.length === limits.tables || !remainingHeaderCharacters)) break
  }
  return {
    overview: { url: expectedUrl, title: title.text, text: body.text, table_headers: tableHeaders, truncated },
  }
}
