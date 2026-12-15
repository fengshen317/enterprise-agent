import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import ChunkReading from './ChunkReading.vue'
import ControlChunks from './ControlChunks.vue'
import { listDocumentChunks } from '../../api/knowledge'

vi.mock('../../api/knowledge', () => ({
  chunkFigureUrl: () => '/mock-figure',
  listDocumentChunks: vi.fn(async (_id: string, offset: number) => ({
    offset, total: 21, limit: 20, index_run_id: 'batch',
    chunks: Array.from({ length: offset ? 1 : 20 }, (_, i) => ({ content: String(offset + i), available: true })),
  })),
}))

it('阅读时去重章节并对齐表格，切换原始内容和定位时保留原块', async () => {
  const item = {
    content: '章节：部署，表 1\n系统 | Linux\n软件 | Python',
    available: true, positions: [{ kind: 'docx', section: '部署', table: 1 }],
  }
  vi.mocked(listDocumentChunks).mockResolvedValueOnce({
    offset: 0, total: 1, limit: 20, index_run_id: 'test', chunks: [item],
  })
  const view = mount(ControlChunks, { props: { documentId: 'file', versionNumber: 1 } })
  await flushPromises()
  const body = view.get('li button')
  expect(body.text()).not.toContain('章节：')
  expect(body.findAll('.chunk-reading__cell').map(cell => cell.text())).toEqual(['系统', 'Linux', '软件', 'Python'])
  await body.trigger('click')
  expect(view.emitted('select')?.[0]).toEqual([item, 1])
  await view.get('button[aria-label="原始分块"]').trigger('click')
  expect(body.text()).toBe(item.content)
  await view.get('button[aria-label="返回阅读版"]').trigger('click')
  expect(body.findAll('.chunk-reading__cell')).toHaveLength(4)
  view.unmount()
})

it('图前文字和杂字提示不混入原始 OCR', async () => {
  const item = {
    content: '[ER Ea Ea Ea', available: true,
    positions: [{ kind: 'docx', image_context: '摘要清单视图', ocr: true, ocr_warning: 'noise' }],
  }
  vi.mocked(listDocumentChunks).mockResolvedValueOnce({ offset: 0, total: 1, limit: 20, chunks: [item] })
  const view = mount(ControlChunks, { props: { documentId: 'file', versionNumber: 1 } })
  await flushPromises()
  expect(view.get('li button').text()).toContain('摘要清单视图')
  expect(view.get('li button').text()).toContain('疑似 OCR 杂字')
  await view.get('button[aria-label="原始分块"]').trigger('click')
  expect(view.get('li button').text()).toBe(item.content)
  view.unmount()
})

it('滚到底部连续追加同批次分块，回滚不丢失首屏和选中态', async () => {
  const view = mount(ControlChunks, { props: { documentId: 'file', versionNumber: 1, selectedNumber: 2 } })
  await flushPromises()
  const list = view.get('ol')
  Object.defineProperties(list.element, { scrollHeight: { value: 1000 }, clientHeight: { value: 300 } })
  list.element.scrollTop = 700
  await list.trigger('scroll')
  await flushPromises()
  expect(listDocumentChunks).toHaveBeenLastCalledWith('file', 20, 20, 'batch', expect.any(AbortSignal))
  expect(view.findAll('li')).toHaveLength(21)
  expect(list.element.scrollTop).toBe(700)
  list.element.scrollTop = 0
  await list.trigger('scroll')
  expect(view.get('li [aria-pressed=true]').text()).toBe('1')
  expect(view.emitted('clear')).toHaveLength(1)
  const signal = vi.mocked(listDocumentChunks).mock.calls[0][4]
  view.unmount()
  expect(signal?.aborted).toBe(true)
})

it('原文翻页只展示对应块，按同一批次补齐跨批次分页的页面', async () => {
  const chunk = (page: number, content: string) => ({ content, available: true, positions: [{ kind: 'pdf', page }] })
  const batch = { total: 4, limit: 2, index_run_id: 'same' }
  vi.mocked(listDocumentChunks)
    .mockResolvedValueOnce({ ...batch, offset: 0, chunks: [chunk(1, '前页'), chunk(2, '本页上')] })
    .mockResolvedValueOnce({ ...batch, offset: 2, chunks: [chunk(2, '本页下'), chunk(4, '后页')] })
  const view = mount(ControlChunks, { props: { documentId: 'pdf', versionNumber: 1, sourcePage: 1 } })
  await flushPromises()
  expect(view.findAll('li')).toHaveLength(1)
  await view.setProps({ sourcePage: 2 })
  await flushPromises()
  expect(view.findAll('li')).toHaveLength(2)
  expect(view.text()).not.toContain('前页')
  await view.get('li button').trigger('click')
  expect(view.emitted('select')?.[0]?.[1]).toBe(2)
  await view.setProps({ sourcePage: 3 })
  expect(view.text()).toContain('本页没有对应分块')
  await view.get('[aria-label="全部分块"]').trigger('click')
  expect(view.findAll('li')).toHaveLength(4)
  view.unmount()
})

it('Word 只按预览正文匹配，不用段号猜页码', async () => {
  const chunks = ['采购申请需要部门负责人审核', '合同归档需要签字确认'].map(content => ({
    content: '章节：制度\n' + content, available: true, positions: [{ kind: 'docx', paragraph_start: 1 }],
  }))
  vi.mocked(listDocumentChunks).mockResolvedValueOnce({ total: 2, offset: 0, limit: 20, chunks })
  const view = mount(ControlChunks, { props: { documentId: 'word', versionNumber: 1, sourcePage: 1, pageText: '合同归档需要 签字确认' } })
  await flushPromises()
  expect(view.findAll('li')).toHaveLength(1)
  expect(view.get('li').text()).toContain('合同归档')
  view.unmount()
})

it('全部分块连续点击第 5、3、5 块，原文回传页码不重置列表', async () => {
  const chunks = [1, 1, 2, 2, 2, 2].map((page, ordinal) => ({
    content: String(ordinal + 1), ordinal, available: true, positions: [{ kind: 'pdf', page }],
  }))
  vi.mocked(listDocumentChunks).mockResolvedValueOnce({ total: 6, limit: 20, offset: 0, chunks })
  const view = mount(ControlChunks, { props: { documentId: 'pdf', versionNumber: 1, sourcePage: 1 } })
  await flushPromises()
  await view.get('[aria-label="全部分块"]').trigger('click')
  const list = view.get('ol').element
  list.scrollTop = 480
  for (const number of [5, 3, 5]) {
    await view.get('[aria-label="定位第 ' + number + ' 块原文"]').trigger('click')
    expect(view.emitted('select')?.at(-1)?.[1]).toBe(number)
    await view.setProps({ sourcePage: 2, selectedNumber: number })
    expect(list.scrollTop).toBe(480)
    expect(view.get('li button[aria-pressed=true]').text()).toBe(String(number))
  }
  view.unmount()
})

it('目录页码单独对齐，合并表格保留跨行跨列', async () => {
  const view = mount(ChunkReading, { props: { item: {
    content: '目录\n第一章\t12', available: true, positions: [{ kind: 'pdf', layout_type: 'toc' }],
  } } })
  expect(view.get('.chunk-reading__page').text()).toBe('12')
  await view.setProps({ item: {
    content: '表 1\n模块 | 一\n| 二', available: true,
    positions: [{ kind: 'docx', table: 1, cells: [[1, 1, 2, 2, '模块'], [1, 3, 1, 1, '一'], [2, 3, 1, 1, '二']] }],
  } })
  expect(view.findAll('.chunk-reading__cell')).toHaveLength(3)
  expect(view.get('.chunk-reading__cell').attributes('style')).toContain('span 2')
  await view.setProps({ raw: true })
  expect(view.text()).toContain('模块 | 一')
})

it('分块展示同一来源的图片和有序步骤，原始模式可还原', async () => {
  const item = {
    content: '模型生成的图表描述\n步骤表（按原表顺序）\n1. 校对\n2. 批准\n审批配置',
    ordinal: 0, available: true, positions: [{ kind: 'docx', generated: true, figure_type: 'steps', has_figure: true }],
  }
  vi.mocked(listDocumentChunks).mockResolvedValueOnce({
    offset: 0, total: 1, limit: 20, index_run_id: 'figure', chunks: [item],
  })
  const view = mount(ControlChunks, { props: { documentId: 'file', versionNumber: 1 } })
  await flushPromises()
  expect(view.get('li img').attributes('src')).toBe('/mock-figure')
  expect(view.findAll('.chunk-reading__step').map(node => node.text())).toEqual(['1. 校对', '2. 批准'])
  await view.get('button[aria-label="原始分块"]').trigger('click')
  expect(view.find('li img').exists()).toBe(false)
  expect(view.get('li button').text()).toBe(item.content)
  view.unmount()
})

it('图片表格按表头、空格与数据行展示，缺列时完整回退，原始模式不改写', async () => {
  const prefix = '章节：审批，图片文字\n'
  const markdown = '| 步骤 | 备注 | 打回点 |\n|---|---|---|\n| 校对 |  | ☑是 |\n| 批准 | <b>按原文</b> | ☐是 |'
  const position = { kind: 'docx', section: '审批', image: 1, ocr: true, layout_type: 'image_table',
    image_row_start: 5, image_row_end: 6, table_source: 'grid' }
  const item = { content: prefix + markdown, available: true, positions: [position] }
  const view = mount(ChunkReading, { props: { item } })
  expect(view.findAll('[role=columnheader]').map(c => c.text())).toEqual(['步骤', '备注', '打回点'])
  expect(view.findAll('[role=cell]').map(c => c.text())).toEqual(['校对', '', '☑是', '批准', '<b>按原文</b>', '☐是'])
  expect(view.find('b').exists()).toBe(false)
  expect(view.text()).toContain('第 5–6 行')
  await view.setProps({ raw: true })
  expect(view.text()).toBe(item.content)
  await view.setProps({ raw: false, item: { ...item, content: prefix + markdown.replace('校对 |  |', '校对 |') } })
  expect(view.find('[role=table]').exists()).toBe(false)
  expect(view.text()).toContain('| 校对 | ☑是 |')
  view.unmount()
})

it('分图原文和连线解读可分别定位，图号、预算和降级结果清晰', async () => {
  const position = { kind: 'pdf', page: 17, figure_part: 2, figure_parts: 6,
    figure_id: 'page-17-part-2', figure_type: 'flowchart', visual_model: 'vl', review_reason: 'diagram' }
  const image = { content: '分图 2\n节点：甲、乙、丙\n标注：驳回', ordinal: 0, available: true,
    positions: [{ ...position, has_figure: true, ocr: true, ocr_source: 'vision', visual_fallback: true,
      visual_review: { candidates: 22, completed: 3, budget_reached: true, reused: 2, retries: 1, failed: 1 } }] }
  const edge = { content: '分图 2 · 连线解读\n丙 → 甲\n丙 → 乙', ordinal: 1, available: true,
    positions: [{ ...position, generated: true, layout_type: 'flow_edges' }] }
  vi.mocked(listDocumentChunks).mockResolvedValueOnce({
    offset: 0, total: 2, limit: 20, index_run_id: 'batch', chunks: [image, edge],
  })
  const view = mount(ControlChunks, { props: { documentId: 'file', versionNumber: 1, sourcePage: 17 } })
  await flushPromises()
  expect(view.text()).toContain('已复核 3 / 22')
  expect(view.text()).toContain('复用 2 张')
  expect(view.text()).toContain('重试 1 次')
  expect(view.text()).toContain('失败 1 张')
  expect(view.text()).toContain('时限')
  expect(view.text()).not.toContain('模型生成描述')
  const [first, second] = view.findAll('li')
  expect(first.text()).toContain('分图 2 / 6')
  expect(first.text()).toContain('驳回')
  expect(second.text()).toContain('连线解读')
  expect(second.findAll('.chunk-reading__edge').map(node => node.text())).toEqual(['丙 → 甲', '丙 → 乙'])
  await second.get('button').trigger('click')
  expect(view.emitted('select')?.at(-1)).toEqual([edge, 2])
  await view.get('button[aria-label="原始分块"]').trigger('click')
  expect(second.get('button').text()).toBe(edge.content)
  view.unmount()
})

it('分层架构中缩写和组件保持原顺序，不臆造箭头', async () => {
  const item = { content: '图片文字\n展现层\nPC端\n服务层\nSSO\nOAuth\nAPI',
    available: true, positions: [{ kind: 'docx', image: 1, ocr_source: 'vision', figure_type: 'architecture' }] }
  const view = mount(ChunkReading, { props: { item } })
  expect(view.findAll('.chunk-reading__label').map(c => c.text())).toEqual(['展现层', 'PC端', '服务层', 'SSO', 'OAuth', 'API'])
  expect(view.text()).not.toContain('→')
  await view.setProps({ raw: true })
  expect(view.text()).toBe(item.content)
})

it('局部复核只标注红框范围并保留原来的本地 OCR', async () => {
  const image = { content: '借阅中', ordinal: 0, available: true, positions: [{
    kind: 'pdf', page: 12, ocr: true, ocr_source: 'vision', layout_type: 'highlight',
    highlight_index: 1, highlight_count: 2, visual_review: { candidates: 3, completed: 3, focused: 1 },
  }] }
  const local = { content: '本地识别原有文字', ordinal: 1, available: true, positions: [{ kind: 'pdf', page: 12, ocr: true }] }
  vi.mocked(listDocumentChunks).mockResolvedValueOnce({
    offset: 0, total: 2, limit: 20, index_run_id: 'batch', chunks: [image, local],
  })
  const view = mount(ControlChunks, { props: { documentId: 'file', versionNumber: 1, sourcePage: 12 } })
  await flushPromises()
  expect(view.text()).toContain('1 张为局部复核')
  expect(view.text()).toContain('红框 1 / 2')
  expect(view.text()).toContain(local.content)
  await view.get('button[aria-label="原始分块"]').trigger('click')
  expect(view.get('li button').text()).toBe('借阅中')
  view.unmount()
})

it('同一行的架构层名与组件分开展示，原始分块保留冒号和换行', async () => {
  const item = { content: '图片文字\n展现层：PC端、移动端\n服务层：统一认证、API\n其他业务系统：ERP',
    available: true, positions: [{ kind: 'docx', image: 1, ocr_source: 'vision', figure_type: 'architecture' }] }
  const view = mount(ChunkReading, { props: { item } })
  expect(view.findAll('.chunk-reading__label--section').map(c => c.text())).toEqual(['展现层', '服务层', '其他业务系统'])
  expect(view.findAll('.chunk-reading__label').map(c => c.text())).toEqual([
    '展现层', 'PC端、移动端', '服务层', '统一认证、API', '其他业务系统', 'ERP',
  ])
  await view.setProps({ raw: true })
  expect(view.text()).toBe(item.content)
})

it('低质量长 OCR 在对照时可单独展开，不影响定位和原始分块', async () => {
  const item = { content: '文本 ER ER 杂字保留\n'.repeat(20).trim(),
    available: true, positions: [{ kind: 'pdf', page: 3, ocr: true, ocr_warning: 'noise', ocr_source: 'image' }] }
  vi.mocked(listDocumentChunks).mockResolvedValueOnce({ offset: 0, total: 1, limit: 20, chunks: [item] })
  const view = mount(ControlChunks, { props: { documentId: 'file', versionNumber: 1, sourcePage: 3 } })
  await flushPromises()
  const toggle = view.get('.control-chunks__expand')
  const content = view.get('[aria-label="定位第 1 块原文"]')
  expect(toggle.attributes('aria-expanded')).toBe('false')
  expect(content.find('.chunk-reading--collapsed').exists()).toBe(true)
  await toggle.trigger('click')
  expect(view.emitted('select')).toBeUndefined()
  expect(toggle.attributes('aria-expanded')).toBe('true')
  expect(content.find('.chunk-reading--collapsed').exists()).toBe(false)
  await content.trigger('click')
  expect(view.emitted('select')?.[0]).toEqual([item, 1])
  await view.get('button[aria-label="原始分块"]').trigger('click')
  expect(view.find('.control-chunks__expand').exists()).toBe(false)
  expect(content.text()).toBe(item.content)
  view.unmount()
})

it('从跟随原文切回全部分块时，选中行仍在右侧视野中', async () => {
  const chunks = [1, 1, 2, 3, 3].map((page, ordinal) => ({
    content: String(ordinal + 1), ordinal, available: true, positions: [{ kind: 'pdf', page }],
  }))
  vi.mocked(listDocumentChunks).mockResolvedValueOnce({ total: 5, limit: 20, offset: 0, chunks })
  const view = mount(ControlChunks, { props: { documentId: 'pdf', versionNumber: 1, sourcePage: 3, selectedNumber: 5 } })
  await flushPromises()
  const list = view.get('ol').element
  const row = view.get('[aria-pressed=true].control-chunks__content').element.parentElement!
  Object.defineProperty(row, 'offsetTop', { get: () => list.children.length === 5 ? 800 : 180 })
  Object.defineProperty(list, 'clientHeight', { value: 400 })
  await view.get('[aria-label="全部分块"]').trigger('click')
  await flushPromises()
  expect(list.scrollTop).toBe(800)
  expect(view.emitted('select')).toBeUndefined()
  await view.get('[aria-label="跟随原文"]').trigger('click')
  await flushPromises()
  expect(list.scrollTop).toBe(180)
  view.unmount()
})


it('并排截图在分块内按原图位置单独阅读，字段值与其他截图隔离', async () => {
  const image = { content: '所属部门\t产品质量部\n文件密级\t非涉密', ordinal: 0, available: true, positions: [{
    kind: 'pdf', page: 19, ocr: true, ocr_source: 'image', layout_type: 'image_panel',
    panel: 1, screen_count: 4, has_figure: true,
  }] }
  vi.mocked(listDocumentChunks).mockResolvedValueOnce({
    offset: 0, total: 1, limit: 20, index_run_id: 'batch', chunks: [image],
  })
  const view = mount(ControlChunks, { props: { documentId: 'file', versionNumber: 1, sourcePage: 19 } })
  await flushPromises()
  expect(view.text()).toContain('截图 1 / 4')
  expect(view.get('.control-chunks__item--screen .control-chunks__figure').text()).toBe('放大截图')
  expect(view.findAll('.chunk-reading__screen-line').map(line => line.text())).toEqual(['所属部门产品质量部', '文件密级非涉密'])
  view.unmount()
})


it('有图标位置证据时阅读版只收起对应前缀，原始分块逐字保留', async () => {
  const image = { content: 'Gy 查看流程状态\n国查看流程图\n国内文件\n口', ordinal: 0, available: true, positions: [{
    kind: 'pdf', page: 19, ocr: true, layout_type: 'image_panel', panel: 1, screen_count: 4,
    screen_icons: [['Gy 查看流程状态', 'Gy'], ['国查看流程图', '国'], ['口', '口'], ['国内文件', '非前缀']],
  }] }
  vi.mocked(listDocumentChunks).mockResolvedValueOnce({
    offset: 0, total: 1, limit: 20, index_run_id: 'batch', chunks: [image],
  })
  const view = mount(ControlChunks, { props: { documentId: 'file', versionNumber: 1, sourcePage: 19 } })
  await flushPromises()
  expect(view.findAll('.chunk-reading__screen-line').map(row => row.text())).toEqual(['查看流程状态', '查看流程图', '国内文件'])
  await view.get('button[aria-label="原始分块"]').trigger('click')
  expect(view.get('.control-chunks__content').text()).toBe(image.content)
  view.unmount()
})

it('阅读模式显示服务端清洗后的 OCR，切换原始分块仍能逐字核对', async () => {
  const item = { content: 'Ee Eis EE\nISO-9001\n版本号\tV1.0', reading_content: 'ISO-9001\n版本号\tV1.0',
    available: true, positions: [{ ocr: true, ocr_warning: 'noise', page: 9 }] }
  const view = mount(ChunkReading, { props: { item } })
  expect(view.text()).toContain('ISO-9001')
  expect(view.text()).not.toContain('Ee Eis EE')
  await view.setProps({ raw: true })
  expect(view.text()).toBe(item.content)
  view.unmount()
})
