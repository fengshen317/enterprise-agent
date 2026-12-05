import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import { resolveDeviceTaskReader } from '../device-task.mjs'
import { collectPageOverview } from '../read-overview.mjs'
import { readActiveTable } from '../read-table.mjs'
import { OVERVIEW_LIMITS, SNAPSHOT_LIMITS, parseColumns, parseDeviceTasks, parseServer, postJson } from '../settings.mjs'

const page = 'https://name:secret@example.com/items?access_token=secret#account'

class Element {
  constructor(tag, attributes, ...children) {
    this.tag = tag
    this.attributes = attributes
    this.children = children.filter((child) => child instanceof Element)
    this.nodes = children.map((child) => {
      if (child instanceof Element) {
        child.parentElement = this
        return child
      }
      return { data: child, parentElement: this }
    })
  }

  hasAttribute(name) {
    return Object.hasOwn(this.attributes, name)
  }

  getAttribute(name) {
    return this.attributes[name] ?? null
  }

  matches(selector) {
    return selector.split(',').some((item) => {
      if (!item.startsWith('[')) return item === this.tag
      const [, key, value] = /^\[([a-z-]+)(?:="([^"]+)")?\]$/u.exec(item)
      return value === undefined ? this.hasAttribute(key) : this.getAttribute(key) === value
    })
  }

  closest(selector) {
    return this.matches(selector) ? this : (this.parentElement?.closest(selector) ?? null)
  }

  querySelectorAll(selector) {
    return this.children.flatMap((child) => [
      ...(child.matches(selector) ? [child] : []),
      ...child.querySelectorAll(selector),
    ])
  }

  textNodes() {
    return this.nodes.flatMap((node) => node instanceof Element ? node.textNodes() : [node])
  }
}

const element = (tag, attributes, ...children) => new Element(tag, attributes, ...children)
const header = (...names) => element('tr', {}, ...names.map((name) => element('th', {}, name)))
const bodyRow = (...values) => element('tr', {}, ...values.map(
  (value) => value instanceof Element ? value : element('td', {}, value),
))
const table = (names, ...rows) => element('table', {},
  element('thead', {}, header(...names)),
  element('tbody', {}, ...rows),
)

function read(columns, tables, { expected = page, limits = SNAPSHOT_LIMITS } = {}) {
  const body = element('body', {}, ...tables)
  const document = {
    title: '  测试   列表 ',
    querySelectorAll: (selector) => body.querySelectorAll(selector),
    createTreeWalker: (root) => {
      const nodes = root.textNodes().values()
      return { nextNode: () => nodes.next().value }
    },
    createRange: () => ({
      selectNodeContents(node) {
        this.node = node
      },
      getClientRects() {
        return this.node.parentElement.hasAttribute('unrendered') ? [] : [{ width: 10, height: 10 }]
      },
    }),
  }
  const browser = {
    document,
    location: { href: page },
    URL,
    NodeFilter: { SHOW_TEXT: 4 },
    getComputedStyle: (node) => ({
      display: 'inline',
      visibility: 'visible',
      opacity: '1',
      ...node.getAttribute('style'),
    }),
    expected,
    columns,
    limits,
  }
  // 浏览器执行的是序列化函数，测试同样在无模块闭包的上下文中执行。
  const result = runInNewContext(`(${readActiveTable.toString()})(expected, columns, limits)`, browser)
  return JSON.parse(JSON.stringify(result))
}

test('manifest 仅声明临时标签页、脚本和扩展存储权限', async () => {
  const manifest = JSON.parse(await readFile(new URL('../manifest.json', import.meta.url), 'utf8'))
  assert.equal(manifest.manifest_version, 3)
  assert.equal(manifest.version, '0.5.0')
  assert.deepEqual(manifest.permissions, ['activeTab', 'scripting', 'storage'])
  assert.deepEqual(manifest.optional_host_permissions, [
    'http://*/*', 'https://*/*',
  ])
  assert.deepEqual(manifest.background, { service_worker: 'pairing-worker.mjs', type: 'module' })
  for (const key of ['host_permissions', 'content_scripts', 'externally_connectable']) {
    assert.ok(!Object.hasOwn(manifest, key), key)
  }
})

test('服务器设置保留精确端口，仅允许 HTTPS 和回环 HTTP 地址', () => {
  assert.deepEqual(parseServer('https://sequence.example.com'), {
    origin: 'https://sequence.example.com',
    pattern: 'https://sequence.example.com:443/*',
  })
  assert.deepEqual(parseServer('http://127.0.0.1:8087/'), {
    origin: 'http://127.0.0.1:8087',
    pattern: 'http://127.0.0.1:8087/*',
  })
  for (const input of [
    'http://sequence.example.com', 'https://sequence.example.com/path', 'https://sequence.example.com/?',
    'https://sequence.example.com/#secret', 'https://person:secret@sequence.example.com',
    'file:///tmp/test', 'https://*.example.com', 'http://localhost:0',
  ]) assert.throws(() => parseServer(input), undefined, input)
})

test('列名必须逐项填写且唯一，逗号两侧空白不参与匹配', () => {
  assert.deepEqual(parseColumns('  状态， 排程   名称 '), ['状态', '排程 名称'])
  for (const input of ['', '名称,', '名称,名称', '列'.repeat(81)]) {
    assert.throws(() => parseColumns(input), undefined, input)
  }
})

test('问答任务必须绑定完整页面地址，并通过操作和数据验证', () => {
  const url = 'https://example.com/items?section=one#current'
  const read = { id: 'task-1', url, operation: 'read', columns: ['名称', '状态,结果'], fields: [] }
  const preview = { id: 'task-2', url, operation: 'fill_preview', columns: [], fields: [
    { label: '名称', value: '试点任务' }, { label: '备注', value: '' },
  ] }
  const overview = { id: 'task-3', url, operation: 'overview', columns: [], fields: [] }
  assert.deepEqual(parseDeviceTasks([read, preview, overview], url), [read, preview, overview])
  assert.deepEqual(parseDeviceTasks([], url), [])
  for (const task of [
    { ...read, url: 'https://example.com/items?section=one#other' },
    { ...read, id: '..' },
    { ...read, columns: [] },
    { ...read, columns: ['状态', '状态'] },
    { ...read, operation: 'submit' },
    { ...preview, fields: [{ label: '备注', value: '字'.repeat(501) }] },
    { ...overview, columns: ['状态'] },
    { ...overview, fields: preview.fields },
    { ...overview, fields: undefined },
  ]) assert.throws(() => parseDeviceTasks([task], url))
  assert.throws(() => parseDeviceTasks([read, read], url))
})

test('自动执行与弹窗执行使用同一个受限的页面概览读取器', () => {
  const expected = { func: collectPageOverview, args: [OVERVIEW_LIMITS], resultKey: 'overview' }
  const task = { operation: 'overview', columns: [], fields: [] }
  assert.deepEqual(resolveDeviceTaskReader(task, true), expected)
  assert.deepEqual(resolveDeviceTaskReader(task), expected)
})

test('配对与上传不会发送浏览器凭据或跟随重定向', async (context) => {
  const calls = []
  context.mock.method(globalThis, 'fetch', async (url, options) => {
    calls.push({ url: url.href, options })
    return new Response('{"ok":true}', { status: 200 })
  })
  const server = parseServer('https://sequence.example.com:8443')
  const claim = '/api/browser/pairing/claim'
  const snapshot = '/api/browser/local/snapshot'
  assert.deepEqual(await postJson(server, claim, { code: 'one-time', name: '测试扩展' }), { ok: true })
  assert.deepEqual(await postJson(server, snapshot, { rows: [] }, 'device-token'), { ok: true })
  assert.equal(calls[0].url, server.origin + claim)
  assert.equal(calls[1].url, server.origin + snapshot)
  assert.equal(calls[0].options.headers.Authorization, undefined)
  assert.equal(calls[1].options.headers.Authorization, 'Bearer device-token')
  for (const { options } of calls) {
    assert.equal(options.redirect, 'error')
    assert.equal(options.credentials, 'omit')
    assert.equal(options.referrerPolicy, 'no-referrer')
  }
})

test('按指定顺序提取 HTML 表格并过滤隐藏内容、表单值、嵌套表格和敏感 URL', () => {
  const richCell = element('td', {},
    '运行', element('span', {}, '中'),
    element('span', { hidden: true }, '隐藏值'),
    element('span', { 'aria-hidden': 'true' }, '无障碍隐藏'),
    element('span', { style: { opacity: '0' } }, '透明标签'),
    element('span', { style: { clipPath: 'inset(50%)' } }, '屏幕阅读器专用'),
    element('span', { style: { clip: 'rect(1px, 1px, 1px, 1px)' } }, '裁剪标签'),
    element('span', { unrendered: true }, '无布局文本'),
    element('input', { value: 'password' }),
    element('button', {}, '按钮文字'),
    element('span', { contenteditable: 'true' }, '输入框内容'),
    table(['嵌套列'], bodyRow('嵌套的值')),
  )
  const hiddenRow = element('tr', { style: { display: 'none' } },
    element('td', {}, '隐身'), element('td', {}, '隐身'), element('td', {}, '隐身'),
  )
  const actual = read(['状态', '名称'], [
    table(['名称', '账号', '状态'], bodyRow('日报', '其他列秘密', richCell), hiddenRow),
  ])
  assert.deepEqual(actual, {
    snapshot: {
      url: 'https://example.com/items',
      title: '测试 列表',
      columns: ['状态', '名称'],
      rows: [['运行中', '日报']],
    },
    truncated: false,
  })
})

test('处理 ARIA 表格的显式列位置与隐藏列', () => {
  const ariaRow = (...cells) => element('div', { role: 'row' }, ...cells)
  const cell = (role, index, value, hide = false) => element('div', {
    role,
    'aria-colindex': String(index),
    ...(hide ? { hidden: true } : {}),
  }, value)
  const grid = element('section', { role: 'grid' },
    ariaRow(cell('columnheader', 2, '状态'), cell('columnheader', 6, '名称')),
    ariaRow(cell('gridcell', 2, '运行中'), cell('gridcell', 6, '周报')),
    ariaRow(cell('gridcell', 2, '暂停'), cell('gridcell', 6, '不应出现', true)),
  )
  assert.deepEqual(read(['名称', '状态'], [grid]).snapshot.rows, [['周报', '运行中'], ['', '暂停']])
  assert.match(read(['名'], [grid]).error, /没有包含/u)
})

test('只从 Sequence 声明的字段读取可见文本，并支持空列表', () => {
  const field = (name, value) => element('span', { 'data-sequence-read-column': name }, value)
  const seq = (...rows) => element('section', { 'data-sequence-read-table': '名称,状态' }, ...rows)
  const marked = element('article', { 'data-sequence-read-row': '' },
    field('名称', '日报'), field('状态', '启用'), field('内部备注', '其他内容'), '未标记文字',
  )
  assert.deepEqual(read(['状态', '名称'], [seq(marked)]).snapshot.rows, [['启用', '日报']])
  assert.deepEqual(read(['名称', '状态'], [seq()]).snapshot.rows, [])
  const duplicate = element('div', { 'data-sequence-read-row': '' }, field('名称', '甲'), field('名称', '乙'))
  assert.match(read(['名称'], [seq(duplicate)]).error, /重复的列名/u)
})

test('标签切换和列名匹配存在歧义时不生成快照', () => {
  const first = table(['名称'], bodyRow('日报'))
  assert.match(read(['名称'], [first], { expected: 'https://example.com/other' }).error, /已切换/u)
  assert.match(read(['名称'], [first, table(['名称'], bodyRow('周报'))]).error, /匹配多处/u)
  assert.match(read(['名称'], [table(['名称', '名称'], bodyRow('日报', '周报'))]).error, /匹配多处/u)
})

test('限制总量、行数和单元格长度，不切断 Unicode 字符', () => {
  const cells = Array.from({ length: 5 }, () => bodyRow('🧪'.repeat(6)))
  const t = table(['名称'], ...cells)
  const limit = { ...SNAPSHOT_LIMITS, rows: 3, cellCharacters: 5 }
  const rowLimit = read(['名称'], [t], { limits: limit })
  assert.deepEqual(rowLimit.snapshot.rows, [['🧪'.repeat(5)], ['🧪'.repeat(5)], ['🧪'.repeat(5)]])
  assert.equal(rowLimit.truncated, true)
  const totalLimit = read(['名称'], [t], { limits: { ...limit, totalCharacters: 40 } })
  assert.deepEqual(totalLimit.snapshot.rows, [['🧪'.repeat(5)]])
  assert.equal(totalLimit.truncated, true)
})
