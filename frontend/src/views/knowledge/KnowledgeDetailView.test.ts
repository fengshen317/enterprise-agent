import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, expect, it, vi } from 'vitest'
import KnowledgeDetailView from './KnowledgeDetailView.vue'
import * as api from '../../api/knowledge'
import { useAuthStore } from '../../stores/auth'

vi.mock('../../api/knowledge', () => ({
  getKnowledgeBase: vi.fn(),
  listAllKnowledgeBases: vi.fn(),
  getKnowledgeDocumentReaders: vi.fn(),
  setKnowledgeDocumentReaders: vi.fn(),
  listKnowledgeAccessMembers: vi.fn(),
  maxDocumentReaders: 50,
  listKnowledgeDocumentPage: vi.fn(),
  updateKnowledgeBase: vi.fn(),
  reparseAllDocuments: vi.fn(),
  retrievalTest: vi.fn(),
  deleteKnowledgeDocument: vi.fn(),
  uploadKnowledgeDocument: vi.fn(),
  parseKnowledgeDocument: vi.fn(),
  documentFileUrl: vi.fn((id: string) => '/file/' + id),
  readDocumentText: vi.fn(),
  listDocumentVersions: vi.fn(),
  getDocumentVersionDiff: vi.fn(),
  activateDocumentVersion: vi.fn(),
  getKnowledgeEmbeddingOptions: vi.fn().mockResolvedValue({ profiles: [], default_model: '', default_revision: '' }),
  getKnowledgeVectorRebuild: vi.fn().mockResolvedValue(null),
  startKnowledgeVectorRebuild: vi.fn(),
}))

const base: api.KnowledgeBase = {
  id: 'kb-1', name: '制度库', description: '公司制度', visibility: 'workspace', status: 'ready', error_code: null, can_manage: true,
  parser_settings: {
    chunk_token_size: 512, delimiters: ['\n'], overlapped_percent: 0.1, use_parent_child: false,
    parent_child_delimiter: '\n', pdf_parse_method: 'deepdoc', auto_keywords_top_n: null, auto_questions_top_n: null,
  },
  parser_id: 'general', embedding_model: '', document_count: 1, chunk_count: 3,
  created_at: '2026-11-11T00:00:00Z', updated_at: '2026-11-11T00:00:00Z',
}
const document: api.KnowledgeDocument = {
  id: 'doc-1', kb_id: 'kb-1', name: '制度.txt', mime: 'text/plain', size: 1024, sha256: 'x', status: 'ready',
  error_code: null, progress: 1, error_message: null, chunk_count: 3, token_count: 100,
  created_at: '2026-11-11T00:00:00Z', updated_at: '2026-11-11T00:00:00Z',
}

function documentPage(items: api.KnowledgeDocument[], total = items.length): api.KnowledgeDocumentPage {
  return { items, total, file_types: ['PDF', 'TXT'], statuses: ['failed', 'ready'], has_pending: false }
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(api.getKnowledgeBase).mockResolvedValue(base)
  vi.mocked(api.listAllKnowledgeBases).mockResolvedValue([base])
  vi.mocked(api.listKnowledgeDocumentPage).mockResolvedValue(documentPage([document]))
  vi.mocked(api.updateKnowledgeBase).mockResolvedValue(base)
  vi.mocked(api.reparseAllDocuments).mockResolvedValue([document])
  vi.mocked(api.retrievalTest).mockResolvedValue({ effective_top_k: 5, chunks: [{ content: '命中内容', document_id: 'doc-1', document_name: '制度.txt', similarity: 0.9, positions: [1] }] })
  vi.mocked(api.deleteKnowledgeDocument).mockResolvedValue()
  vi.mocked(api.uploadKnowledgeDocument).mockResolvedValue(document)
  vi.mocked(api.parseKnowledgeDocument).mockResolvedValue(document)
  vi.mocked(api.readDocumentText).mockResolvedValue({ text: '<img src="x" />\n原文', truncated: false })
  vi.mocked(api.documentFileUrl).mockImplementation((id: string, download?: boolean) => '/file/' + id + (download ? '?download=1' : ''))
})

async function setup() {
  const pinia = createPinia()
  const auth = useAuthStore(pinia)
  auth.session = { user: { id: 'u1', username: 'admin', display_name: '管理员' }, csrf_token: 'csrf', expires_at: '', workspaces: [{ id: 'w1', slug: 'default', name: '测试空间', status: 'active', role: 'admin' }] }
  auth.selectedWorkspaceId = 'w1'
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/knowledge', component: { template: '<div>列表</div>' } },
      { path: '/knowledge/:kbId', component: KnowledgeDetailView },
      { path: '/chat', component: { template: '<div>问答</div>' } },
    ],
  })
  await router.push('/knowledge/kb-1')
  const wrapper = mount(KnowledgeDetailView, { global: { plugins: [pinia, router] }, attachTo: window.document.body })
  await flushPromises()
  return { wrapper, router }
}

it('加载详情与文档列表', async () => {
  const { wrapper } = await setup()
  expect(api.getKnowledgeBase).toHaveBeenCalledWith('kb-1')
  expect(wrapper.text()).toContain('制度库')
  expect(wrapper.text()).toContain('制度.txt')
  expect(wrapper.get('.knowledge-detail__ask').attributes('href')).toBe('/chat?knowledge_base_id=kb-1')
  wrapper.unmount()
})

it('搜索、筛选后按需读取纯文本，并在关闭预览后回到原行', async () => {
  const pdf = { ...document, id: 'doc-2', name: '手册.PDF', mime: 'application/pdf', status: 'failed' }
  vi.mocked(api.listKnowledgeDocumentPage).mockImplementation(async (_, filters) =>
    documentPage(filters.offset ? [pdf] : filters.q || filters.fileType ? [document] : [document, pdf],
      filters.q || filters.fileType ? 1 : 21))
  const { wrapper } = await setup()
  expect(api.readDocumentText).not.toHaveBeenCalled()
  await wrapper.findAll('nav[aria-label="文档分页"] button')[1]!.trigger('click')
  await flushPromises()
  expect(api.listKnowledgeDocumentPage).toHaveBeenLastCalledWith('kb-1', expect.objectContaining({ offset: 20, limit: 20 }))
  expect(wrapper.get('.documents-tab__name').text()).toBe('手册.PDF')
  await wrapper.get('[aria-label="搜索当前库"]').setValue('制度')
  await wrapper.get('[aria-label="文档类型"]').setValue('TXT')
  await vi.waitFor(() => expect(api.listKnowledgeDocumentPage).toHaveBeenLastCalledWith('kb-1', expect.objectContaining({
    q: '制度', fileType: 'TXT', offset: 0, limit: 20,
  })))
  expect(wrapper.findAll('.documents-tab__name').map(item => item.text())).toEqual(['制度.txt'])
  const row = wrapper.get('.documents-tab__name')
  await row.trigger('click')
  await flushPromises()
  expect(wrapper.get('.document-preview pre').text()).toContain('<img src="x" />')
  expect(wrapper.find('.document-preview img').exists()).toBe(false)
  expect(wrapper.get('[download]').attributes('href')).toBe('/file/doc-1?download=1')
  await wrapper.get('[aria-label="关闭预览"]').trigger('click')
  await flushPromises()
  expect(window.document.activeElement).toBe(row.element)
  expect(wrapper.get<HTMLInputElement>('input[type="search"]').element.value).toBe('制度')
  wrapper.unmount()
})

it('检索及维护操作遵守库的管理权限，即使手工指定详情页参数', async () => {
  vi.mocked(api.getKnowledgeBase).mockResolvedValue({ ...base, can_manage: false })
  const { wrapper, router } = await setup()
  await router.replace({ query: { tab: 'parser' } })
  await flushPromises()
  expect(wrapper.find('.knowledge-detail__maintenance').exists()).toBe(false)
  expect(wrapper.find('input[name="parserId"]').exists()).toBe(false)
  expect(wrapper.find('.documents-tab__upload-toggle').exists()).toBe(false)
  expect(wrapper.get('.documents-tab__name').text()).toBe('制度.txt')
  wrapper.unmount()
})

it('原生库从正文差异确认发布，提交校验用的当前版本', async () => {
  const root = { ...document, is_current: true, version_number: 1, published_at: document.created_at }
  const draft = { ...document, id: 'doc-2', is_current: false, version_root_id: root.id, version_number: 2, change_summary: '更新条款', uploaded_by_name: '维护员' }
  vi.mocked(api.getKnowledgeBase).mockResolvedValue({ ...base, engine: 'native' })
  vi.mocked(api.listKnowledgeDocumentPage).mockResolvedValue(documentPage([root]))
  vi.mocked(api.listDocumentVersions).mockResolvedValue([draft, root])
  vi.mocked(api.getDocumentVersionDiff).mockResolvedValue({ lines: ['-旧条款', '+新条款'], truncated: false })
  vi.mocked(api.activateDocumentVersion).mockResolvedValue({ ...draft, is_current: true })
  const { wrapper } = await setup()
  await wrapper.get('.documents-tab__name').trigger('click')
  await wrapper.findAll('.document-preview__sections button')[1]!.trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('更新条款')
  expect(wrapper.text()).toContain('维护员')
  expect(api.activateDocumentVersion).not.toHaveBeenCalled()
  await wrapper.findAll('.version-history__list button').find(button => button.text() === '核对差异')!.trigger('click')
  await flushPromises()
  expect(api.getDocumentVersionDiff).toHaveBeenCalledWith('doc-2', 'doc-1')
  expect(wrapper.get('.version-history__review pre').text()).toContain('+新条款')
  await wrapper.get('.version-history__activate').trigger('click')
  await flushPromises()
  expect(api.activateDocumentVersion).toHaveBeenCalledWith('doc-2', 'doc-1')
  wrapper.unmount()
})

it('列表加载失败不会把已有文档误报为没有文档', async () => {
  vi.mocked(api.listKnowledgeDocumentPage).mockRejectedValueOnce(new Error('文档状态刷新超时'))
  const { wrapper } = await setup()
  expect(wrapper.text()).toContain('文档列表暂未加载成功')
  expect(wrapper.text()).not.toContain('还没有文档')
  wrapper.unmount()
})

it('刷新失败时仍保留已经加载的文档', async () => {
  const { wrapper } = await setup()
  vi.mocked(api.listKnowledgeDocumentPage).mockRejectedValueOnce(new Error('暂时超时'))
  await wrapper.get('.documents-tab__refresh').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('暂时超时')
  expect(wrapper.text()).toContain('制度.txt')
  wrapper.unmount()
})

it('切换解析配置与检索测试 Tab', async () => {
  const { wrapper } = await setup()
  const tabs = wrapper.findAll('.knowledge-detail__tabs button')
  await tabs[1]!.trigger('click')
  await flushPromises()
  expect(wrapper.find('[name="parserId"]').exists()).toBe(true)
  expect(wrapper.text()).toContain('应用到已有文档')
  await wrapper.findAll('.knowledge-detail__tabs button')[3]!.trigger('click')
  await flushPromises()
  expect(wrapper.find('[name="retrievalQuery"]').exists()).toBe(true)
  wrapper.unmount()
})

it('检索测试展示命中来源和相似度', async () => {
  const { wrapper } = await setup()
  await wrapper.findAll('.knowledge-detail__tabs button')[3]!.trigger('click')
  await flushPromises()
  await wrapper.get('[name="retrievalQuery"]').setValue('年假')
  await wrapper.get('form.retrieval-tab__form').trigger('submit')
  await flushPromises()
  expect(api.retrievalTest).toHaveBeenCalledWith('kb-1', expect.objectContaining({ query: '年假' }))
  expect(wrapper.text()).toContain('命中内容')
  expect(wrapper.text()).toContain('90.0%')
  wrapper.unmount()
})


it('选择受限上传时按指定读者提交文件，并允许编辑受限文档名单', async () => {
  const restricted = { ...document, restricted: true }
  vi.mocked(api.listKnowledgeDocumentPage).mockResolvedValue(documentPage([restricted]))
  vi.mocked(api.listKnowledgeAccessMembers).mockResolvedValue([
    { id: 'u1', username: 'admin', display_name: '管理员' },
    { id: 'u2', username: 'reader', display_name: '读者' },
  ])
  vi.mocked(api.getKnowledgeDocumentReaders).mockResolvedValue(['u1', 'u2'])
  vi.mocked(api.setKnowledgeDocumentReaders).mockResolvedValue(['u1'])
  const { wrapper } = await setup()
  await wrapper.get('.documents-tab__upload-toggle').trigger('click')
  await wrapper.get('.documents-tab__upload select').setValue('restricted')
  const file = new File(['示例'], '底价.txt', { type: 'text/plain' })
  const input = wrapper.get('input[type="file"]')
  Object.defineProperty(input.element, 'files', { value: [file] })
  await input.trigger('change')
  await wrapper.get('.documents-tab__primary').trigger('click')
  await flushPromises()
  const dialog = wrapper.get('[aria-label="文档读取权限"]')
  await dialog.findAll('input[type="checkbox"]')[1]!.setValue(true)
  await dialog.get('.document-readers__primary').trigger('click')
  await flushPromises()
  expect(api.uploadKnowledgeDocument).toHaveBeenCalledWith('kb-1', file, ['u1', 'u2'], expect.objectContaining({ onProgress: expect.any(Function) }))
  await wrapper.findAll('.documents-tab__row-actions button').find(button => button.text() === '读取权限')!.trigger('click')
  await flushPromises()
  const editor = wrapper.get('[aria-label="文档读取权限"]')
  await editor.findAll('input[type="checkbox"]')[1]!.setValue(false)
  await editor.get('.document-readers__primary').trigger('click')
  await flushPromises()
  expect(api.setKnowledgeDocumentReaders).toHaveBeenCalledWith('doc-1', ['u1'])
  wrapper.unmount()
})
