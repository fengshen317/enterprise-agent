import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, expect, it, vi } from 'vitest'
import {
  type LibraryWorkflow, getLibraryWorkflow, listControlActivity, releaseControlledVersion, reassignControlTask, submitControlledVersion,
} from '../../api/documentControl'
import * as knowledge from '../../api/knowledge'
import { UnconfirmedWrite } from '../../api/documentWrites'
import { listKnowledgeDrafts } from '../../api/knowledgeEditing'
import { getLibraryPermissions, setLibraryOnlineEditing, updateLibraryPermissions } from '../../api/knowledgePermissions'
import { useAuthStore } from '../../stores/auth'
import { settingsFromForm, defaultParserForm } from '../knowledge/knowledgeUi'
import ControlledLibrary from './ControlledLibrary.vue'

vi.mock('vue-router', async importOriginal => ({
  ...await importOriginal<typeof import('vue-router')>(),
  useRouter: () => ({ replace: vi.fn() }),
}))

vi.mock('../../api/documentControl', async importOriginal => ({
  ...await importOriginal<typeof import('../../api/documentControl')>(),
  getLibraryWorkflow: vi.fn(),
  getControlInbox: vi.fn(async () => ({ reviews: [], receipts: [], reminders: [] })),
  listControlActivity: vi.fn(),
  submitControlledVersion: vi.fn(),
  releaseControlledVersion: vi.fn(),
  reassignControlTask: vi.fn(),
}))
vi.mock('../../api/knowledge', async importOriginal => ({
  ...await importOriginal<typeof knowledge>(),
  getKnowledgeBase: vi.fn(),
  getKnowledgeAnswerModelOptions: vi.fn(async () => []),
  saveKnowledgeRetrievalSettings: vi.fn(),
  getKnowledgeEmbeddingOptions: vi.fn(),
  getKnowledgeVectorRebuild: vi.fn(async () => null),
  startKnowledgeVectorRebuild: vi.fn(),
  getKnowledgeVisualProfileChoices: vi.fn(),
  getKnowledgeDocument: vi.fn(),
  listKnowledgeFolders: vi.fn(),
  listAllKnowledgeBases: vi.fn(),
  createKnowledgeFolder: vi.fn(),
  moveKnowledgeDocument: vi.fn(),
  moveKnowledgeDocuments: vi.fn(),
  saveNativeParseSettings: vi.fn(),
  reparseAllDocuments: vi.fn(),
  previewDocument: vi.fn(),
  listDocumentVersions: vi.fn(),
  listKnowledgeDocuments: vi.fn(),
  parseKnowledgeDocument: vi.fn(),
  retrievalTest: vi.fn(),
  listKnowledgeAccessMembers: vi.fn(),
  getKnowledgeDocumentReaders: vi.fn(),
  setKnowledgeDocumentReaders: vi.fn(),
  uploadKnowledgeDocument: vi.fn(),
}))
vi.mock('../../api/knowledgeEditing', async importOriginal => ({
  ...await importOriginal<typeof import('../../api/knowledgeEditing')>(),
  listKnowledgeDrafts: vi.fn(),
}))
vi.mock('../../api/knowledgePermissions', async importOriginal => ({
  ...await importOriginal<typeof import('../../api/knowledgePermissions')>(),
  getLibraryPermissions: vi.fn(),
  setLibraryOnlineEditing: vi.fn(),
  updateLibraryPermissions: vi.fn(),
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
  settings_version: 0,
}

function openLibrary(authenticated = false): ReturnType<typeof mount<typeof ControlledLibrary>> {
  const pinia = createPinia()
  if (authenticated) {
    const auth = useAuthStore(pinia)
    auth.session = { user: { id: 'admin', username: 'admin', display_name: '管理员' }, workspaces: [],
      csrf_token: '', expires_at: '' }
  }
  return mount(ControlledLibrary, {
    props: { kbId: 'quality' },
    global: { plugins: [pinia], stubs: { RouterLink: { template: '<a><slot /></a>' }, DocumentPreview: true } },
  })
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(getLibraryWorkflow).mockResolvedValue(workflow)
  vi.mocked(knowledge.getKnowledgeBase).mockResolvedValue(library)
  vi.mocked(knowledge.getKnowledgeVisualProfileChoices).mockResolvedValue({ profiles: [], active_profile_id: null })
  vi.mocked(knowledge.getKnowledgeDocument).mockImplementation(async id => id === 'v3' ? draft : published)
  vi.mocked(knowledge.listDocumentVersions).mockResolvedValue([draft, published])
  vi.mocked(knowledge.listKnowledgeDocuments).mockResolvedValue([published])
  vi.mocked(knowledge.listKnowledgeFolders).mockResolvedValue([])
  vi.mocked(knowledge.listAllKnowledgeBases).mockResolvedValue([library])
  vi.mocked(listKnowledgeDrafts).mockResolvedValue({ items: [], editor_available: true })
  vi.mocked(listControlActivity).mockResolvedValue([])
})

it('可选的模型和切换库列表未返回时仍显示文件', async () => {
  vi.mocked(knowledge.getKnowledgeVisualProfileChoices).mockReturnValueOnce(new Promise(() => {}))
  vi.mocked(knowledge.listAllKnowledgeBases).mockReturnValueOnce(new Promise(() => {}))
  const view = openLibrary(true)
  try {
    await flushPromises()
    expect(view.text()).toContain('来料验收.pdf')
  } finally { view.unmount() }
})

it('流程读取失败仍展示已授权的文件列表并允许重试', async () => {
  vi.mocked(getLibraryWorkflow).mockRejectedValueOnce(new Error('超时'))
  const view = openLibrary(true)
  try {
    await flushPromises()
    expect(view.text()).toContain('来料验收.pdf')
    expect(view.text()).toContain('审批流程暂时无法读取')
    await view.findAll('button').find(button => button.text() === '重试')!.trigger('click')
    await flushPromises()
    expect(view.text()).not.toContain('审批流程暂时无法读取')
  } finally { view.unmount() }
})

it('管理员批量归档当前目录文件，刷新后清除勾选', async () => {
  vi.mocked(knowledge.moveKnowledgeDocuments).mockResolvedValue(1)
  const view = openLibrary(true)
  try {
    await flushPromises()
    await view.get('input[aria-label="选择 来料验收.pdf"]').setValue(true)
    await view.findAll('button').find(button => button.text() === '批量移动')!.trigger('click')
    await flushPromises()
    expect(knowledge.moveKnowledgeDocuments).toHaveBeenCalledExactlyOnceWith('quality', ['v2'], null)
    expect(view.text()).toContain('已归档 1 份文件')
    expect(view.get('input[aria-label="选择 来料验收.pdf"]').element).toHaveProperty('checked', false)
  } finally {
    view.unmount()
  }
})

it('未保存的父块参数用于试解析，修改参数后丢弃过期结果', async () => {
  vi.mocked(knowledge.previewDocument).mockResolvedValue([{
    content: '复核内容', available: true, positions: [{ parent_id: 1, section: '质量管理' }],
  }])
  const view = openLibrary(true)
  try {
    await flushPromises()
    await view.findAll('button').find(button => button.text() === '库设置')!.trigger('click')
    await view.findAll('button').find(button => button.text() === '解析与分块')!.trigger('click')
    const input = view.get('[aria-label="试解析文件"]')
    const file = new File(['test'], '质量.docx')
    Object.defineProperty(input.element, 'files', { value: [file] })
    await input.trigger('change')
    await view.get('input[max="6000"]').setValue('1000')
    await view.findAll('button').find(button => button.text() === '开始试解析')!.trigger('click')
    await flushPromises()
    expect(knowledge.previewDocument).toHaveBeenCalledWith('quality', file, expect.objectContaining({ parent_characters: 1000 }))
    expect(view.text()).toContain('复核内容')
    await view.get('input[max="6000"]').setValue('1200')
    expect(view.text()).not.toContain('复核内容')
  } finally {
    view.unmount()
  }
})

it('库级解析策略保存后，日志页读取真实时间线', async () => {
  vi.mocked(knowledge.getKnowledgeBase).mockResolvedValue({ ...library, native_parse_settings: {
    max_chunk_characters: 768, long_span_overlap_characters: 32,
  } })
  vi.mocked(knowledge.saveNativeParseSettings).mockResolvedValue(library)
  vi.mocked(listControlActivity).mockResolvedValue([{
    id: 'run1', category: 'index', document_id: 'v2', subject: '来料验收.pdf', actor_name: '索引服务',
    event_type: 'succeeded', occurred_at: timestamp, comment: null,
  }])
  const view = openLibrary(true)
  try {
    await flushPromises()
    expect(view.findAll('button').some(button => button.text() === '模型与解析')).toBe(false)
    await view.findAll('button').find(button => button.text() === '库设置')!.trigger('click')
    await view.findAll('button').find(button => button.text() === '解析与分块')!.trigger('click')
    expect(view.get('[aria-label="解析配置"]').text()).toContain('解析引擎')
    expect(view.get('[aria-label="解析配置"]').text()).toContain('分块方法')
    expect(view.findAll('button').some(button => button.text() === '上传到目录')).toBe(true)
    await view.findAll('button').find(button => button.text() === '模型配置')!.trigger('click')
    expect(view.get('[aria-label="解析配置"]').text()).toContain('暂无可选版面识别档案')
    await view.findAll('button').find(button => button.text() === '解析与分块')!.trigger('click')
    expect((view.get('input[min="256"]').element as HTMLInputElement).value).toBe('768')
    await view.get('[data-preset="detail"]').trigger('click')
    expect((view.get('input[min="256"]').element as HTMLInputElement).value).toBe('320')
    expect(view.get('[aria-label="分块示意"]').text()).toContain('32')
    await view.get('[data-preset="balanced"]').trigger('click')
    expect((view.get('input[min="0"][max="128"]').element as HTMLInputElement).value).toBe('64')
    await view.findAll('button').find(button => button.text() === '撤销更改')!.trigger('click')
    expect((view.get('input[min="256"]').element as HTMLInputElement).value).toBe('768')
    await view.get('input[min="256"]').setValue('1024')
    await view.get('[aria-label="解析配置"] form').trigger('submit')
    await flushPromises()
    expect(knowledge.saveNativeParseSettings).toHaveBeenCalledExactlyOnceWith('quality', {
      max_chunk_characters: 1024, long_span_overlap_characters: 32,
      visual_parse_enabled: true, visual_profile_id: null,
    })
    await view.findAll('button').find(button => button.text() === '运行日志')!.trigger('click')
    await flushPromises()
    expect(listControlActivity).toHaveBeenCalledWith('quality', 0)
    expect(view.get('[aria-label="操作日志"]').text()).toContain('索引完成')
    await view.findAll('button').find(button => button.text() === '解析与分块')!.trigger('click')
    await view.findAll('button').find(button => button.text() === '运行日志')!.trigger('click')
    await flushPromises()
    expect(listControlActivity).toHaveBeenCalledTimes(2)
  } finally {
    view.unmount()
  }
})

it('检索配置和索引管理分离，切回时保留待试文件与草稿', async () => {
  const view = openLibrary(true)
  try {
    await flushPromises()
    const click = (text: string) => view.findAll('button').find(button => button.text() === text)!.trigger('click')
    await click('库设置')
    await click('解析与分块')
    await view.get('[aria-label="分块方法"]').setValue('project')
    const input = view.get('[aria-label="试解析文件"]')
    Object.defineProperty(input.element, 'files', { value: [new File(['abc'], '文件.exe')] })
    await input.trigger('change')
    expect(view.text()).toContain('请选择 PDF、DOCX 或 TXT 文件')
    expect(view.get('.parse-config__sample .document-control__primary').attributes('disabled')).toBeDefined()
    await click('检索与问答')
    expect(view.find('.vector-rebuild').exists()).toBe(false)
    expect(view.find('.parse-config__sample').exists()).toBe(false)
    expect(view.get('.parse-config__main').attributes('style')).toContain('display: none')
    expect(view.find('[aria-label="检索与问答"] form').exists()).toBe(true)
    await click('高级设置')
    expect(view.get('.parse-config__index').text()).toContain('索引状态')
    await click('解析与分块')
    expect(view.find('.parse-config__nav').exists()).toBe(false)
    expect(view.findAll('.parse-config__sample')).toHaveLength(1)
    expect(view.get('.parse-config__drop').text()).toContain('文件.exe')
    expect((view.get('[aria-label="分块方法"]').element as HTMLSelectElement).value).toBe('project')
  } finally {
    view.unmount()
  }
})

it('管理员可从解析配置批量重解析现行原件', async () => {
  vi.mocked(knowledge.reparseAllDocuments).mockResolvedValue([{ ...published, status: 'uploaded' }])
  const view = openLibrary(true)
  try {
    await flushPromises()
    await view.findAll('button').find(button => button.text() === '库设置')!.trigger('click')
    await view.findAll('button').find(button => button.text() === '高级设置')!.trigger('click')
    await view.findAll('button').find(button => button.text() === '重新解析全部现行文件')!.trigger('click')
    expect(knowledge.reparseAllDocuments).not.toHaveBeenCalled()
    await view.findAll('button').find(button => button.text() === '确认重新解析')!.trigger('click')
    await flushPromises()
    expect(knowledge.reparseAllDocuments).toHaveBeenCalledExactlyOnceWith('quality')
    expect(view.text()).toContain('已为 1 份现行文件安排重新解析')
  } finally {
    view.unmount()
  }
})

it('全部文件包含子目录归档，并能在当前目录创建子目录', async () => {
  const folder: knowledge.KnowledgeFolder = {
    id: 'f1', kb_id: 'quality', parent_id: null, name: '制度', created_at: timestamp, updated_at: timestamp,
  }
  vi.mocked(knowledge.listKnowledgeFolders).mockResolvedValue([folder])
  vi.mocked(knowledge.listKnowledgeDocuments).mockResolvedValue([{ ...published, folder_id: folder.id }])
  vi.mocked(knowledge.createKnowledgeFolder).mockResolvedValue({
    ...folder, id: 'f2', parent_id: folder.id, name: '质量记录',
  })
  const view = openLibrary(true)
  try {
    await flushPromises()
    expect(view.get('tbody').text()).toContain(published.name)
    await view.findAll('.document-control__folder-list button').find(button => button.text().includes('制度'))!.trigger('click')
    expect(view.get('tbody').text()).toContain(published.name)
    await view.findAll('button').find(button => button.text() === '新建目录')!.trigger('click')
    await view.get('input[aria-label="目录名称"]').setValue('质量记录')
    await view.get('dialog form').trigger('submit')
    await flushPromises()
    expect(knowledge.createKnowledgeFolder).toHaveBeenCalledExactlyOnceWith('quality', '质量记录', 'f1')
    expect(view.text()).toContain('质量记录')
  } finally {
    view.unmount()
  }
})

it('文档工作台按原型展示六列与真实文控状态筛选', async () => {
  vi.mocked(getLibraryWorkflow).mockResolvedValue({
    ...workflow, revisions: [{ ...workflow.revisions[0]!, status: 'review' }],
  })
  const view = openLibrary(true)
  try {
    await flushPromises()
    expect(view.findAll('thead th').map(cell => cell.text())).toEqual([
      '文件名称 / 归档路径', '当前进度', '现行版', '当前处理人', '知识检索', '操作',
    ])
    expect(view.findAll('tbody tr')).toHaveLength(1)
    expect(view.get('tbody tr').text()).toContain('V2')
    expect(view.get('tbody tr').text()).toContain('V3')
    expect(view.find('.document-control__workflow-strip').exists()).toBe(false)
    expect(view.get('[aria-label="按文控状态筛选"]').text()).toContain('待审核 1')
    await view.findAll('[aria-label="按文控状态筛选"] button')
      .find(button => button.text().startsWith('待审核'))!.trigger('click')
    expect(view.findAll('tbody tr')).toHaveLength(1)
    expect(view.get('tbody').text()).toContain('V3')
    await view.findAll('[aria-label="按文控状态筛选"] button')
      .find(button => button.text().startsWith('已发布'))!.trigger('click')
    expect(view.get('tbody').text()).toContain('V2')
  } finally {
    view.unmount()
  }
})

it('原件已保存但解析失败的草稿仍可送审', async () => {
  vi.mocked(knowledge.getKnowledgeDocument).mockResolvedValue({
    ...draft, status: 'failed', error_code: 'PARSER_FAILED', original_available: true,
  })
  const view = openLibrary(true)
  try {
    await flushPromises()
    await view.findAll('button').find(button => button.text().startsWith('待处理版本'))!.trigger('click')
    expect(view.get('tbody tr').text()).toContain('解析失败')
    expect(view.findAll('tbody button').some(button => button.text() === '提交审批')).toBe(true)
  } finally {
    view.unmount()
  }
})

it('库管理员独立启用在线编辑后刷新入口，无需改写成员授权', async () => {
  vi.mocked(knowledge.getKnowledgeBase).mockResolvedValue({ ...library, capabilities: ['manage', 'contribute'] })
  vi.mocked(getLibraryPermissions).mockResolvedValue({
    owner_user_id: 'admin', visibility: 'restricted', revision: 3, grants: [], users: [], groups: [],
    online_editing_enabled: false,
  })
  vi.mocked(listKnowledgeDrafts).mockResolvedValue({ items: [], editor_available: false })
  vi.mocked(setLibraryOnlineEditing).mockImplementation(async () => {
    vi.mocked(listKnowledgeDrafts).mockResolvedValue({ items: [], editor_available: true })
  })
  const view = openLibrary()
  try {
    await flushPromises()
    expect(view.text()).not.toContain('新建在线文档')
    await view.findAll('button').find(button => button.text() === '库设置')!.trigger('click')
    await view.findAll('button').find(button => button.text() === '成员与权限')!.trigger('click')
    await flushPromises()
    await view.get('[aria-label="在线编辑设置"] button').trigger('click')
    await flushPromises()
    expect(setLibraryOnlineEditing).toHaveBeenCalledExactlyOnceWith('quality', true)
    expect(updateLibraryPermissions).not.toHaveBeenCalled()
    expect(view.get('[aria-label="在线编辑设置"] button').text()).toBe('暂停在线编辑')
    await view.get('dialog button[aria-label="关闭"]').trigger('click')
    expect(view.text()).toContain('新建在线文档')
  } finally {
    view.unmount()
  }
})

it('失败草稿可以单独使用基础解析', async () => {
  vi.mocked(knowledge.getKnowledgeDocument).mockResolvedValue({ ...draft, status: 'failed', original_available: true })
  vi.mocked(knowledge.parseKnowledgeDocument).mockResolvedValue({ ...draft, status: 'uploaded', progress: 0 })
  const view = openLibrary()
  try {
    await flushPromises()
    await view.findAll('button').find(button => button.text().startsWith('待处理版本'))!.trigger('click')
    await view.findAll('tbody button').find(button => button.text() === '查看原文')!.trigger('click')
    await flushPromises()
    await view.findAll('dialog button').find(button => button.text() === '仅本次使用基础解析')!.trigger('click')
    await flushPromises()
    expect(knowledge.parseKnowledgeDocument).toHaveBeenCalledWith('v3', undefined, true)
  } finally {
    view.unmount()
  }
})

it('重解析断网后区分上一次成功和本次待确认，恢复时仅查回执并刷新进度', async () => {
  const check = vi.fn(async () => ({ operation: 'parse' as const, document: { ...draft, status: 'uploaded', progress: 0 } }))
  vi.mocked(knowledge.parseKnowledgeDocument).mockRejectedValueOnce(new UnconfirmedWrite('parse', check))
  const view = openLibrary()
  try {
    await flushPromises()
    await view.findAll('button').find(button => button.text().startsWith('待处理版本'))!.trigger('click')
    await view.findAll('tbody button').find(button => button.text() === '查看原文')!.trigger('click')
    await flushPromises()
    await view.findAll('dialog button').find(button => button.text() === '重新解析')!.trigger('click')
    await flushPromises()
    const panel = view.get('[aria-label="解析诊断"]')
    expect(panel.text()).toContain('待确认')
    expect(panel.text()).not.toContain('100%')
    expect(panel.find('[role="alert"]').exists()).toBe(false)
    window.dispatchEvent(new Event('online'))
    window.dispatchEvent(new Event('online'))
    await flushPromises()
    expect(panel.text()).toContain('等待解析')
    expect(panel.text()).not.toContain('待确认')
    expect(panel.get('progress').attributes('value')).toBe('0')
    window.dispatchEvent(new Event('online'))
    expect(check).toHaveBeenCalledTimes(1)
    expect(knowledge.parseKnowledgeDocument).toHaveBeenCalledTimes(1)
  } finally { view.unmount() }
})

it('断网后定时核对，切换版本会取消尚未完成的补查', async () => {
  vi.useFakeTimers()
  const check = vi.fn((signal?: AbortSignal) => new Promise<null>(resolve => {
    signal?.addEventListener('abort', () => resolve(null), { once: true })
  }))
  vi.mocked(knowledge.parseKnowledgeDocument).mockRejectedValueOnce(new UnconfirmedWrite('parse', check))
  const view = openLibrary()
  try {
    await flushPromises()
    await view.findAll('button').find(button => button.text().startsWith('待处理版本'))!.trigger('click')
    await view.findAll('tbody button').find(button => button.text() === '查看原文')!.trigger('click')
    await flushPromises()
    await view.findAll('dialog button').find(button => button.text() === '重新解析')!.trigger('click')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(15_000)
    expect(check).toHaveBeenCalledTimes(1)
    await view.get('dialog select').setValue('v2')
    await flushPromises()
    expect(check.mock.calls[0][0]?.aborted).toBe(true)
    expect(view.get('[aria-label="解析诊断"]').text()).not.toContain('待确认')
    window.dispatchEvent(new Event('online'))
    await vi.advanceTimersByTimeAsync(200_000)
    expect(check).toHaveBeenCalledTimes(1)
  } finally {
    view.unmount()
    vi.useRealTimers()
  }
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
    await view.findAll('tbody button').find(button => button.text() === '查看原文')!.trigger('click')
    await flushPromises()
    expect(view.get('dialog').text()).not.toContain('提交审批')
    await view.findAll('dialog button').find(button => button.text() === '审批流程')!.trigger('click')
    expect(view.get('dialog').text()).toContain('提交审批')
    await view.findAll('dialog button').find(button => button.text() === '查看文档')!.trigger('click')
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
    await view.findAll('dialog button').find(button => button.text() === '审批流程')!.trigger('click')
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
    const submit = row.findAll('button').find(button => button.text() === '提交审批')!
    expect(submit.element.closest('details')).toBeNull()
    await submit.trigger('click')
    const dialog = view.get('dialog')
    expect(dialog.text()).toContain(draft.name)
    expect(dialog.get('button[type="submit"]').attributes('disabled')).toBeDefined()
    await dialog.get('select').setValue('reviewer')
    await dialog.get('form').trigger('submit')
    await flushPromises()
    expect(submitControlledVersion).toHaveBeenCalledExactlyOnceWith(draft.id, 'reviewer')
    expect(view.find('dialog').exists()).toBe(false)
    expect(view.get('tbody tr').text()).toContain('待审核')
    expect(view.get('tbody tr').text()).not.toContain('提交审批')
  } finally {
    view.unmount()
    vi.useRealTimers()
  }
})

it('待处理列表根据服务端资格显示改派，并排除已失去权限的审批人', async () => {
  const current = { ...workflow.revisions[0]!, status: 'review' as const, reviewer_id: 'previous',
    can_submit: true, can_reassign: true, state_version: 9, ineligible_reviewer_ids: ['previous'], approval_nodes: [{
      index: 0, name: '部门审核', decision_mode: 'all' as const, status: 'needs_reassignment' as const,
      entered_at: timestamp, due_at: null, tasks: [{ task_id: 'task-1', user_id: 'previous', display_name: '原审批人',
        eligible: false, status: 'pending' as const, comment: null, assigned_at: timestamp, due_at: null, decided_at: null }],
    }] }
  const reassigning = { ...workflow, revisions: [current], reviewers: [
    { user_id: 'previous', display_name: '原审批人' }, { user_id: 'reviewer', display_name: '新审批人' },
  ] }
  vi.mocked(getLibraryWorkflow).mockResolvedValue(reassigning)
  vi.mocked(submitControlledVersion).mockImplementation(async (_, reviewerId) => {
    vi.mocked(getLibraryWorkflow).mockResolvedValue({ ...reassigning, revisions: [
      { ...current, can_reassign: false, reviewer_id: reviewerId },
    ] })
  })
  vi.mocked(reassignControlTask).mockResolvedValue()
  const view = openLibrary(true)
  try {
    await flushPromises()
    await view.findAll('button').find(button => button.text().startsWith('待处理版本'))!.trigger('click')
    expect(view.get('tbody tr').text()).toContain('待改派')
    await view.findAll('tbody button').find(button => button.text() === '改派审批人')!.trigger('click')
    const dialog = view.get('dialog')
    const selector = dialog.get('.document-control__reassignment select')
    expect(selector.findAll('option').map(option => option.attributes('value'))).toEqual(['', 'reviewer'])
    await selector.setValue('reviewer')
    await dialog.get('.document-control__reassignment input').setValue('原审批人已失去资格')
    const submit = dialog.findAll('.document-control__reassignment button').find(button => button.text().includes('改派'))!
    expect(submit.attributes('disabled')).toBeUndefined()
    await submit.trigger('click')
    await flushPromises()
    expect(reassignControlTask).toHaveBeenCalledExactlyOnceWith(draft.id, 'task-1', 'reviewer', '原审批人已失去资格', 9)
    expect(view.text()).toContain('审批人已改派，原因和原任务已留档。')
  } finally {
    view.unmount()
  }
})

it('上传可指定读者，库管理员可从受限文件行调整读取名单', async () => {
  vi.mocked(knowledge.listKnowledgeDocuments).mockResolvedValue([{ ...published, restricted: true }])
  vi.mocked(knowledge.listKnowledgeAccessMembers).mockResolvedValue([
    { id: 'admin', username: 'admin', display_name: '管理员' },
    { id: 'reader', username: 'reader', display_name: '读者' },
  ])
  vi.mocked(knowledge.getKnowledgeDocumentReaders).mockResolvedValue(['admin', 'reader'])
  vi.mocked(knowledge.setKnowledgeDocumentReaders).mockResolvedValue(['admin'])
  vi.mocked(knowledge.uploadKnowledgeDocument).mockResolvedValue({ ...draft, restricted: true })
  const view = openLibrary(true)
  try {
    await flushPromises()
    await view.findAll('button').find(button => button.text() === '上传到目录')!.trigger('click')
    const upload = view.get('dialog.control-dialog')
    const file = new File(['示例'], '机密说明.txt', { type: 'text/plain' })
    const input = upload.get('input[type="file"]')
    Object.defineProperty(input.element, 'files', { value: [file] })
    await input.trigger('change')
    await upload.findAll('button').find(button => button.text() === '指定读者')!.trigger('click')
    await flushPromises()
    const picker = view.get('[aria-label="文档读取权限"]')
    await picker.findAll('input[type="checkbox"]')[1]!.setValue(true)
    await picker.get('.document-readers__primary').trigger('click')
    expect(upload.text()).toContain('仅指定的 2 位成员可读')
    await upload.get('form').trigger('submit')
    await flushPromises()
    expect(knowledge.uploadKnowledgeDocument).toHaveBeenCalledExactlyOnceWith('quality', file, ['admin', 'reader'],
      expect.objectContaining({ idempotencyKey: expect.any(String) }), null)

    await view.findAll('button').find(button => button.text() === '文件与文控')!.trigger('click')
    await view.get('.document-control__row-more').trigger('click')
    await view.findAll('dialog button').find(button => button.text() === '读取权限')!.trigger('click')
    await flushPromises()
    const editor = view.get('[aria-label="文档读取权限"]')
    await editor.findAll('input[type="checkbox"]')[1]!.setValue(false)
    await editor.get('.document-readers__primary').trigger('click')
    await flushPromises()
    expect(knowledge.setKnowledgeDocumentReaders).toHaveBeenCalledExactlyOnceWith('v2', ['admin'])
    expect(view.text()).toContain('已更新文件读取权限。')
  } finally {
    view.unmount()
  }
})

it('继承库权限的文件也可从现行列表收窄全部版本的读取范围', async () => {
  vi.mocked(knowledge.listKnowledgeAccessMembers).mockResolvedValue([
    { id: 'admin', username: 'admin', display_name: '管理员' },
    { id: 'reader', username: 'reader', display_name: '读者' },
  ])
  vi.mocked(knowledge.getKnowledgeDocumentReaders).mockResolvedValue([])
  vi.mocked(knowledge.setKnowledgeDocumentReaders).mockResolvedValue(['admin', 'reader'])
  const view = openLibrary(true)
  try {
    await flushPromises()
    await view.get('.document-control__row-more').trigger('click')
    await view.findAll('dialog button').find(button => button.text() === '读取权限')!.trigger('click')
    await flushPromises()
    const panel = view.get('[aria-label="文档读取权限"]')
    expect(panel.text()).toContain('此文件当前继承知识库权限')
    expect(panel.findAll('input[type="checkbox"]')[0]?.element).toHaveProperty('checked', true)
    await panel.findAll('input[type="checkbox"]')[1]!.setValue(true)
    expect(panel.get('.document-readers__primary').text()).toBe('限制读取')
    await panel.get('.document-readers__primary').trigger('click')
    await flushPromises()
    expect(knowledge.setKnowledgeDocumentReaders).toHaveBeenCalledExactlyOnceWith('v2', ['admin', 'reader'])
  } finally {
    view.unmount()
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
  expect(panel.text()).not.toContain('保存为本库模型方案')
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

it('普通读者仍可提问、看原文和分块，解析诊断及检索测试独立授权', async () => {
  vi.mocked(knowledge.getKnowledgeBase).mockResolvedValue({ ...library, can_manage: false })
  vi.mocked(getLibraryWorkflow).mockResolvedValue({ revisions: [], members: [], issues: [], settings_version: 0 })
  const view = openLibrary()
  await flushPromises()
  expect(view.text()).toContain('在此库提问')
  expect(view.text()).not.toContain('检索测试')
  await view.get('tbody button').trigger('click')
  await flushPromises()
  expect(view.get('dialog').text()).not.toContain('解析诊断')
  expect(view.get('dialog').text()).toContain('查看分块明细')
  expect(view.find('document-preview-stub').exists()).toBe(true)
  view.unmount()
})

it('资料员可创建在线文档，候选快照的送审按钮遵循服务端逐版本授权', async () => {
  vi.mocked(knowledge.getKnowledgeBase).mockResolvedValue({
    ...library, can_manage: false, capabilities: ['read', 'contribute'],
  })
  const snapshot = workflow.revisions[0]!
  vi.mocked(getLibraryWorkflow).mockResolvedValue({
    ...workflow, revisions: [{ ...snapshot, can_submit: false }],
  })
  const view = openLibrary()
  await flushPromises()
  expect(view.text()).toContain('新建在线文档')
  await view.findAll('button').find(button => button.text().startsWith('待处理版本'))!.trigger('click')
  expect(view.get('tbody tr').text()).not.toContain('提交审批')
  vi.mocked(getLibraryWorkflow).mockResolvedValue({
    ...workflow, revisions: [{ ...snapshot, can_submit: true }], reviewers: [workflow.members[1]!],
  })
  await view.findAll('button').find(button => button.text() === '刷新')!.trigger('click')
  await flushPromises()
  await view.findAll('button').find(button => button.text() === '提交审批')!.trigger('click')
  expect(view.get('dialog').findAll('select option')).toHaveLength(2)
  expect(view.get('dialog').text()).not.toContain('暂无其他可用审批人')
  view.unmount()
})

it('精细解析说明计费和断点续跑，明确试解析与入库处理范围', async () => {
  const view = openLibrary(true)
  try {
    await flushPromises()
    await view.findAll('button').find(button => button.text() === '库设置')!.trigger('click')
    await view.findAll('button').find(button => button.text() === '解析与分块')!.trigger('click')
    const toggle = view.get('[aria-label="视觉增强"]')
    await toggle.setValue(true)
    await view.get('input[value="precise"]').setValue(true)
    expect(view.find('#image-vision').exists()).toBe(true)
    expect(view.get('.parse-config__save button[type="submit"]').attributes('disabled')).toBeDefined()
    expect(view.text()).toContain('断点续跑')
    expect(view.text()).toContain('用量')
    expect(view.text()).not.toContain('按智能模式试解析')
    await toggle.setValue(false)
    expect(view.find('#image-vision').exists()).toBe(false)
  } finally {
    view.unmount()
  }
})

it('选用简历与项目分块并提取标题问题，试解析原文按段号与分块双向关联', async () => {
  const source = [{ paragraph: 1, text: '原始项目甲' }, { paragraph: 2, text: '原始项目乙' }]
  vi.mocked(knowledge.previewDocument).mockResolvedValue(source.map((_, i) => ({
    available: true, content: '内容' + i, ordinal: i, positions: [{
      word_source: i === 0 ? source : undefined, paragraph_start: i + 1, paragraph_end: i + 1,
    }],
  })))
  const view = openLibrary(true)
  try {
    await flushPromises()
    await view.findAll('button').find(button => button.text() === '库设置')!.trigger('click')
    await view.findAll('button').find(button => button.text() === '解析与分块')!.trigger('click')
    await view.get('[aria-label="分块方法"]').setValue('project')
    expect(view.get('.parse-config__settings').text()).toContain('信息提取')
    await view.get('[aria-label="按 token 合并"]').setValue(true)
    await view.get('[aria-label="解析引擎"]').setValue('deepdoc')
    expect(view.text()).toContain('目标 Token 数')
    await view.findAll('label').find(label => label.text().includes('生成标题检索问题'))!.get('input').setValue(true)
    const input = view.get('[aria-label="试解析文件"]')
    const file = new File(['demo'], '项目.docx')
    Object.defineProperty(input.element, 'files', { value: [file] })
    await input.trigger('change')
    await view.findAll('button').find(button => button.text() === '开始试解析')!.trigger('click')
    await flushPromises()
    expect(knowledge.previewDocument).toHaveBeenCalledWith('quality', file, expect.objectContaining({
      max_chunk_characters: 512, long_span_overlap_characters: 64,
      chunk_options: expect.objectContaining({ boundary: 'project', questions: true, token_target: 512, deepdoc: true }),
    }))
    await view.get('.parse-config__trial').trigger('click')
    const buttons = view.findAll('.strategy-preview__panes button[aria-pressed]')
    expect(buttons).toHaveLength(4)
    await buttons[3].trigger('click')
    expect(buttons[1].attributes('aria-pressed')).toBe('true')
    await buttons[0].trigger('click')
    expect(buttons[2].attributes('aria-pressed')).toBe('true')
  } finally { view.unmount() }
})

it('从嵌入待办返回后保留信息提取草稿，向量管理从库设置打开', async () => {
  const view = openLibrary(true)
  try {
    await flushPromises()
    const click = (text: string) => view.findAll('button').find(button => button.text() === text)!.trigger('click')
    await click('库设置')
    await click('解析与分块')
    await view.get('[aria-label="生成标题检索问题"]').setValue(true)
    await view.get('.control-dialog__close').trigger('click')
    await click('我的待办')
    await flushPromises()
    expect(view.find('dialog').exists()).toBe(false)
    expect(view.get('[aria-label="我的待办"]').text()).toContain('待我审批')
    await click('文件与文控')
    expect(view.text()).toContain(published.name)
    await click('库设置')
    await click('解析与分块')
    expect((view.get('[aria-label="生成标题检索问题"]').element as HTMLInputElement).checked).toBe(true)
    await click('模型配置')
    expect(view.get('dialog .vector-rebuild').text()).toContain('向量模型')
  } finally { view.unmount() }
})

it('选择目标目录后需要确认才能移动文件', async () => {
  vi.mocked(knowledge.listKnowledgeFolders).mockResolvedValue([{ id: 'qa', name: '质量', parent_id: null } as knowledge.KnowledgeFolder])
  const view = openLibrary(true)
  try {
    await flushPromises()
    await view.get('.document-control__row-more').trigger('click')
    await view.get('dialog select').setValue('qa')
    expect(knowledge.moveKnowledgeDocument).not.toHaveBeenCalled()
    await view.get('dialog .document-control__primary').trigger('click')
    await flushPromises()
    expect(knowledge.moveKnowledgeDocument).toHaveBeenCalledWith('v2', 'qa')
    expect(view.find('dialog').exists()).toBe(false)
  } finally { view.unmount() }
})

it('库设置保持文件筛选和审批草稿，试解析在同一个弹窗展开', async () => {
  vi.mocked(getLibraryWorkflow).mockResolvedValue({ ...workflow, settings: {
    publish_mode: 'direct', nodes: [], release_mode: 'manual', allow_scheduled_release: true,
    require_publisher_distinct: true, require_acknowledgment: false, auto_release_actor_id: null,
    auto_release_recipient_ids: [],
  } })
  const view = openLibrary(true)
  try {
    await flushPromises()
    const click = (text: string) => view.findAll('button').find(button => button.text() === text)!.trigger('click')
    const search = view.get('input[placeholder="当前目录内搜索"]')
    await search.setValue('来料')
    await click('库设置')
    expect(view.findAll('.library-settings__tabs button')).toHaveLength(8)
    await click('发布与审批')
    await view.findAll('input[name="publish-mode"]')[0].setValue(true)
    await click('解析与分块')
    expect(view.findAll('[aria-label="试解析文件"]')).toHaveLength(1)
    expect(view.findAll('dialog')).toHaveLength(1)
    await click('发布与审批')
    expect((view.get('input[name="publish-mode"]').element as HTMLInputElement).checked).toBe(true)
    await view.get('.control-dialog__close').trigger('click')
    expect((search.element as HTMLInputElement).value).toBe('来料')
  } finally { view.unmount() }
})

it('基础解析下直接选用系统档案，不自动开启视觉服务或重建向量', async () => {
  vi.mocked(knowledge.saveNativeParseSettings).mockResolvedValue(library)
  const id = 'a'.repeat(32)
  vi.mocked(knowledge.saveKnowledgeRetrievalSettings).mockResolvedValue({ ...library, answer_model_profile_id: id, inherit_reranker: true })
  vi.mocked(knowledge.getKnowledgeVisualProfileChoices).mockResolvedValue({
    profiles: [], active_profile_id: null, capabilities: { defaults: {}, options: [
      { id, name: '读图', roles: ['vision', 'multimodal', 'ocr'] },
    ] },
  })
  vi.mocked(knowledge.getKnowledgeAnswerModelOptions).mockResolvedValue([{ id, name: '企业问答', model_id: 'chat' }])
  vi.mocked(knowledge.getKnowledgeEmbeddingOptions).mockResolvedValue({
    profiles: [{ model: 'vec', revision: 'v1', dimensions: 512, is_default: true }],
    default_model: 'vec', default_revision: 'v1',
  })
  const view = openLibrary(true)
  try {
    await flushPromises()
    for (const label of ['库设置', '模型配置']) await view.findAll('button').find(b => b.text() === label)!.trigger('click')
    await flushPromises()
    await view.get('#vector-profile').setValue('vec\nv1')
    expect(knowledge.startKnowledgeVectorRebuild).not.toHaveBeenCalled()
    await view.get('[aria-label="问答模型"]').setValue(id)
    await view.get('[aria-label="检索重排模型"]').setValue('inherit')
    await view.get('.document-control__retrieval form').trigger('submit')
    await flushPromises()
    expect(knowledge.saveKnowledgeRetrievalSettings).toHaveBeenCalledWith('quality', 5, 0.2, id, 'inherit')
    expect(view.find('#image-multimodal').exists()).toBe(false)
    expect(view.get('#image-ocr').text()).toContain('读图')
    expect(view.get('#image-ocr').text()).toContain('自动复用')
    await view.get('#image-vision').setValue(id)
    expect(view.get('#image-ocr option').text()).toContain('读图')
    await view.get('#image-ocr').setValue(id)
    await view.get('.parse-config__main').trigger('submit')
    expect(knowledge.saveNativeParseSettings).toHaveBeenCalledWith('quality', expect.objectContaining({
      image_policy: expect.objectContaining({ mode: 'basic', vision: id, ocr: id, multimodal: null }),
    }))
  } finally { view.unmount() }
})

it.each(['manager', 'publisher', 'draft', 'receipt', 'scheduled', 'offline-submit', 'offline-release'])('直接发布列表按权限和版本分流 %s', async scenario => {
  const isDraft = scenario === 'draft' || scenario === 'offline-submit'
  if (scenario === 'offline-submit') vi.mocked(submitControlledVersion).mockRejectedValueOnce(
    new UnconfirmedWrite('submit', async () => ({ operation: 'submit' })))
  if (scenario === 'offline-release') vi.mocked(releaseControlledVersion).mockRejectedValueOnce(
    new UnconfirmedWrite('release', async () => ({ operation: 'release' })))
  vi.mocked(knowledge.getKnowledgeBase).mockResolvedValue({
    ...library, capabilities: scenario === 'manager' ? ['read', 'manage'] : ['read', 'publish', 'contribute'],
  })
  vi.mocked(getLibraryWorkflow).mockResolvedValue({
    ...workflow,
    revisions: [{ ...workflow.revisions[0], status: isDraft ? 'draft' : 'approved',
      scheduled_release_status: scenario === 'scheduled' ? 'queued' : null }],
    settings: {
      publish_mode: 'direct', nodes: [], release_mode: 'manual', allow_scheduled_release: true,
      require_publisher_distinct: false, require_acknowledgment: scenario === 'receipt',
      auto_release_actor_id: null, auto_release_recipient_ids: [],
    },
  })
  const view = openLibrary(true)
  try {
    await flushPromises()
    const button = view.find('.document-control__publish')
    if (scenario === 'scheduled') {
      expect(view.text()).toContain('待生效')
      expect(button.exists()).toBe(false)
      return
    }
    if (!isDraft) expect(view.text()).toContain('V3 · 待发布')
    if (scenario === 'manager') {
      expect(button.attributes('disabled')).toBeDefined()
      expect(view.text()).toContain('需文控员权限')
      return
    }
    await button.trigger('click')
    await flushPromises()
    if (scenario.startsWith('offline-')) {
      expect(view.text()).toContain('自动核对')
      window.dispatchEvent(new Event('online'))
      await flushPromises()
      expect(view.text()).toContain(isDraft ? '已确认提交' : '已确认发布')
      expect(view.text()).not.toContain('自动核对')
      expect(releaseControlledVersion).toHaveBeenCalledTimes(isDraft ? 0 : 1)
      expect(submitControlledVersion).toHaveBeenCalledTimes(isDraft ? 1 : 0)
      return
    }
    if (scenario === 'receipt') {
      expect(releaseControlledVersion).not.toHaveBeenCalled()
      expect(view.find('dialog').exists()).toBe(true)
      return
    }
    if (scenario === 'draft') expect(submitControlledVersion).toHaveBeenCalledWith('v3', '')
    expect(releaseControlledVersion).toHaveBeenCalledWith('v3', [])
  } finally { view.unmount() }
})

it('切换分块保留引擎和整页复核，试解析与保存共用参数', async () => {
  const id = 'b'.repeat(32)
  vi.mocked(knowledge.getKnowledgeVisualProfileChoices).mockResolvedValue({
    profiles: [], active_profile_id: null, capabilities: { defaults: {}, options: [
      { id, name: '企业视觉', roles: ['vision', 'multimodal', 'ocr'] },
    ] },
  })
  vi.mocked(knowledge.previewDocument).mockResolvedValue([])
  vi.mocked(knowledge.saveNativeParseSettings).mockResolvedValue(library)
  const view = openLibrary(true)
  try {
    await flushPromises()
    for (const label of ['库设置', '解析与分块']) await view.findAll('button').find(b => b.text() === label)!.trigger('click')
    await view.get('[aria-label="解析引擎"]').setValue('deepdoc')
    await view.get('[aria-label="图片 OCR"]').setValue(false)
    await view.get('[aria-label="视觉增强"]').setValue(true)
    await view.get('#image-vision').setValue(id)
    await view.get('input[value="deep"]').setValue(true)
    await view.get('[aria-label="分块方法"]').setValue('figure')
    await view.get('[aria-label="按 token 合并"]').setValue(true)
    await view.get('[aria-label="重叠比例"]').setValue(15)
    const file = new File(['test'], '文件.pdf')
    const input = view.get('[aria-label="试解析文件"]')
    Object.defineProperty(input.element, 'files', { value: [file] })
    await input.trigger('change')
    expect(knowledge.previewDocument).not.toHaveBeenCalled()
    await view.findAll('button').find(b => b.text() === '开始试解析')!.trigger('click')
    await flushPromises()
    const payload = vi.mocked(knowledge.previewDocument).mock.calls.at(-1)![2]
    expect(payload.chunk_options).toMatchObject({
      engine: 'deepdoc', image_ocr: false, boundary: 'figure', page_vision: true, overlap_percent: 15,
    })
    expect(payload.image_policy).toMatchObject({ mode: 'deep', vision: id })
    await view.get('.parse-config__main').trigger('submit')
    expect(knowledge.saveNativeParseSettings).toHaveBeenCalledWith('quality', payload)
  } finally { view.unmount() }
})
