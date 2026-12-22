import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, expect, it, vi } from 'vitest'
import { ApiError } from '../../api/client'
import * as control from '../../api/documentControl'
import * as knowledge from '../../api/knowledge'
import ControlInboxView from './ControlInboxView.vue'
import ControlVersion from './ControlVersion.vue'
import DocumentPreview from '../knowledge/DocumentPreview.vue'

vi.mock('../../api/documentControl', async importOriginal => ({
  ...await importOriginal<typeof control>(),
  getControlInbox: vi.fn(),
  getLibraryWorkflow: vi.fn(),
  decideControlledVersion: vi.fn(),
  acknowledgeControlIssue: vi.fn(),
}))
vi.mock('../../api/knowledge', async importOriginal => ({
  ...await importOriginal<typeof knowledge>(),
  getKnowledgeDocument: vi.fn(),
  listDocumentVersions: vi.fn(),
  getDocumentPreviewPageCount: vi.fn(),
  getDocumentVersionDiff: vi.fn(),
  listDocumentChunks: vi.fn(),
  readParsedDocument: vi.fn(),
}))

const revision: knowledge.KnowledgeDocument = {
  id: 'v3', kb_id: 'quality', version_number: 3, name: '来料验收.md', mime: 'text/markdown', size: 512,
  sha256: '', status: 'ready', error_code: null, error_message: null, progress: 1, chunk_count: 2, token_count: 180,
  created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z', change_summary: '更改留存时限',
}
const strategy: knowledge.KnowledgeChunkStrategy = {
  id: 'paragraph-v1', format: 'markdown', description: '按段落分块。',
  max_chunk_characters: 1500, long_span_overlap_characters: 120, max_context_characters: 300,
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(control.getLibraryWorkflow).mockResolvedValue({
    issues: [], members: [], settings_version: 1,
    revisions: [{ document_id: 'v3', status: 'review', expected_current_id: 'v1', reviewer_id: 'r',
      reviewer_name: '王敏', current_node_name: '质量复核', current_assignees: [{ user_id: 'r', display_name: '王敏' }],
      comment: null, state_version: 5 }],
  })
  vi.mocked(knowledge.getKnowledgeDocument).mockResolvedValue(revision)
  vi.mocked(knowledge.listDocumentVersions).mockResolvedValue([revision, { ...revision, id: 'v2', version_number: 2, is_current: true }])
  vi.mocked(knowledge.getDocumentVersionDiff).mockResolvedValue({ lines: ['-待复核', '+当天复核'], truncated: false })
})

it('审核对比使用送审时冻结的基线，批准不触发发布', async () => {
  vi.mocked(control.getControlInbox).mockResolvedValueOnce({
    reviews: [{ document_id: 'v3', kb_id: 'quality', version_number: 3, name: revision.name, expected_current_id: 'v1' }], receipts: [], reminders: [],
  }).mockResolvedValueOnce({ reviews: [], receipts: [], reminders: [] })
  const view = mount(ControlInboxView)
  await flushPromises()
  await view.findAll('button').find(button => button.text() === '打开审批')!.trigger('click')
  await flushPromises()
  expect(knowledge.getDocumentVersionDiff).toHaveBeenCalledWith('v3', 'v1')
  expect(view.find('[aria-label="并排正文差异"]').exists()).toBe(false)
  await view.findAll('button').find(button => button.text() === '查看文档')!.trigger('click')
  await flushPromises()
  expect(view.text()).toContain('+当天复核')
  expect(view.find('[aria-label="文件发布流程"]').exists()).toBe(false)
  expect(view.find('[aria-label="并排正文差异"]').exists()).toBe(true)
  await view.findAll('button').find(button => button.text() === '审批流程')!.trigger('click')
  await flushPromises()
  expect(view.text()).toContain('质量复核 · 待 王敏')
  expect(view.text()).not.toContain('发布并发放')
  await view.findAll('button').find(button => button.text() === '批准待发布')!.trigger('click')
  await flushPromises()
  expect(control.decideControlledVersion).toHaveBeenCalledWith('v3', 'approve', '', 5)
  expect(view.text()).toContain('等待文控管理员发布')
  view.unmount()
})

it('打开收文只读原文，确认操作才写入签收', async () => {
  const receipt = { issue_id: 'issue-3', document_id: 'v3', kb_id: 'quality', version_number: 3, name: revision.name }
  vi.mocked(control.getControlInbox).mockResolvedValueOnce({ reviews: [], receipts: [{ ...receipt, acknowledged_at: null }], reminders: [] })
    .mockResolvedValueOnce({ reviews: [], receipts: [{ ...receipt, acknowledged_at: '2026-12-01T00:00:00Z' }], reminders: [] })
  vi.mocked(knowledge.getKnowledgeDocument).mockResolvedValue({ ...revision, is_current: true })
  const view = mount(ControlInboxView, { global: { stubs: { DocumentPreview: true } } })
  await flushPromises()
  await view.findAll('button').find(button => button.text() === '查看并签收')!.trigger('click')
  await flushPromises()
  expect(knowledge.getKnowledgeDocument).toHaveBeenCalledWith('v3')
  expect(control.acknowledgeControlIssue).not.toHaveBeenCalled()
  await view.findAll('button').find(button => button.text() === '确认签收')!.trigger('click')
  await flushPromises()
  expect(control.acknowledgeControlIssue).toHaveBeenCalledExactlyOnceWith('issue-3')
  expect(view.text()).toContain('签收于')
  view.unmount()
})

it('文件阅读与审批流程分别展示，切换流程不挂载原文预览', async () => {
  const view = mount(ControlVersion, {
    props: { documentId: 'v3', canManage: true },
    global: { stubs: { DocumentPreview: true } },
  })
  await flushPromises()
  expect(view.findComponent(DocumentPreview).exists()).toBe(true)
  expect(view.find('[aria-label="文件发布流程"]').exists()).toBe(false)
  expect(view.find('.document-control__decision').exists()).toBe(false)
  await view.findAll('button').find(button => button.text() === '审批流程')!.trigger('click')
  expect(view.findComponent(DocumentPreview).exists()).toBe(false)
  expect(view.find('[aria-label="文件发布流程"]').exists()).toBe(true)
  expect(view.find('[aria-label="解析诊断"]').exists()).toBe(false)
  expect(view.find('[aria-label="文件详情视图"]').exists()).toBe(false)
  await view.findAll('button').find(button => button.text() === '查看文档')!.trigger('click')
  expect(view.findComponent(DocumentPreview).exists()).toBe(true)
  expect(view.find('[aria-label="文件发布流程"]').exists()).toBe(false)
  view.unmount()
})

it('详情中的草稿解析完毕后可直接送审', async () => {
  vi.useFakeTimers()
  vi.mocked(knowledge.getKnowledgeDocument).mockResolvedValueOnce({ ...revision, status: 'parsing' }).mockResolvedValueOnce(revision)
  const view = mount(ControlVersion, {
    props: {
      documentId: 'v3', canManage: true, initialView: 'workflow',
      workflow: {
        revisions: [{ document_id: 'v3', status: 'draft', reviewer_id: null, reviewer_name: null, comment: '', expected_current_id: null }],
        members: [{ user_id: 'owner', display_name: '文控员' }, { user_id: 'reviewer', display_name: '审核人' }],
        issues: [],
        settings_version: 0,
      },
    },
    global: { stubs: { DocumentPreview: true } },
  })
  try {
    await flushPromises()
    expect(view.text()).not.toContain('指定审批人')
    await vi.advanceTimersByTimeAsync(5000)
    expect(view.text()).toContain('指定审批人')
    expect(knowledge.getKnowledgeDocument).toHaveBeenCalledTimes(2)
  } finally {
    view.unmount()
    vi.useRealTimers()
  }
})

it('全文回到跨页分块时保持当前批次与原文序号', async () => {
  const chunks = Array.from({ length: 25 }, (_, ordinal) => ({
    ordinal, content: '资料' + ordinal, available: true, positions: [{ kind: 'pdf', page: ordinal + 1 }],
  }))
  vi.mocked(knowledge.readParsedDocument).mockResolvedValue({ chunks, run: 'r3' })
  vi.mocked(knowledge.listDocumentChunks).mockResolvedValue({
    chunks, index_run_id: 'r3', total: 25, limit: 100, offset: 0,
  })
  const view = mount(ControlVersion, {
    props: { documentId: 'v3', canManage: true },
    global: { stubs: { DocumentPreview: true } },
  })
  await flushPromises()
  const click = async (label: string) => {
    await view.findAll('button').find(b => b.text() === label)!.trigger('click')
    await flushPromises()
  }
  await click('解析全文')
  await click('查看分块 24')
  expect(knowledge.listDocumentChunks).toHaveBeenCalledWith('v3', 0, 100, 'r3', expect.any(AbortSignal))
  expect(view.findAll('.control-chunks__item')).toHaveLength(25)
  expect(view.getComponent(DocumentPreview).props('selectedNumber')).toBe(24)
  await click('解析全文')
  expect(knowledge.readParsedDocument).toHaveBeenLastCalledWith('v3', expect.any(AbortSignal), 'r3')
  expect(view.get('.parsed-text__catalog [aria-current=true]').text()).toContain('第 24 页')
  view.unmount()
})

it('分块用选中版本读取，并在切换版本时忽略仍在加载的旧批次', async () => {
  let resolveOldPage!: (page: knowledge.KnowledgeChunkPage) => void
  vi.mocked(knowledge.listDocumentChunks)
    .mockReturnValueOnce(new Promise(resolve => { resolveOldPage = resolve }))
    .mockResolvedValueOnce({ total: 0, offset: 0, limit: 20, version_number: 2, index_run_id: null, strategy, chunks: [] })

  const view = mount(ControlVersion, {
    props: { documentId: 'v3', canManage: true },
    global: { stubs: { DocumentPreview: true } },
  })
  await flushPromises()
  expect(knowledge.listDocumentChunks).not.toHaveBeenCalled()
  const openChunks = () => view.findAll('button').find(button => button.text() === '查看分块明细')!.trigger('click')
  await openChunks()
  expect(view.get('dialog').classes()).toContain('control-dialog--reader')
  expect(knowledge.listDocumentChunks).toHaveBeenNthCalledWith(1, 'v3', 0, 100, undefined, expect.any(AbortSignal))
  await view.get('select').setValue('v2')
  expect(view.get('dialog').classes()).not.toContain('control-dialog--reader')
  expect(view.find('[aria-label="分块明细"]').exists()).toBe(false)
  await openChunks()
  resolveOldPage({ total: 1, offset: 0, limit: 20, chunks: [{ content: '旧版块正文', available: true }] })
  await flushPromises()

  expect(knowledge.listDocumentChunks).toHaveBeenNthCalledWith(2, 'v2', 0, 100, undefined, expect.any(AbortSignal))
  const panel = view.get('[aria-label="分块明细"]')
  expect(panel.text()).toContain('V2')
  expect(panel.text()).toContain('此版本暂无已索引的分块')
  expect(panel.get('.control-chunks__header').findAll('button')).toHaveLength(0)
  expect(panel.text()).not.toContain('旧版块正文')
  view.unmount()
})

it('允许选取任意两版并交换比较方向，视觉覆盖不足时引导核对原件', async () => {
  vi.mocked(knowledge.listDocumentVersions).mockResolvedValue([
    { ...revision, is_current: true },
    { ...revision, id: 'v2', version_number: 2 },
    { ...revision, id: 'v1', version_number: 1 },
  ])
  vi.mocked(knowledge.getDocumentVersionDiff).mockResolvedValue({
    lines: [], truncated: false, source: 'visual_only', coverage: '扫描原件需要人工核对。',
  })
  const view = mount(ControlVersion, {
    props: { documentId: 'v3' },
    global: { stubs: { DocumentPreview: true } },
  })
  const click = (label: string) => view.findAll('button').find(button => button.text() === label)!.trigger('click')
  await flushPromises()
  await click('版本比对')
  const section = view.get('[aria-label="正文差异"]')
  await section.findAll('select')[0].setValue('v1')
  await flushPromises()
  expect(knowledge.getDocumentVersionDiff).toHaveBeenLastCalledWith('v3', 'v1')
  expect(section.text()).toContain('扫描原件需要人工核对')
  expect(section.text()).not.toContain('未发现差异')
  await click('并排核对原文')
  expect(section.findAll('document-preview-stub')).toHaveLength(2)
  await section.findAll('select')[1].setValue('v1')
  await flushPromises()
  expect(knowledge.getDocumentVersionDiff).toHaveBeenLastCalledWith('v1', 'v3')
  view.unmount()
})

it('并排原文核对两版实际预览页数，并取消已关闭的请求', async () => {
  const target = { ...revision, name: '来料验收.docx', preview_status: 'ready' as const }
  vi.mocked(knowledge.getKnowledgeDocument).mockResolvedValue(target)
  vi.mocked(knowledge.listDocumentVersions).mockResolvedValue([target, { ...target, id: 'v2', version_number: 2 }])
  vi.mocked(knowledge.getDocumentPreviewPageCount).mockImplementation(async id => id === 'v2' ? 65 : 62)
  const view = mount(ControlVersion, {
    props: { documentId: 'v3' },
    global: { stubs: { DocumentPreview: true } },
  })
  try {
    const click = (label: string) => view.findAll('button').find(button => button.text() === label)!.trigger('click')
    await flushPromises()
    await click('版本比对')
    expect(knowledge.getDocumentPreviewPageCount).not.toHaveBeenCalled()
    await click('并排核对原文')
    await flushPromises()
    expect(view.text()).toContain('预览页数从 65 页变为 62 页')
    expect(view.text()).toContain('V2 原文 · 65 页')

    const readSignal = vi.mocked(knowledge.getDocumentPreviewPageCount).mock.calls[0]![1]
    await click('收起两版原文')
    expect(readSignal.aborted).toBe(true)
    expect(view.text()).not.toContain('预览页数从')

    vi.mocked(knowledge.getDocumentPreviewPageCount).mockResolvedValue(62)
    await click('并排核对原文')
    await flushPromises()
    expect(view.text()).toContain('V2 原文 · 62 页')
    expect(view.text()).not.toContain('预览页数从')
  } finally {
    view.unmount()
  }
})

it('分块展示原文、位置和字符数，自动追加遇到索引更新可重新加载', async () => {
  let rejectNext!: (reason: unknown) => void
  vi.mocked(knowledge.listDocumentChunks)
    .mockResolvedValueOnce({
      total: 21, offset: 0, limit: 20, version_number: 3, index_run_id: 'batch-1', strategy,
      chunks: [{
        content: '验收记录', available: true, ordinal: 0, char_count: 4,
        positions: [{ kind: 'pdf', page: 2 }, { paragraph_start: 5, paragraph_end: 6 }],
      }],
    })
    .mockImplementationOnce(() => new Promise((_, reject) => { rejectNext = reject }))
    .mockResolvedValueOnce({
      total: 1, offset: 0, limit: 20, index_run_id: 'batch-2',
      chunks: [{ content: '新批次正文', available: true }],
    })

  const view = mount(ControlVersion, {
    props: { documentId: 'v3', canManage: true },
    global: { stubs: { DocumentPreview: true } },
  })
  const click = (label: string) => view.findAll('button').find(button => button.text() === label)!.trigger('click')
  await flushPromises()
  await click('查看分块明细')
  await flushPromises()
  const panel = view.get('[aria-label="分块明细"]')
  expect(panel.text()).toContain('第 1 块')
  expect(panel.text()).toContain('第 2 页 · 第 5–6 段')
  expect(panel.text()).toContain('4 字符')
  expect(panel.text()).toContain('验收记录')
  expect(knowledge.listDocumentChunks).toHaveBeenNthCalledWith(2, 'v3', 1, 100, 'batch-1', expect.any(AbortSignal))
  rejectNext(new ApiError('批次冲突', 409))
  await flushPromises()
  expect(panel.get('[role="alert"]').text()).toContain('分块索引批次已变化')
  expect(panel.text()).not.toContain('验收记录')
  await click('重新加载分块')
  await flushPromises()
  expect(knowledge.listDocumentChunks).toHaveBeenNthCalledWith(3, 'v3', 0, 100, undefined, expect.any(AbortSignal))
  expect(panel.text()).toContain('新批次正文')
  view.unmount()
})

it('文件详情双栏点击分块后联动同一版本原文并在换版时清除选中', async () => {
  const chunk: knowledge.KnowledgeChunkItem = {
    content: '第二页设备记录', available: true, ordinal: 0, positions: [{ kind: 'pdf', page: 2 }],
  }
  vi.mocked(knowledge.listDocumentChunks).mockResolvedValue({
    total: 1, offset: 0, limit: 20, version_number: 3, index_run_id: 'batch-1', chunks: [chunk],
  })
  const view = mount(ControlVersion, {
    props: { documentId: 'v3', canManage: true },
    global: { stubs: { DocumentPreview: true } },
  })
  try {
    await flushPromises()
    await view.findAll('button').find(button => button.text() === '查看分块明细')!.trigger('click')
    await flushPromises()
    expect(view.find('.document-control__source-review--split').exists()).toBe(true)
    await view.get('[aria-label="定位第 1 块原文"]').trigger('click')
    expect(view.get('[aria-label="定位第 1 块原文"]').attributes('aria-pressed')).toBe('true')
    expect(view.getComponent(DocumentPreview).props('selectedChunk')).toMatchObject(chunk)
    const preview = view.getComponent(DocumentPreview)
    expect(preview.props('comparing')).toBe(true)
    preview.vm.$emit('sourcePage', 5)
    await flushPromises()
    expect(preview.props('selectedChunk')).toBeUndefined()
    await view.findAll('button').find(button => button.text() === '收起分块明细')!.trigger('click')
    expect(view.get('dialog').classes()).not.toContain('control-dialog--reader')
    expect(view.getComponent(DocumentPreview).vm).toBe(preview.vm)
    await view.findAll('button').find(button => button.text() === '查看分块明细')!.trigger('click')
    await view.get('select').setValue('v2')
    expect(view.find('.document-control__source-review--split').exists()).toBe(false)
    expect(view.getComponent(DocumentPreview).props('selectedChunk')).toBeUndefined()
  } finally {
    view.unmount()
  }
})

it('分块读取权限被撤销后清除旧内容与原文选中状态', async () => {
  let rejectNext!: (reason: unknown) => void
  vi.mocked(knowledge.listDocumentChunks)
    .mockResolvedValueOnce({ total: 2, offset: 0, limit: 20, index_run_id: 'batch', chunks: [{ content: '受限内容', available: true }] })
    .mockImplementationOnce(() => new Promise((_, reject) => { rejectNext = reject }))
  const view = mount(ControlVersion, {
    props: { documentId: 'v3' }, global: { stubs: { DocumentPreview: true } },
  })
  try {
    await flushPromises()
    await view.findAll('button').find(button => button.text() === '查看分块明细')!.trigger('click')
    await flushPromises()
    await view.get('[aria-label="定位第 1 块原文"]').trigger('click')
    rejectNext(new ApiError('无权读取', 403))
    await flushPromises()
    expect(view.find('[aria-label="定位第 1 块原文"]').exists()).toBe(false)
    expect(view.getComponent(DocumentPreview).props('selectedChunk')).toBeUndefined()
  } finally {
    view.unmount()
  }
})

it('Word 预览自动定位保留所选块，手动翻到不同页才清除', async () => {
  const chunk: knowledge.KnowledgeChunkItem = {
    content: '流程图文字', available: true, ordinal: 0, positions: [
      { kind: 'docx', image: 1, image_context: '系统采用多层架构设计，具体见下图。' },
    ],
  }
  vi.mocked(knowledge.listDocumentChunks).mockResolvedValue({
    total: 1, offset: 0, limit: 20, version_number: 3, index_run_id: 'batch-1', chunks: [chunk],
  })
  const view = mount(ControlVersion, {
    props: { documentId: 'v3', canManage: true },
    global: { stubs: { DocumentPreview: true } },
  })
  try {
    await flushPromises()
    await view.findAll('button').find(button => button.text() === '查看分块明细')!.trigger('click')
    await flushPromises()
    const preview = view.getComponent(DocumentPreview)
    await view.get('[aria-label="定位第 1 块原文"]').trigger('click')
    const picked = preview.props('selectedChunk')
    expect(picked).toMatchObject(chunk)
    preview.vm.$emit('sourcePage', 3, '', picked)
    await flushPromises()
    expect(preview.props('selectedChunk')).toBe(picked)
    preview.vm.$emit('sourcePage', 4, '')
    await flushPromises()
    expect(preview.props('selectedChunk')).toBeUndefined()
  } finally {
    view.unmount()
  }
})
