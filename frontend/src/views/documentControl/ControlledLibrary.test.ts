import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, expect, it, vi } from 'vitest'
import { type LibraryWorkflow, getLibraryWorkflow, submitControlledVersion } from '../../api/documentControl'
import * as knowledge from '../../api/knowledge'
import { settingsFromForm, defaultParserForm } from '../knowledge/knowledgeUi'
import ControlledLibrary from './ControlledLibrary.vue'

vi.mock('../../api/documentControl', async importOriginal => ({
  ...await importOriginal<typeof import('../../api/documentControl')>(),
  getLibraryWorkflow: vi.fn(),
  submitControlledVersion: vi.fn(),
}))
vi.mock('../../api/knowledge', async importOriginal => ({
  ...await importOriginal<typeof knowledge>(),
  getKnowledgeBase: vi.fn(),
  getKnowledgeDocument: vi.fn(),
  listDocumentVersions: vi.fn(),
  listKnowledgeDocuments: vi.fn(),
  parseKnowledgeDocument: vi.fn(),
  retrievalTest: vi.fn(),
}))

const timestamp = '2026-12-01T00:00:00Z'
const library: knowledge.KnowledgeBase = {
  id: 'quality', name: '质量制度', description: '', status: 'ready', visibility: 'workspace',
  can_manage: true, control_kind: 'department', control_owner: '质量部', engine: 'native',
  error_code: null, parser_settings: settingsFromForm(defaultParserForm()), parser_id: 'general',
  embedding_model: 'enterprise-embedding', embedding_revision: '2026-12', document_count: 1, chunk_count: 2,
  created_at: timestamp, updated_at: timestamp,
}
const draft: knowledge.KnowledgeDocument = {
  id: 'v3', kb_id: 'quality', name: '来料验收.pdf', version_number: 3, version_root_id: 'v1',
  mime: 'application/pdf', size: 512, sha256: '', status: 'ready', error_code: null, error_message: null,
  progress: 1, chunk_count: 2, token_count: 180, created_at: timestamp, updated_at: timestamp,
  original_available: true, is_current: false, searchable: false,
}
const published = { ...draft, id: 'v2', version_number: 2, is_current: true, published_at: timestamp, searchable: true }
const workflow: LibraryWorkflow = {
  revisions: [{ document_id: 'v3', status: 'draft', reviewer_id: null, reviewer_name: null, comment: null, expected_current_id: null }],
  members: [{ user_id: 'admin', display_name: '文控员' }, { user_id: 'reviewer', display_name: '审批人' }],
  issues: [],
}

function openLibrary(): ReturnType<typeof mount<typeof ControlledLibrary>> {
  return mount(ControlledLibrary, {
    props: { kbId: 'quality' },
    global: { stubs: { RouterLink: true, DocumentPreview: true } },
  })
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(getLibraryWorkflow).mockResolvedValue(workflow)
  vi.mocked(knowledge.getKnowledgeBase).mockResolvedValue(library)
  vi.mocked(knowledge.getKnowledgeDocument).mockImplementation(async id => id === 'v3' ? draft : published)
  vi.mocked(knowledge.listDocumentVersions).mockResolvedValue([draft, published])
  vi.mocked(knowledge.listKnowledgeDocuments).mockResolvedValue([published])
})

it('对解析完成的草稿发起重解析后留在详情中查看待处理状态，解析结束可送审', async () => {
  vi.useFakeTimers()
  let latest = draft
  vi.mocked(knowledge.getKnowledgeDocument).mockImplementation(async () => latest)
  vi.mocked(knowledge.parseKnowledgeDocument).mockImplementation(async () => {
    latest = { ...draft, status: 'uploaded', progress: 0 }
    return latest
  })
  const view = openLibrary()
  try {
    await flushPromises()
    await view.findAll('button').find(button => button.text().startsWith('待处理版本'))!.trigger('click')
    await view.findAll('tbody button').find(button => button.text() === '版本详情')!.trigger('click')
    await flushPromises()
    expect(view.get('dialog').text()).toContain('提交审批')
    await view.findAll('dialog button').find(button => button.text() === '重新解析')!.trigger('click')
    await flushPromises()
    expect(knowledge.parseKnowledgeDocument).toHaveBeenCalledExactlyOnceWith('v3')
    expect(view.get('dialog').text()).toContain('等待解析')
    expect(view.get('dialog progress').attributes('value')).toBe('0')
    expect(view.get('dialog').text()).not.toContain('提交审批')
    expect(view.findAll('dialog button').some(button => button.text() === '重新解析')).toBe(false)

    latest = draft
    await vi.advanceTimersByTimeAsync(5000)
    expect(view.get('dialog progress').attributes('value')).toBe('1')
    expect(view.get('dialog').text()).toContain('提交审批')
  } finally {
    view.unmount()
    vi.useRealTimers()
  }
})

it('解析完成后从待处理列表直接选择审批人并送审', async () => {
  vi.useFakeTimers()
  let latest = { ...draft, status: 'parsing' }
  vi.mocked(knowledge.getKnowledgeDocument).mockImplementation(async id => id === draft.id ? latest : published)
  vi.mocked(submitControlledVersion).mockImplementation(async (_, reviewerId) => {
    vi.mocked(getLibraryWorkflow).mockResolvedValue({
      ...workflow,
      revisions: [{ ...workflow.revisions[0]!, status: 'review', reviewer_id: reviewerId }],
    })
  })
  const view = openLibrary()
  try {
    await flushPromises()
    await view.findAll('button').find(button => button.text().startsWith('待处理版本'))!.trigger('click')
    const row = view.get('tbody tr')
    expect(row.text()).not.toContain('待送审')
    expect(row.text()).not.toContain('提交审批')

    latest = draft
    await vi.advanceTimersByTimeAsync(5000)
    expect(row.text()).toContain('待送审')
    await row.findAll('button').find(button => button.text() === '提交审批')!.trigger('click')
    const dialog = view.get('dialog')
    expect(dialog.text()).toContain(draft.name)
    expect(dialog.get('button[type="submit"]').attributes('disabled')).toBeDefined()
    await dialog.get('select').setValue('reviewer')
    await dialog.get('form').trigger('submit')
    await flushPromises()
    expect(submitControlledVersion).toHaveBeenCalledExactlyOnceWith(draft.id, 'reviewer')
    expect(view.find('dialog').exists()).toBe(false)
    expect(view.get('tbody tr').text()).toContain('待审批')
    expect(view.get('tbody tr').text()).not.toContain('提交审批')
  } finally {
    view.unmount()
    vi.useRealTimers()
  }
})

it('显示原件保存失败的原因及错误码，引导重新上传', async () => {
  vi.mocked(knowledge.getKnowledgeDocument).mockResolvedValue({
    ...draft, status: 'failed', progress: 0, original_available: false,
    error_code: 'KNOWLEDGE_OBJECT_WRITE_FAILED', error_message: '未能保存文件',
  })
  const view = openLibrary()
  await flushPromises()
  await view.findAll('button').find(button => button.text().startsWith('待处理版本'))!.trigger('click')
  expect(view.get('tbody').text()).toContain('原件保存失败')
  await view.get('tbody button').trigger('click')
  await flushPromises()
  expect(view.get('dialog').text()).toContain('未能保存文件')
  expect(view.get('dialog code').text()).toBe('KNOWLEDGE_OBJECT_WRITE_FAILED')
  expect(view.get('dialog').text()).toContain('请重新上传原件')
  expect(view.get('dialog').text()).not.toContain('重新解析')
  view.unmount()
})

it('按输入参数检索并打开命中版本的 PDF 页码', async () => {
  vi.mocked(knowledge.retrievalTest).mockResolvedValue({
    effective_top_k: 5,
    chunks: [
      { document_id: 'v2', document_name: published.name, version_number: 2, content: '匹配文件编号', similarity: null, positions: [{ kind: 'pdf', page: 3 }] },
      { document_id: 'v2', document_name: published.name, version_number: 2, content: '匹配正文', similarity: 0.845, positions: [{ kind: 'pdf', page: 6 }] },
    ],
  })
  const view = openLibrary()
  await flushPromises()
  await view.findAll('button').find(button => button.text() === '检索测试')!.trigger('click')
  const panel = view.get('[aria-label="检索测试"]')
  await panel.get('input[maxlength]').setValue(' QP-101 ')
  const [topK, threshold] = panel.findAll('input[type="number"]')
  await topK.setValue('8')
  await threshold.setValue('0.37')
  await panel.get('form').trigger('submit')
  await flushPromises()
  expect(knowledge.retrievalTest).toHaveBeenCalledExactlyOnceWith('quality', { query: 'QP-101', top_k: 8, threshold: 0.37 })
  const [literal, vector] = panel.findAll('ol li')
  expect(literal.text()).toContain('V2')
  expect(literal.text()).toContain('第 3 页')
  expect(literal.get('[aria-label="精确命中，无相似度得分"]').text()).toBe('—')
  expect(vector.text()).toContain('84.5%')
  await literal.get('button').trigger('click')
  await flushPromises()
  expect(view.get('document-preview-stub').attributes('initialpage')).toBe('3')
  expect(knowledge.getKnowledgeDocument).toHaveBeenLastCalledWith('v2')
  view.unmount()
})

it('普通读者仍可提问和看原文，仅管理员可打开检索测试和解析诊断', async () => {
  vi.mocked(knowledge.getKnowledgeBase).mockResolvedValue({ ...library, can_manage: false })
  vi.mocked(getLibraryWorkflow).mockResolvedValue({ revisions: [], members: [], issues: [] })
  const view = openLibrary()
  await flushPromises()
  expect(view.text()).toContain('在此库提问')
  expect(view.text()).not.toContain('检索测试')
  await view.get('tbody button').trigger('click')
  await flushPromises()
  expect(view.get('dialog').text()).not.toContain('解析诊断')
  expect(view.get('dialog').text()).not.toContain('查看分块明细')
  expect(view.find('document-preview-stub').exists()).toBe(true)
  view.unmount()
})
