import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ChatView from './ChatView.vue'
import * as composerApi from '../api/chatComposer'
import {
  createBrowserPairing, executeBrowserTask, getBrowserCapabilities, getBrowserTask, getCloudBrowserFrame,
  getCloudBrowserSession, listLocalBrowserResults, setBrowserTaskMode, type BrowserTask,
} from '../api/browser'
import { getConnector, savePersonalAccount, type ConnectorDetail } from '../api/connectors'
import { activatePersonalModel, listPersonalModels } from '../api/personalModels'

import * as api from '../api/chat'
import * as memoryApi from '../api/chatMemory'
import * as workApi from '../api/chatWork'
import type { ChatWork } from '../api/chatWork'
import { ApiError } from '../api/client'
import * as agentApi from '../api/agents'
import type { Message, Snapshot } from '../api/chat'
import type { Approval } from '../api/approvals'
import { getChatReport, type ChatReport } from '../api/chatReports'
import { getMaterial } from '../api/materials'
import { getKnowledgeBase, listAllKnowledgeBases, type KnowledgeBase } from '../api/knowledge'
import { getToolCalls, type ToolCall } from '../api/tools'
import { useAuthStore } from '../stores/auth'

vi.mock('../api/agents', () => ({ listAgents: vi.fn() }))
vi.mock('../api/chatMemory', async original => ({
  ...await original<typeof import('../api/chatMemory')>(), getMemories: vi.fn(), saveMemory: vi.fn(),
}))
vi.mock('../api/browser', () => ({
  createBrowserPairing: vi.fn(), getBrowserCapabilities: vi.fn(), listLocalBrowserResults: vi.fn(),
  getBrowserTask: vi.fn(), setBrowserTaskMode: vi.fn(), executeBrowserTask: vi.fn(),
  getCloudBrowserFrame: vi.fn(), getCloudBrowserSession: vi.fn(),
}))
vi.mock('../api/connectors', async original => ({
  ...await original<typeof import('../api/connectors')>(), getConnector: vi.fn(), savePersonalAccount: vi.fn(),
}))
vi.mock('../api/personalModels', () => ({ listPersonalModels: vi.fn(), activatePersonalModel: vi.fn() }))
vi.mock('../api/chatComposer', () => ({ getComposerOptions: vi.fn(), getContextUsage: vi.fn(), compressContext: vi.fn() }))
vi.mock('../api/tools', () => ({ getToolCalls: vi.fn() }))
vi.mock('../api/knowledge', () => ({ getKnowledgeBase: vi.fn(), listAllKnowledgeBases: vi.fn() }))
vi.mock('../api/chatReports', async (getActual) => ({ ...await getActual<typeof import('../api/chatReports')>(), getChatReport: vi.fn() }))
vi.mock('../api/materials', async (importOriginal) => {
  const original = await importOriginal<typeof import('../api/materials')>()
  return { ...original, getMaterial: vi.fn() }
})
vi.mock('../api/chat', async () => {
  const original = await vi.importActual<typeof import('../api/chat')>('../api/chat')
  return { ...original, listConversations: vi.fn(), getMessages: vi.fn(), getRun: vi.fn(), createRun: vi.fn(), createRunWithFiles: vi.fn(), cancelRun: vi.fn(), watchRun: vi.fn(), createConversation: vi.fn() }
})
vi.mock('../api/chatWork', async original => ({
  ...await original<typeof import('../api/chatWork')>(),
  listConversationWork: vi.fn(),
  listPendingWork: vi.fn(),
  retryChatWork: vi.fn(),
}))
const first: Message = { id: 'm1', conversation_id: 'c1', run_id: null, sequence: 1, role: 'user', content: '旧问题', status: 'completed' }
const mailAccount = { bound: false, guide_url: 'https://example.com/imap', fields: [
  { key: 'email', label: '邮箱地址', secret: false }, { key: 'auth_code', label: '授权码', secret: true },
] }
const mailDetail: ConnectorDetail = {
  key: 'qq_mail', kind: 'api', name: 'QQ 邮箱', description: '', icon: '', enabled: true, status: 'connected',
  last_error: null, last_error_code: null, last_checked_at: null, last_success_at: null, auth_status: 'unknown',
  auth_action: null, config_fields: [], config_values: {}, tools: [], personal_account: mailAccount,
}
const old: Snapshot = { run: { id: 'r1', conversation_id: 'c1', status: 'completed', model: 'test', error_code: null, error_message: null }, message: { ...first, id: 'm2', run_id: 'r1', sequence: 2, role: 'assistant', content: '旧回答' } }
const current: Snapshot = { run: { ...old.run, id: 'r2', status: 'running' }, message: { ...old.message, id: 'm4', run_id: 'r2', sequence: 4, content: '部分内容', status: 'streaming' } }
const dailyWork: ChatWork = {
  id: 'r1', run_id: 'r1', conversation_id: 'c1', title: '整理早会日报',
  status: 'waiting_login', reason: '报表平台需要登录', updated_at: '2026-12-04T00:00:00Z',
  steps: [{
    id: 'plan', title: '确定查询范围', status: 'completed', detail: '使用早班数据',
    source_url: 'https://example.test/reports',
    facts: [{ label: '日期', value: '12 月 4 日' }, { label: '车间', value: '冲压' }],
    reason: null, started_at: null, finished_at: null,
  }, {
    id: 'read', title: '读取早会指标', status: 'waiting', detail: null,
    source_url: 'javascript:alert(1)', facts: [], reason: '等待报表系统登录', started_at: null, finished_at: null,
  }],
}
const imageAttachment = { id: 'f1', filename: '图表.png', media_type: 'image/png', size_bytes: 4, text_available: false, text_truncated: false }
const pendingQuestion: api.Clarification = {
  id: 'q1', question: '通知适用于哪些员工？', reason: '不同人员适用的制度不同。', mode: 'multiple',
  options: ['总部', '分公司', '暂未确定'], exclusive_options: ['暂未确定'], status: 'pending', selected_options: [], answer_text: null,
}
async function openQuestion() {
  const message = { ...old.message, content: pendingQuestion.question, clarification: pendingQuestion }
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, message], has_more: false, active_run_id: null })
  vi.mocked(api.getRun).mockResolvedValue({ ...old, message })
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  return wrapper
}
const reportRef = { id: 'report-1', title: '月度销量报表' }
const report: ChatReport = {
  ...reportRef,
  explanation: '按月汇总销量',
  columns: ['月份', '销量'],
  rows: [['一月 <img src=x>', 32], ['二月', null]],
  charts: [{ title: '销量趋势', type: 'line', x: '月份', y: ['销量'] }],
  source_files: ['销量.csv'],
  code: 'print("</code><script>示例</script>")\n',
}
const executionCalls = (runId: string, status: ToolCall['status'], title: string): ToolCall[] => [
  { id: runId + '-plan', run_id: runId, tool_name: 'update_plan', status: 'completed',
    days: null, error_code: null, created_at: '', finished_at: '',
    result: JSON.stringify({ steps: [{ title, status: status === 'completed' ? 'completed' : 'in_progress' }] }) },
  { id: runId + '-child', run_id: runId, tool_name: 'delegate_agent', status,
    days: null, error_code: null, created_at: '', finished_at: null,
    result: JSON.stringify({ title: '复核数据', role: 'reviewer' }) },
]

afterEach(() => { vi.useRealTimers() })

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  setActivePinia(createPinia())
  const auth = useAuthStore()
  auth.session = { user: { id: 'u1', username: 'user', display_name: '测试用户' }, workspaces: [], csrf_token: '', expires_at: '' }
  auth.selectedWorkspaceId = 'w1'
  vi.resetAllMocks()
  vi.mocked(composerApi.getComposerOptions).mockResolvedValue({ skills: [], connectors: [], capacity: 1000 })
  vi.mocked(composerApi.getContextUsage).mockResolvedValue({ characters: 100, capacity: 1000, can_compress: true, summary_version: 0, model: null, agent_profile_id: null })
  vi.mocked(listPersonalModels).mockResolvedValue({ profiles: [], shared_default: { name: '共享', model_id: '模型 A', provider: 'deepseek', vision_model_id: '', base_url: '' } })
  vi.mocked(getToolCalls).mockResolvedValue([])
  vi.mocked(agentApi.listAgents).mockResolvedValue([])
  vi.mocked(api.listConversations).mockResolvedValue([{ id: 'c1', title: '测试对话', status: 'active', updated_at: '' }])
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, old.message], has_more: false, active_run_id: null })
  vi.mocked(api.getRun).mockImplementation(async id => id === 'r1' ? old : current)
  vi.mocked(api.watchRun).mockReturnValue(vi.fn())
  vi.mocked(workApi.listConversationWork).mockResolvedValue([])
  vi.mocked(workApi.listPendingWork).mockResolvedValue([])
})

it('首页和历史翻页只读取活跃对话，已归档记录不抢占最近三个位置', async () => {
  const items = Array.from({ length: 51 }, (_, index) => ({
    id: 'active-' + index, title: '在用对话 ' + index, status: 'active', updated_at: '',
  }))
  const archived = { id: 'archived', title: '已归档的验收记录', status: 'archived', updated_at: '' }
  vi.mocked(api.listConversations).mockImplementation(async (offset = 0, status) => {
    const rows = status === 'active' ? items : [archived, ...items]
    return rows.slice(offset, offset + 50)
  })
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  expect(wrapper.findAll('.chat__recent .chat__row strong').map(node => node.text())).toEqual([
    '在用对话 0', '在用对话 1', '在用对话 2',
  ])
  await wrapper.get('.chat__recent header button').trigger('click')
  await flushPromises()
  await wrapper.findAll('button').find(button => button.text() === '加载更多')!.trigger('click')
  await flushPromises()
  expect(api.listConversations).toHaveBeenLastCalledWith(50, 'active')
  expect(wrapper.text()).toContain('在用对话 50')
  expect(wrapper.text()).not.toContain(archived.title)
  wrapper.unmount()
})

it('对话列表加载失败不影响模型且可单独重试', async () => {
  vi.mocked(api.listConversations).mockRejectedValueOnce(new Error('超时'))
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  expect(wrapper.text()).not.toContain('还没有对话')
  await wrapper.get('[aria-label="更多功能"]').trigger('click')
  expect(wrapper.text()).toContain('模型 A')
  await wrapper.findAll('button').find(b => b.text() === '重试加载对话')!.trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('测试对话')
  wrapper.unmount()
})

it('从待处理进入对应对话并聚焦原浏览器任务卡，在进度中保留查询范围和来源', async () => {
  const clarification: api.Clarification = {
    ...pendingQuestion, id: 'r1', mode: 'text', options: [], browser_task_id: 'daily-report',
  }
  const question = { ...old.message, clarification }
  vi.mocked(workApi.listConversationWork).mockResolvedValue([dailyWork])
  vi.mocked(workApi.listPendingWork).mockResolvedValue([dailyWork])
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, question], has_more: false, active_run_id: null })
  vi.mocked(api.getRun).mockResolvedValue({ ...old, message: question })
  vi.mocked(getBrowserTask).mockResolvedValue({
    id: 'daily-report', url: 'https://example.test/reports', operation: 'read', mode: null,
    status: 'choose_mode', cloud_session_id: null, result: null, local_enabled: true, cloud_enabled: true,
  })
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat')
  const wrapper = mount(ChatView, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
  await wrapper.get('[aria-label="更多功能"]').trigger('click')
  const pending = wrapper.findAll('button').find(button => button.text().includes('待处理 ·'))!
  expect(pending.text()).toContain('1')
  await pending.trigger('click')
  await flushPromises()
  const link = wrapper.get('dialog .chat-pending__link')
  expect(link.text()).toContain('整理早会日报')
  expect(link.text()).toContain('等待登录')
  await link.trigger('click')
  await flushPromises()

  expect(router.currentRoute.value.fullPath).toBe('/chat/c1?work=r1')
  expect(wrapper.find('dialog').exists()).toBe(false)
  expect(document.activeElement).toBe(wrapper.get('.browser-task').element)
  expect(wrapper.get('.browser-task').text()).toContain('使用本机扩展')
  const progress = wrapper.get<HTMLDetailsElement>('.chat-work-progress')
  expect(progress.element.open).toBe(true)
  expect(progress.text()).toContain('1 / 2 步已完成')
  expect(progress.get('ol').text()).toContain('冲压')
  expect(progress.get('ol').text()).toContain('等待报表系统登录')
  expect(progress.get('ol a').attributes('href')).toBe('https://example.test/reports')
  expect(progress.find('a[href^="javascript:"]').exists()).toBe(false)
  expect(api.createRun).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('从同一次失败运行重试并连接新运行，保留聊天草稿', async () => {
  const failed = { ...old, run: { ...old.run, status: 'failed' as const }, message: { ...old.message, status: 'interrupted' as const } }
  const failedWork: ChatWork = { ...dailyWork, status: 'retryable', reason: '读取超时' }
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, failed.message], has_more: false, active_run_id: null })
  vi.mocked(api.getRun).mockResolvedValue(failed)
  vi.mocked(workApi.listConversationWork).mockResolvedValue([failedWork])
  vi.mocked(workApi.listPendingWork).mockResolvedValue([failedWork])
  vi.mocked(workApi.retryChatWork).mockImplementation(async () => {
    vi.mocked(api.getMessages).mockResolvedValue({ items: [first, failed.message, current.message], has_more: false, active_run_id: 'r2' })
    vi.mocked(api.getRun).mockResolvedValue(current)
    vi.mocked(workApi.listConversationWork).mockResolvedValue([{ ...failedWork, run_id: 'r2', status: 'running', reason: null }])
    vi.mocked(workApi.listPendingWork).mockResolvedValue([])
    return current
  })
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1?work=r1')
  const wrapper = mount(ChatView, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()

  const composer = wrapper.get<HTMLTextAreaElement>('textarea')
  await composer.setValue('还在编辑的另一条问题')
  expect(document.activeElement).toBe(wrapper.get('#work-progress-r1').element)
  await wrapper.get('.chat-work-progress__actions button').trigger('click')
  await flushPromises()

  expect(workApi.retryChatWork).toHaveBeenCalledExactlyOnceWith('r1', 'r1')
  expect(api.createRun).not.toHaveBeenCalled()
  expect(api.watchRun).toHaveBeenCalledWith('r2', expect.any(Function), expect.any(Function))
  expect(wrapper.get('.chat-work-progress').element.closest('article')?.textContent).toContain('部分内容')
  expect(wrapper.find('.chat__pending').exists()).toBe(false)
  expect(composer.element.value).toBe('还在编辑的另一条问题')
  wrapper.unmount()
})

it('切换对话后丢弃旧进度响应，并在卸载时停止待处理轮询', async () => {
  vi.useFakeTimers()
  let finishOld!: (tasks: ChatWork[]) => void
  vi.mocked(workApi.listConversationWork).mockImplementation(id => id === 'c1'
    ? new Promise(resolve => { finishOld = resolve }) : Promise.resolve([]))
  vi.mocked(workApi.listPendingWork).mockResolvedValue([dailyWork])
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()

  await router.push('/chat/c2')
  await flushPromises()
  finishOld([dailyWork])
  await flushPromises()
  expect(workApi.listConversationWork).toHaveBeenLastCalledWith('c2')
  expect(wrapper.find('.chat-work-progress').exists()).toBe(false)
  const beforePolling = vi.mocked(workApi.listPendingWork).mock.calls.length
  await vi.advanceTimersByTimeAsync(5_000)
  expect(workApi.listPendingWork).toHaveBeenCalledTimes(beforePolling + 1)
  wrapper.unmount()
  await vi.advanceTimersByTimeAsync(10_000)
  expect(workApi.listPendingWork).toHaveBeenCalledTimes(beforePolling + 1)
})

it('浏览器任务完成后自动接续，并允许用同一幂等键重试和回看结果', async () => {
  const clarification: api.Clarification = {
    ...pendingQuestion, id: 'r1', options: [], mode: 'text', question: '请完成浏览器任务',
    browser_task_id: 'browser-task',
  }
  const question: Message = { ...old.message, content: clarification.question, clarification }
  const base: BrowserTask = {
    id: 'browser-task', url: 'https://example.test/table', operation: 'read', mode: null,
    status: 'choose_mode', cloud_session_id: null, result: null, local_enabled: true, cloud_enabled: true,
  }
  const completed: BrowserTask = {
    ...base, status: 'completed', mode: 'local',
    result: { url: base.url, title: '我的表格', columns: ['状态'], rows: [['已读取']] },
  }
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, question], has_more: false, active_run_id: null })
  vi.mocked(api.getRun).mockResolvedValue({ ...old, message: question })
  vi.mocked(getBrowserTask).mockResolvedValueOnce(base).mockResolvedValue(completed)
  vi.mocked(setBrowserTaskMode).mockResolvedValue({ ...base, status: 'waiting_device', mode: 'local' })
  vi.mocked(api.createRun).mockRejectedValueOnce(new Error('网络暂时不可用')).mockImplementation(async () => {
    const user = { ...first, id: 'm3', sequence: 3, content: '已完成浏览器任务' }
    const previous = { ...question, clarification: { ...clarification, status: 'answered' as const, answer_text: user.content } }
    const answer = {
      ...current.message, status: 'completed' as const, content: '已读取表格。',
      execution: { input_sequence: 3, continued_from: 'r1', has_activity: false, started_at: null, finished_at: null },
    }
    const snapshot: Snapshot = { run: { ...current.run, status: 'completed' }, message: answer }
    vi.mocked(api.getMessages).mockResolvedValue({ items: [first, previous, user, answer], has_more: false, active_run_id: null })
    vi.mocked(api.getRun).mockResolvedValue(snapshot)
    return snapshot
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/chat/:conversationId?', component: ChatView },
      { path: '/capabilities', component: { template: '<div />' } },
    ],
  })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  const card = wrapper.get('.browser-task')
  const composer = wrapper.get('textarea')
  await composer.setValue('保留的草稿')
  expect(wrapper.get<HTMLButtonElement>('button[aria-label="发送"]').element.disabled).toBe(true)
  expect(wrapper.find('.clarification').exists()).toBe(false)
  await card.findAll('button').find(button => button.text().includes('使用本机扩展'))!.trigger('click')
  await flushPromises()
  expect(setBrowserTaskMode).toHaveBeenCalledWith(base.id, 'local')
  expect(card.get('a[href="https://example.test/table"]').text()).toContain('打开目标网页')
  await card.findAll('button').find(button => button.text() === '刷新状态')!.trigger('click')
  await flushPromises()
  expect(api.createRun).toHaveBeenCalledOnce()
  expect(api.createRun).toHaveBeenCalledWith('c1', '已完成浏览器任务', expect.any(String), [], undefined, {
    question_id: 'r1', selected_options: [], text: '已完成浏览器任务',
  })
  expect(card.get('td').text()).toBe('已读取')
  await card.findAll('button').find(button => button.text() === '继续问答')!.trigger('click')
  await flushPromises()
  expect(vi.mocked(api.createRun).mock.calls[0]?.[2]).toBe(vi.mocked(api.createRun).mock.calls[1]?.[2])
  expect(api.createRun).toHaveBeenCalledTimes(2)
  expect(wrapper.get('.browser-task td').text()).toBe('已读取')
  expect(wrapper.get('.browser-task').text()).not.toContain('继续问答')
  expect(composer.element.value).toBe('保留的草稿')
  wrapper.unmount()
})

it('云端任务从历史恢复登录状态，允许继续执行后查看填表字段', async () => {
  const clarification: api.Clarification = {
    ...pendingQuestion, id: 'r1', options: [], mode: 'text', question: '请完成浏览器任务',
    browser_task_id: 'cloud-fill',
  }
  const question: Message = { ...old.message, content: clarification.question, clarification }
  const waiting: BrowserTask = {
    id: 'cloud-fill', url: 'https://example.test/form', operation: 'fill_preview', status: 'waiting_cloud',
    mode: 'cloud', cloud_session_id: 'cloud-session', result: null, message: '请手动登录后继续。',
    local_enabled: true, cloud_enabled: true,
  }
  vi.mocked(getBrowserTask).mockResolvedValue(waiting)
  vi.mocked(getCloudBrowserSession).mockResolvedValue({
    id: 'cloud-session', url: waiting.url, title: '填表', status: 'active',
  })
  vi.mocked(getCloudBrowserFrame).mockReturnValue(new Promise(() => {}))
  vi.mocked(executeBrowserTask).mockResolvedValue({
    ...waiting, status: 'completed', result: { url: waiting.url, title: '填表', fields: [{ label: '备注', value: '<b>请审核</b>' }] },
  })
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, question], has_more: false, active_run_id: null })
  vi.mocked(api.getRun).mockResolvedValue({ ...old, message: question })
  vi.mocked(api.createRun).mockRejectedValue(new Error('网络暂时不可用'))
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  const card = wrapper.get('.browser-task')
  expect(card.text()).toContain('请手动登录后继续。')
  expect(getCloudBrowserSession).toHaveBeenCalledWith('cloud-session')
  const request = vi.mocked(getCloudBrowserFrame).mock.calls[0]
  expect(request?.[0]).toBe('cloud-session')
  await card.findAll('button').find(button => button.text() === '继续任务')!.trigger('click')
  await flushPromises()
  expect(executeBrowserTask).toHaveBeenCalledWith(waiting.id)
  expect(card.get('dd').text()).toBe('<b>请审核</b>')
  expect(card.find('dd b').exists()).toBe(false)
  expect(card.find('button[type="submit"]').exists()).toBe(false)
  expect(request?.[1].aborted).toBe(true)
  wrapper.unmount()
})

it('从 QQ 邮箱进入问答只预填草稿，且不覆盖正在编辑的内容', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat?plugin=qq_mail')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  const composer = wrapper.get<HTMLTextAreaElement>('.chat-composer textarea')
  expect(composer.element.value).toContain('我的 QQ 邮箱')
  expect(router.currentRoute.value.query.plugin).toBeUndefined()
  await composer.setValue('保留这条草稿')
  await router.push('/chat?plugin=qq_mail')
  await flushPromises()
  expect(composer.element.value).toBe('保留这条草稿')
  expect(api.createRun).not.toHaveBeenCalled()
  expect(api.createConversation).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('通过聊天工具配对本机扩展，并把读取结果追加到现有草稿', async () => {
  const id = '580ef5af-1810-47f5-a10a-9e218ec10a1b'
  vi.mocked(getBrowserCapabilities).mockResolvedValue({ local_enabled: true, cloud_enabled: false })
  vi.mocked(createBrowserPairing).mockResolvedValue({ code: 'TEST-CODE', expires_at: '2026-12-02T15:00:00Z' })
  vi.mocked(listLocalBrowserResults).mockResolvedValue([{
    id, url: 'https://example.test/schedules', title: '<script>读取页面</script>',
    columns: ['状态'], rows: [['已启用']], mode: 'local', created_at: '2026-12-02T14:00:00Z',
  }])
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  const composer = wrapper.get<HTMLTextAreaElement>('.chat-composer textarea')
  await composer.setValue('已有问题')
  await wrapper.get('[aria-label="更多功能"]').trigger('click')
  await wrapper.findAll('.chat-composer__panel button').find(button => button.text() === '浏览器读取')!.trigger('click')
  await flushPromises()
  const panel = wrapper.get('dialog')
  expect(panel.get('td').text()).toBe('已启用')
  expect(panel.find('script').exists()).toBe(false)
  await panel.findAll('button').find(button => button.text() === '生成配对码')!.trigger('click')
  await flushPromises()
  expect(panel.text()).toContain('TEST-CODE')
  await panel.get('.browser-read__primary').trigger('click')
  await flushPromises()
  expect(wrapper.find('dialog').exists()).toBe(false)
  expect(composer.element.value).toBe('已有问题\n请读取浏览器结果并概括表格内容（浏览器结果编号：' + id + '）')
  expect(api.createRun).not.toHaveBeenCalled()
  expect(api.createConversation).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('从历史恢复询问卡，处理互斥选项，用选项和补充发起一轮且保留聊天草稿', async () => {
  vi.mocked(composerApi.getComposerOptions).mockResolvedValue({ capacity: 1000, skills: [{ key: 's1', name: '提取要点' }], connectors: [] })
  const wrapper = await openQuestion()
  const card = wrapper.get('.clarification')
  expect(card.text()).toContain(pendingQuestion.question)
  expect(card.get('button').attributes('disabled')).toBeDefined()
  expect(wrapper.text()).not.toContain('本次未生成正文')
  expect(wrapper.find('.chat__message--assistant .answer-message__body').exists()).toBe(false)
  const [head, branch, unsure] = card.findAll<HTMLInputElement>('input')
  await head!.setValue(true)
  await unsure!.setValue(true)
  expect(head!.element.checked).toBe(false)
  await branch!.setValue(true)
  expect(unsure!.element.checked).toBe(false)
  await head!.setValue(true)
  await card.get('textarea').setValue('只发给销售')
  await wrapper.get('.chat-composer textarea').setValue('我还要问另外一件事')
  await wrapper.get('[aria-label="更多功能"]').trigger('click')
  await wrapper.findAll('.chat__resource').find(button => button.text().includes('提取要点'))!.trigger('click')
  const control = wrapper.get('input[type="file"]')
  Object.defineProperty(control.element, 'files', { value: [new File(['草稿'], '其他通知.txt', { type: 'text/plain' })] })
  await control.trigger('change')
  let finish!: (snapshot: Snapshot) => void
  vi.mocked(api.createRun).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  await card.get('form').trigger('submit')
  await card.get('form').trigger('submit')
  expect(api.createRun).toHaveBeenCalledTimes(1)
  expect(api.createRun).toHaveBeenCalledWith('c1', '总部\n分公司\n只发给销售', expect.any(String), [], undefined, {
    question_id: 'q1', selected_options: ['总部', '分公司'], text: '只发给销售',
  })
  const answered: Message = { ...old.message, clarification: {
    ...pendingQuestion, status: 'answered', selected_options: ['总部', '分公司'], answer_text: '只发给销售',
  } }
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, answered, current.message], has_more: false, active_run_id: 'r2' })
  vi.mocked(api.getRun).mockResolvedValue(current)
  finish(current)
  await flushPromises()
  expect(wrapper.get('.clarification').text()).toContain('已确认')
  expect(wrapper.get('.clarification').find('form').exists()).toBe(false)
  expect(wrapper.get<HTMLTextAreaElement>('.chat-composer textarea').element.value).toBe('我还要问另外一件事')
  expect(wrapper.get('[aria-label="待发送附件"]').text()).toContain('其他通知.txt')
  expect(wrapper.get('[aria-label="本轮已选能力"]').text()).toContain('提取要点')
  expect(api.createRunWithFiles).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('从聊天输入框提交补充材料时，附件、本轮选择和问题编号一起发给续答运行', async () => {
  vi.mocked(composerApi.getComposerOptions).mockResolvedValue({ capacity: 1000, skills: [{ key: 's1', name: '提取要点' }], connectors: [] })
  const wrapper = await openQuestion()
  await wrapper.get('[aria-label="更多功能"]').trigger('click')
  await wrapper.findAll('.chat__resource').find(button => button.text().includes('提取要点'))!.trigger('click')
  const file = new File(['销售部'], '适用范围.txt', { type: 'text/plain' })
  const control = wrapper.get('input[type="file"]')
  Object.defineProperty(control.element, 'files', { value: [file] })
  await control.trigger('change')
  vi.mocked(api.createRunWithFiles).mockResolvedValue(current)
  await wrapper.get('.chat-composer textarea').setValue('见适用范围')
  await wrapper.get('.chat-composer').trigger('submit')
  await flushPromises()
  expect(api.createRunWithFiles).toHaveBeenCalledWith('c1', '见适用范围', expect.any(String), [file], [],
    { skills: ['s1'] }, { question_id: 'q1', selected_options: [], text: '见适用范围' })
  expect(wrapper.find('[aria-label="待发送附件"]').exists()).toBe(false)
  expect(wrapper.find('[aria-label="本轮已选能力"]').exists()).toBe(false)
  wrapper.unmount()
})

it('聊天框可以直接回答待补问题，也可以明确另起话题', async () => {
  const wrapper = await openQuestion()
  vi.mocked(api.createRun).mockRejectedValue(new Error('网络中断'))
  const composer = wrapper.get('.chat-composer')
  await composer.get('textarea').setValue('只给分公司的')
  await composer.trigger('submit')
  await flushPromises()
  expect(api.createRun).toHaveBeenLastCalledWith('c1', '只给分公司的', expect.any(String), [], undefined, {
    question_id: 'q1', selected_options: [], text: '只给分公司的',
  })
  const key = vi.mocked(api.createRun).mock.lastCall?.[2]
  await wrapper.get('.chat__reply-mode button').trigger('click')
  await composer.trigger('submit')
  await flushPromises()
  expect(api.createRun).toHaveBeenLastCalledWith('c1', '只给分公司的', expect.any(String))
  expect(vi.mocked(api.createRun).mock.lastCall?.[2]).not.toBe(key)
  wrapper.unmount()
})

it('另一标签页已经答复时重新读取卡片状态，不能再重复提交', async () => {
  const wrapper = await openQuestion()
  const message: Message = { ...old.message, clarification: { ...pendingQuestion, status: 'answered', answer_text: '总部' } }
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, message], has_more: false, active_run_id: null })
  vi.mocked(api.getRun).mockResolvedValue({ ...old, message })
  vi.mocked(api.createRun).mockRejectedValue(new ApiError('此询问已处理', 409))
  await wrapper.get('.clarification textarea').setValue('分公司')
  await wrapper.get('.clarification form').trigger('submit')
  await flushPromises()
  expect(wrapper.get('.clarification__summary').text()).toBe('总部')
  expect(wrapper.find('.clarification form').exists()).toBe(false)
  expect(wrapper.text()).toContain('此询问已处理')
  wrapper.unmount()
})

it('连接器使用入口返回原对话，接收授权能力及草稿，等待用户发送', async () => {
  vi.mocked(composerApi.getComposerOptions).mockResolvedValue({ capacity: 1000, skills: [], connectors: [{ key: 'qq_mail', name: 'QQ 邮箱' }] })
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push({ path: '/chat/c1', query: { plugin: 'qq_mail', prompt: '帮我整理收件箱' } })
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  expect(router.currentRoute.value.fullPath).toBe('/chat/c1')
  expect(wrapper.get('textarea').element.value).toBe('帮我整理收件箱')
  expect(wrapper.get('[aria-label="本轮已选能力"]').text()).toContain('QQ 邮箱')
  expect(api.createRun).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('切换本对话模型和技能进入实际提交参数，上下文使用服务端字符预算', async () => {
  vi.mocked(composerApi.getComposerOptions).mockResolvedValue({ capacity: 1000, skills: [{ key: 's1', name: '提取要点' }], connectors: [] })
  vi.mocked(listPersonalModels).mockResolvedValue({ shared_default: { name: '企业', model_id: '企业模型', provider: 'deepseek', vision_model_id: '', base_url: '' },
    profiles: [{ id: 'p1', model_id: '个人模型', name: '工作', provider: 'deepseek', active: false, has_api_key: true, base_url: '', vision_model_id: '' }] })
  vi.mocked(composerApi.compressContext).mockResolvedValue({ characters: 15, capacity: 1000, can_compress: false, summary_version: 1, model: null, agent_profile_id: null })
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  expect(wrapper.get('.chat__model-pick').text()).toBe('企业模型（默认）')
  await wrapper.get('.chat__model-pick').trigger('click')
  await wrapper.findAll('dialog button').find(button => button.text().includes('个人模型'))!.trigger('click')
  expect(wrapper.get('.chat__model-pick').text()).toBe('个人模型')
  expect(activatePersonalModel).not.toHaveBeenCalled()
  await wrapper.get('.chat__model-pick').trigger('click')
  await flushPromises()
  const models = await listPersonalModels()
  vi.mocked(activatePersonalModel).mockResolvedValue({ ...models, profiles: models.profiles.map(p => ({ ...p, active: true })) })
  await wrapper.get('[aria-label="我的默认语言模型"]').setValue('p1')
  await flushPromises()
  expect(activatePersonalModel).toHaveBeenCalledWith('p1')
  expect(wrapper.get('.chat__model-pick').text()).toBe('个人模型（默认）')
  await wrapper.get('[aria-label="关闭弹窗"]').trigger('click')
  await wrapper.get('.chat__meter').trigger('click')
  await wrapper.findAll('dialog button').find(button => button.text() === '压缩上下文')!.trigger('click')
  await flushPromises()
  expect(composerApi.compressContext).toHaveBeenCalledWith('c1', 'p1')
  expect(wrapper.get('dialog').text()).toContain('100 → 15')
  await wrapper.get('[aria-label="关闭弹窗"]').trigger('click')
  await wrapper.get('[aria-label="更多功能"]').trigger('click')
  await wrapper.findAll('.chat__resource').find(button => button.text().includes('提取要点'))!.trigger('click')
  expect(wrapper.get('[aria-label="本轮已选能力"]').text()).toContain('提取要点')
  await wrapper.get('textarea').setValue('汇总进展')
  vi.mocked(api.createRun).mockResolvedValue(current)
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(api.createRun).toHaveBeenCalledWith('c1', '汇总进展', expect.any(String), [], { model: 'p1', skills: ['s1'] })
  expect(wrapper.find('[aria-label="本轮已选能力"]').exists()).toBe(false)
  wrapper.unmount()
})

it('用户选择已开放的企业模型时提交企业档案标识', async () => {
  vi.mocked(listPersonalModels).mockResolvedValue({
    profiles: [],
    shared_default: { name: '企业默认', model_id: 'MiMo', provider: 'deepseek', vision_model_id: '', base_url: '' },
    enterprise_models: [{ id: 'enterprise-1', name: '工作模型', model_id: 'DeepSeek' }],
  })
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const view = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  expect(view.get('.chat__model-pick').text()).toContain('MiMo')
  await view.get('.chat__model-pick').trigger('click')
  await view.findAll('dialog button').find(button => button.text().includes('工作模型'))!.trigger('click')
  expect(view.get('.chat__model-pick').text()).toBe('DeepSeek')
  vi.mocked(api.createRun).mockResolvedValue(current)
  await view.get('textarea').setValue('整理要点')
  await view.get('form').trigger('submit')
  await flushPromises()
  expect(api.createRun).toHaveBeenCalledWith('c1', '整理要点', expect.any(String), [], { model: 'enterprise:enterprise-1' })
  view.unmount()
})

it('询问接续时可用企业默认覆盖已关闭的企业模型', async () => {
  vi.mocked(composerApi.getContextUsage).mockResolvedValue({
    characters: 100, capacity: 1000, can_compress: true, summary_version: 0,
    model: 'enterprise:closed', agent_profile_id: null,
  })
  const view = await openQuestion()
  expect(view.get('.chat__model-pick').text()).toBe('所选模型不可用')
  await view.get('.chat__model-pick').trigger('click')
  await view.findAll('dialog button').find(button => button.text().includes('模型 A'))!.trigger('click')
  vi.mocked(api.createRun).mockResolvedValue(current)
  const card = view.get('.clarification')
  await card.get('input').setValue(true)
  await card.get('form').trigger('submit')
  await flushPromises()
  expect(vi.mocked(api.createRun).mock.calls.at(-1)?.[4]).toEqual({ model: 'shared' })
  view.unmount()
})

it('对话内绑定邮箱支持重试，返回时保留当前问题与附件', async () => {
  vi.mocked(getConnector).mockResolvedValue(mailDetail)
  vi.mocked(savePersonalAccount).mockRejectedValueOnce(new Error('保存失败')).mockResolvedValue({ ...mailAccount, bound: true })
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/chat/:conversationId?', component: ChatView },
    { path: '/materials', component: { template: '<div />' } },
  ] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  await wrapper.get('textarea').setValue('只查明天下午的会议')
  const control = wrapper.get('input[type="file"]')
  Object.defineProperty(control.element, 'files', { configurable: true, value: [new File(['agenda'], '议程.txt')] })
  await control.trigger('change')
  await wrapper.get('[aria-label="更多功能"]').trigger('click')
  await wrapper.findAll('button').find(b => b.text() === '查邮箱里的会议通知')!.trigger('click')
  await flushPromises()
  await wrapper.get('input[type="email"]').setValue('member@example.com')
  await wrapper.get('input[type="password"]').setValue('example-code')
  await wrapper.get('.personal-account__form').trigger('submit')
  await flushPromises()
  expect(wrapper.get('[role="dialog"]').text()).toContain('保存失败')
  await wrapper.get('.personal-account__form').trigger('submit')
  await flushPromises()
  expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
  expect(router.currentRoute.value.path).toBe('/chat/c1')
  expect(wrapper.get('textarea').element.value).toBe('只查明天下午的会议')
  expect(wrapper.get('[aria-label="待发送附件"]').text()).toContain('议程.txt')
  expect(api.createRunWithFiles).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('已绑定的邮箱快捷入口直接准备问题，空间停用时保留原草稿', async () => {
  const bound = { ...mailDetail, personal_account: { ...mailAccount, bound: true } }
  vi.mocked(getConnector).mockResolvedValueOnce({ ...bound, enabled: false }).mockResolvedValue(bound)
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  await wrapper.get('[aria-label="更多功能"]').trigger('click')
  const shortcut = wrapper.findAll('button').find(b => b.text().includes('查邮箱里的会议通知'))!
  await shortcut.trigger('click')
  await flushPromises()
  expect(wrapper.get('[role="dialog"]').find('input[type="password"]').exists()).toBe(false)
  await wrapper.get('[aria-label="关闭插件详情"]').trigger('click')
  expect(wrapper.get('textarea').element.value).toBe('')
  await wrapper.get('[aria-label="更多功能"]').trigger('click')
  await wrapper.findAll('button').find(b => b.text().includes('查邮箱里的会议通知'))!.trigger('click')
  await flushPromises()
  expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
  expect(wrapper.get('textarea').element.value).toContain('项目会议通知')
  expect(api.createRun).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('附件可移除，纯附件发送使用 multipart，网络失败时保留同一提交键', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  const file = new File(['test'], '图表.png', { type: 'image/png' })
  const text = new File(['demo'], '说明.txt', { type: 'text/plain' })
  const control = wrapper.get('input[type="file"]')
  Object.defineProperty(control.element, 'files', { configurable: true, value: [file, text] })
  await control.trigger('change')
  await wrapper.get('[aria-label="移除 说明.txt"]').trigger('click')
  vi.mocked(api.createRunWithFiles).mockRejectedValueOnce(new Error('连接超时')).mockResolvedValueOnce(current)
  await wrapper.get('.chat-composer').trigger('submit')
  await flushPromises()
  expect(wrapper.get('[aria-label="待发送附件"]').text()).toContain('图表.png')
  expect(wrapper.text()).toContain('连接超时')
  await wrapper.get('.chat-composer').trigger('submit')
  await flushPromises()
  const calls = vi.mocked(api.createRunWithFiles).mock.calls
  expect(calls[0]).toEqual(['c1', '请帮我查看这些附件。', expect.any(String), [file], []])
  expect(calls[1]).toEqual(calls[0])
  expect(wrapper.find('[aria-label="待发送附件"]').exists()).toBe(false)
  wrapper.unmount()
})

it('历史附件可下载并重新附加到当前对话', async () => {
  vi.mocked(api.getMessages).mockResolvedValue({ items: [{ ...first, attachments: [imageAttachment] }, old.message], has_more: false, active_run_id: null })
  vi.mocked(api.createRun).mockResolvedValue(current)
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  expect(wrapper.get('[aria-label="下载 图表.png"]').attributes('href')).toContain('/attachments/f1/file?')
  await wrapper.get('[aria-label="再次附加 图表.png"]').trigger('click')
  await wrapper.get('.chat-composer').trigger('submit')
  await flushPromises()
  expect(api.createRun).toHaveBeenCalledWith('c1', '请帮我查看这些附件。', expect.any(String), ['f1'])
  wrapper.unmount()
})

it('历史回答直接显示生成文件并提供鉴权下载', async () => {
  const file = { ...imageAttachment, filename: '复盘.md', media_type: 'text/markdown', text_available: true }
  const message = { ...old.message, attachments: [file], content: '报告已保存' }
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, message], has_more: false, active_run_id: null })
  vi.mocked(api.getRun).mockResolvedValue({ ...old, message })
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/chat/:conversationId?', component: ChatView },
    { path: '/materials/:id', component: { template: '<div />' } },
  ] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  const card = wrapper.get('.answer-message__files')
  expect(card.get('h3').text()).toBe('生成的文件')
  const download = card.get('[aria-label="下载 复盘.md"]')
  expect(download.text()).toBe('下载')
  expect(download.attributes('href')).toContain('/attachments/f1/file?')
  expect(card.get('a[href="/materials/f1"]').text()).toBe('查看材料')
  const reuse = card.get('button[aria-label="再次附加 复盘.md"]')
  await reuse.trigger('click')
  expect(reuse.attributes('disabled')).toBeDefined()
  expect(wrapper.get('[aria-label="待发送附件"]').text()).toContain('复盘.md')
  wrapper.unmount()
})

it('材料页的引用进入目标会话草稿，刷新链接不会反复添加', async () => {
  vi.mocked(getMaterial).mockResolvedValue({ ...imageAttachment, origin: 'uploaded', created_at: '', excerpt: '', source_conversation_id: 'other' })
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1?material=f1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  expect(getMaterial).toHaveBeenCalledWith('f1')
  expect(wrapper.get('[aria-label="待发送附件"]').text()).toContain('图表.png')
  expect(router.currentRoute.value.query.material).toBeUndefined()
  wrapper.unmount()
})

it('回看上文时流式回答不抢滚动位置，点击回到底部后继续跟随', async () => {
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, current.message], has_more: false, active_run_id: 'r2' })
  vi.mocked(api.getRun).mockResolvedValue(current)
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  const transcript = wrapper.get<HTMLElement>('.chat__transcript')
  Object.defineProperties(transcript.element, { scrollHeight: { value: 1200 }, clientHeight: { value: 400 } })
  transcript.element.scrollTop = 180
  await transcript.trigger('scroll')
  const receive = vi.mocked(api.watchRun).mock.calls[0]![1]
  receive({ ...current, message: { ...current.message, content: '下一段' } })
  await flushPromises()
  expect(transcript.element.scrollTop).toBe(180)
  await wrapper.get('button[aria-label="回到底部"]').trigger('click')
  await flushPromises()
  expect(transcript.element.scrollTop).toBeGreaterThanOrEqual(800)
  expect(wrapper.find('button[aria-label="回到底部"]').exists()).toBe(false)
  expect(wrapper.find('.chat__knowledge-pick').exists()).toBe(false)
  wrapper.unmount()
})

it('恢复后展示当前待审批步骤，执行后切换到下一张审批卡', async () => {
  const approval: Approval = {
    id: 'a1', run_id: 'r2', tool_call_id: 't1', tool_name: 'create_private_skill', tool_version: 1,
    risk_level: 'write', args_preview: { name: '复盘' }, status: 'pending', requested_at: '',
    expires_at: new Date(Date.now() + 60000).toISOString(), decided_at: null, decision_comment: null,
  }
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, current.message], has_more: false, active_run_id: 'r2' })
  vi.mocked(api.getRun).mockResolvedValue({ ...current, approval })
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  expect(wrapper.get('[role="alertdialog"]').text()).toContain('创建私有技能草稿')
  const receive = vi.mocked(api.watchRun).mock.calls[0]![1]
  receive({ ...current, approval: { ...approval, status: 'executed' } })
  await flushPromises()
  expect(wrapper.find('[role="alertdialog"]').exists()).toBe(false)
  receive({ ...current, approval: { ...approval, id: 'a2', tool_call_id: 't2', tool_name: 'publish_private_skill' } })
  await flushPromises()
  expect(wrapper.get('[role="alertdialog"]').text()).toContain('发布私有技能版本')
  wrapper.unmount()
})

it('输入区通过加号统一打开 Agent、能力和快捷指令，点击外部收起', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }, { path: '/materials', component: { template: '<div />' } }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
  const opener = wrapper.get('[aria-label="更多功能"]')
  expect(opener.text()).toContain('+')
  expect(wrapper.find('[aria-label="选择 Agent"]').exists()).toBe(true)
  await opener.trigger('click')
  const menu = wrapper.get('[aria-label="输入框功能"]')
  expect(menu.text()).toContain('已配置的连接器')
  expect(menu.get('a[href="/materials"]').text()).toContain('我的材料')
  expect(menu.text()).toContain('整理成表格')
  await wrapper.get('textarea').trigger('pointerdown')
  expect(wrapper.find('[aria-label="输入框功能"]').exists()).toBe(false)
  await opener.trigger('click')
  await wrapper.get('.chat__capabilities').trigger('click')
  expect(wrapper.find('[aria-label="输入框功能"]').exists()).toBe(false)
  expect(wrapper.find('[aria-label="本次能力"]').exists()).toBe(true)
  wrapper.unmount()
})

it('恢复数据库历史，提交追问并停止生成', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  expect(wrapper.text()).toContain('旧问题')
  expect(wrapper.text()).toContain('旧回答')
  vi.mocked(api.createRun).mockResolvedValue(current)
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, old.message, { ...first, id: 'm3', sequence: 3, content: '继续说明' }, current.message], has_more: false, active_run_id: 'r2' })
  await wrapper.get('textarea').setValue('继续说明')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(api.createRun).toHaveBeenCalledWith('c1', '继续说明', expect.any(String))
  expect(wrapper.text()).toContain('部分内容')
  const stopped: Snapshot = { run: { ...current.run, status: 'cancelled' }, message: { ...current.message, status: 'interrupted' } }
  vi.mocked(api.cancelRun).mockResolvedValue(stopped)
  await wrapper.get('.chat-composer__stop').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('已停止')
  expect(wrapper.text()).toContain('部分回答 · 未完成')
  expect(api.cancelRun).toHaveBeenCalledWith('r2')
  wrapper.unmount()
})

it('计划、子 Agent 和工具统一在回答内，收起继续轮询，旧轮记录独立', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, old.message, current.message], has_more: false, active_run_id: 'r2' })
  const toolCalls = vi.mocked(getToolCalls)
  toolCalls.mockImplementation(async id => executionCalls(id, id === 'r1' ? 'completed' : 'running', id === 'r1' ? '旧轮计划' : '当前计划'))
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
  const records = wrapper.findAll<HTMLDetailsElement>('.tool-calls')
  const latest = records[1]!
  expect(latest.element.open).toBe(false)
  expect(latest.get('summary').text()).toContain('计划 0/1')
  expect(latest.get('[aria-label="工作计划"]').text()).toContain('当前计划')
  expect(latest.get('[aria-label="子 Agent 协作"]').text()).toContain('执行中')
  toolCalls.mockImplementation(async id => executionCalls(id, 'completed', id === 'r1' ? '旧轮计划' : '当前计划'))
  await vi.advanceTimersByTimeAsync(1000)
  expect(latest.element.open).toBe(false)
  expect(latest.get('summary').text()).toContain('计划 1/1')
  latest.element.open = true
  await latest.trigger('toggle')
  vi.mocked(api.watchRun).mock.calls[0]![1]({
    run: { ...current.run, status: 'completed' }, message: { ...current.message, status: 'completed' },
  })
  await flushPromises()
  expect(latest.element.open).toBe(true)
  expect(latest.get('[aria-label="子 Agent 协作"]').text()).toContain('已完成')
  records[0]!.element.open = true
  await records[0]!.trigger('toggle')
  await flushPromises()
  expect(records[0]!.text()).toContain('旧轮计划')
  expect(latest.text()).not.toContain('旧轮计划')
  await latest.get('[aria-label="工作计划"]').trigger('keydown', { key: 'Escape' })
  expect(latest.element.open).toBe(false)
  expect(document.activeElement).toBe(latest.get('summary').element)
  vi.mocked(api.getMessages).mockResolvedValue({ items: [], has_more: false, active_run_id: null })
  await router.push('/chat/c2')
  await flushPromises()
  expect(wrapper.text()).not.toContain('当前计划')
  wrapper.unmount()
})

it('刷新后从回答内展开计划，已读取的执行记录不重复请求', async () => {
  vi.mocked(getToolCalls).mockResolvedValue(executionCalls('r1', 'failed', '已保存的计划'))
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  const progress = wrapper.get<HTMLDetailsElement>('.tool-calls')
  expect(progress.element.open).toBe(false)
  progress.element.open = true
  await progress.trigger('toggle')
  expect(progress.text()).toContain('已保存的计划')
  expect(progress.get('[aria-label="子 Agent 协作"]').text()).toContain('失败')
  expect(getToolCalls).toHaveBeenCalledTimes(1)
  wrapper.unmount()
})

const note = { id: 'memo1', project_id: 'p1', content: '请列出环比', version: 1, enabled: true, updated_at: '' }
const memories = { enabled: true, items: [note], project_id: 'p1', project_name: '周报',
  max_active: 4, max_per_scope: 20, max_content: 300 }
async function memoryChat(path: string) {
  vi.mocked(memoryApi.getMemories).mockResolvedValue(memories)
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push(path)
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  return { wrapper, router }
}

it('在项目新对话中发起记忆请求先预览，取消保留草稿，确认才保存且不创建空对话', async () => {
  const { wrapper } = await memoryChat('/chat?project_id=p1')
  const composer = wrapper.get('form.chat-composer')
  const textarea = composer.get('textarea')
  await textarea.setValue('请记住：请列出环比')
  await composer.trigger('submit')
  await flushPromises()
  expect(memoryApi.getMemories).toHaveBeenCalledWith('', 'p1')
  expect(wrapper.get('dialog textarea').element).toHaveProperty('value', note.content)
  expect(memoryApi.saveMemory).not.toHaveBeenCalled()
  await wrapper.get('[aria-label="关闭弹窗"]').trigger('click')
  expect(textarea.element.value).toBe('请记住：请列出环比')
  vi.mocked(memoryApi.saveMemory).mockResolvedValue(note)
  await composer.trigger('submit')
  await flushPromises()
  await wrapper.get('dialog form').trigger('submit')
  await flushPromises()
  expect(memoryApi.saveMemory).toHaveBeenCalledWith({ project_id: 'p1', content: note.content })
  expect(textarea.element.value).toBe('')
  expect(wrapper.text()).toContain('已保存项目记忆')
  expect(api.createConversation).not.toHaveBeenCalled()
  expect(api.createRun).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('询问是否记住和仅发送原问题都不会写入记忆，选择原问题时草稿与确认框一致', async () => {
  const { wrapper } = await memoryChat('/chat/c1')
  const composer = wrapper.get('form.chat-composer')
  vi.mocked(api.createRun).mockRejectedValue(new Error('测试保留草稿'))
  await composer.get('textarea').setValue('记住我的偏好了吗？')
  await composer.trigger('submit')
  await flushPromises()
  expect(memoryApi.getMemories).not.toHaveBeenCalled()
  expect(api.createRun).toHaveBeenCalledTimes(1)
  await composer.get('textarea').setValue('请记住：临时约定')
  await composer.trigger('submit')
  await flushPromises()
  const justSend = wrapper.findAll('dialog button').find(item => item.text() === '仅发送原问题')!
  await wrapper.get('dialog textarea').setValue('另一个草稿')
  expect(justSend.attributes('disabled')).toBeDefined()
  await wrapper.get('dialog textarea').setValue('临时约定')
  await justSend.trigger('click')
  await flushPromises()
  expect(api.createRun).toHaveBeenLastCalledWith('c1', '请记住：临时约定', expect.any(String))
  expect(memoryApi.saveMemory).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('回看项目记忆并只排除一轮，失败重试保持选择，受理后自动恢复', async () => {
  const message: Message = { ...old.message, memory_refs: [{ id: note.id, scope: 'project', version: 1 }] }
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, message], has_more: false, active_run_id: null })
  vi.mocked(api.getRun).mockResolvedValue({ ...old, message })
  const { wrapper } = await memoryChat('/chat/c1')
  expect(memoryApi.getMemories).not.toHaveBeenCalled()
  await wrapper.get('[aria-label="保存为记忆"]').trigger('click')
  await flushPromises()
  expect(wrapper.get('dialog textarea').element).toHaveProperty('value', first.content)
  await wrapper.get('[aria-label="关闭弹窗"]').trigger('click')
  expect(wrapper.get('.answer-message__memory').text()).toContain('已用项目记忆 · 1')
  await wrapper.get('.answer-message__memory').trigger('click')
  await flushPromises()
  await wrapper.get('[aria-label="下次提问使用记忆 1"]').setValue(false)
  await wrapper.findAll('button').find(item => item.text() === '应用到下次提问')!.trigger('click')
  vi.mocked(api.createRun).mockRejectedValueOnce(new Error('超时')).mockResolvedValueOnce(old)
  const composer = wrapper.get('form.chat-composer')
  await composer.get('textarea').setValue('继续整理')
  await composer.trigger('submit')
  await flushPromises()
  expect(api.createRun).toHaveBeenCalledWith('c1', '继续整理', expect.any(String), [], undefined,
    undefined, undefined, { excluded_ids: [note.id] })
  expect(composer.text()).toContain('本次排除 1 条')
  await composer.trigger('submit')
  await flushPromises()
  expect(vi.mocked(api.createRun).mock.calls[1]).toEqual(vi.mocked(api.createRun).mock.calls[0])
  expect(composer.text()).not.toContain('本次排除')
  wrapper.unmount()
})

it('从工具菜单暂停下一轮，切换项目时不携带上个项目的选择', async () => {
  const { wrapper, router } = await memoryChat('/chat?project_id=p1')
  const click = (text: string) => wrapper.findAll('button').find(item => item.text() === text)!.trigger('click')
  await wrapper.get('[aria-label="更多功能"]').trigger('click')
  await click('长期记忆')
  await flushPromises()
  await click('仅调整下次提问')
  await wrapper.get('.chat-memory__pause input').setValue(true)
  await click('应用到下次提问')
  expect(wrapper.text()).toContain('本次不用记忆')
  await router.push('/chat?project_id=p2')
  await flushPromises()
  expect(wrapper.text()).not.toContain('本次不用记忆')
  wrapper.unmount()
})

it('对话顶部的新对话沿用服务器确认的项目，项目首页草稿与未分类隔离', async () => {
  vi.mocked(api.getMessages).mockResolvedValue({ title: '产量', project_name: '生产', project_id: 'p1',
    items: [first, old.message], has_more: false, active_run_id: null })
  const target = document.createElement('div')
  target.id = 'chat-new-target'
  document.body.appendChild(target)
  const { wrapper, router } = await memoryChat('/chat/c1?project_id=p2')
  try {
    expect(target.querySelector('a')?.getAttribute('href')).toBe('/chat?project_id=p1')
    expect(wrapper.text()).toContain('生产')
    await router.push('/chat?project_id=p1')
    await flushPromises()
    const input = wrapper.get('.chat-composer textarea')
    await input.setValue('请记住：只属于这个项目')
    await router.push('/chat')
    await flushPromises()
    expect(input.element).toHaveProperty('value', '')
    await router.push('/chat?project_id=p1')
    await flushPromises()
    expect(input.element).toHaveProperty('value', '请记住：只属于这个项目')
  } finally {
    wrapper.unmount()
    target.remove()
  }
})

it('编辑原问题保留原话和草稿，明确提交后作为新一轮发送', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  const draft = wrapper.get('textarea')
  await draft.setValue('继续保留的草稿')
  await wrapper.get('[aria-label="编辑问题"]').trigger('click')
  const editor = wrapper.get<HTMLTextAreaElement>('[aria-label="修改问题"]')
  expect(editor.element.value).toBe('旧问题')
  await editor.setValue('编辑后的问题')
  expect(api.createRun).not.toHaveBeenCalled()
  vi.mocked(api.createRun).mockRejectedValueOnce(new Error('重试测试'))
  await wrapper.get('.question-message__submit').trigger('click')
  await flushPromises()
  expect(api.createRun).toHaveBeenCalledWith('c1', '编辑后的问题', expect.any(String))
  expect(editor.element.value).toBe('编辑后的问题')
  expect(draft.element.value).toBe('继续保留的草稿')
  await editor.trigger('keydown', { key: 'Escape' })
  expect(wrapper.text()).toContain('旧问题')
  wrapper.unmount()
})

it('重答使用来源轮次和原附件，不混用未发送草稿，重试复用标识', async () => {
  const message = { ...old.message, can_regenerate: true,
    execution: { input_sequence: 1, continued_from: null, has_activity: false, started_at: null, finished_at: null } }
  vi.mocked(api.getMessages).mockResolvedValue({ items: [{ ...first, attachments: [imageAttachment] }, message], has_more: false, active_run_id: null })
  vi.mocked(api.getRun).mockResolvedValue({ ...old, message })
  vi.mocked(api.createRun).mockRejectedValue(new Error('模拟断线'))
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  await wrapper.get('textarea').setValue('另一个问题')
  const button = wrapper.get('[aria-label="重新生成"]')
  await button.trigger('click')
  await flushPromises()
  await button.trigger('click')
  await flushPromises()
  expect(api.createRun).toHaveBeenCalledWith('c1', first.content, expect.any(String), ['f1'], undefined, undefined, 'r1')
  expect(vi.mocked(api.createRun).mock.calls[0]?.[2]).toBe(vi.mocked(api.createRun).mock.calls[1]?.[2])
  expect(wrapper.get('textarea').element.value).toBe('另一个问题')
  wrapper.unmount()
})

it('助手回答中的 Markdown 表格按表格渲染', async () => {
  const table: Message = {
    ...old.message,
    id: 'm5',
    content: '**知识点日历**\n\n| 天 | 知识点 |\n|---|------|\n| 1 | 什么是 Deep Agent |\n\n```python\nprint(1)\n```',
  }
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, table], has_more: false, active_run_id: null })
  vi.mocked(api.getRun).mockResolvedValue({ run: old.run, message: table })
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  const body = wrapper.findAll('.chat__body')[1]!
  const scroll = body.get('[role="region"][aria-label="表格"]')
  expect(scroll.attributes('tabindex')).toBe('0')
  expect(scroll.find('table').exists()).toBe(true)
  expect(body.findAll('th')).toHaveLength(2)
  expect(body.text()).toContain('什么是 Deep Agent')
  expect(body.text()).not.toContain('|---|')
  expect(body.get('.markdown-body__code-header').text()).toContain('python')
  expect(body.get('.markdown-body__copy').text()).toBe('复制代码')
  wrapper.unmount()
})

it('引用侧栏以本条回答的运行记录为准，同编号不串号且未引用片段不计数', async () => {
  const previousAnswer = { ...old.message, content: '历史结论[1]，重复引用[1]，无法验证[3]。' }
  const latestAnswer = { ...current.message, content: '当前结论[1]。', status: 'completed' }
  const retrieval = (runId: string, name: string): ToolCall => ({
    id: runId, run_id: runId, tool_name: 'auto_knowledge_retrieval', status: 'completed',
    result: JSON.stringify({ chunks: [
      { index: 1, content: name + '原文', document_name: name },
      { index: 2, content: '未引用原文', document_name: '未引用文件' },
    ] }),
    days: null, error_code: null, created_at: '', finished_at: null,
  })
  vi.mocked(getToolCalls).mockImplementation(async id => [retrieval(id, id === 'r1' ? '历史制度' : '新制度')])
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, previousAnswer, latestAnswer], has_more: false, active_run_id: null })
  vi.mocked(api.getRun).mockResolvedValue({ run: { ...current.run, status: 'completed' }, message: latestAnswer })
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
  const [older, latest] = wrapper.findAll('.chat__message--assistant')
  expect(older!.get('details').element.open).toBe(false)
  expect(older!.get('[aria-label="查看 1 条引用"]').text()).toContain('[1]')
  expect(older!.find('button[data-cite="3"]').exists()).toBe(false)
  await older!.get('button[data-cite="1"]').trigger('click')
  const label = '[aria-label="引用来源"]'
  expect(wrapper.get(label).text()).toContain('历史制度原文')
  expect(wrapper.get(label).text()).not.toContain('未引用文件')
  await latest!.get('button[data-cite="1"]').trigger('click')
  expect(wrapper.get(label).text()).toContain('新制度原文')
  expect(wrapper.get(label).text()).not.toContain('历史制度原文')
  await wrapper.get(label).trigger('keydown', { key: 'Escape' })
  expect(wrapper.find(label).exists()).toBe(false)
  expect(document.activeElement).toBe(latest!.get('button[data-cite="1"]').element)
  await older!.get('button[data-cite="1"]').trigger('click')
  await router.push('/chat/c2')
  await flushPromises()
  expect(wrapper.find(label).exists()).toBe(false)
  wrapper.unmount()
})

it('历史接续收起时直接展示结论与成稿，展开后可以查阅已确认问题和原话', async () => {
  const original = { ...first, attachments: [imageAttachment] }
  const question: Message = {
    ...old.message, content: pendingQuestion.question,
    clarification: { ...pendingQuestion, id: 'r1', status: 'answered', selected_options: ['总部'], answer_text: '只发正式员工' },
    execution: { input_sequence: 1, continued_from: null, has_activity: true, started_at: '2026-03-01T09:00:00Z', finished_at: '2026-03-01T09:00:04Z' },
  }
  const confirmation = { ...first, id: 'm3', sequence: 3, content: '总部\n只发正式员工', attachments: [imageAttachment] }
  const answer: Message = {
    ...current.message, status: 'completed', content: '**适用范围需要写清。**\n\n### 可直接使用的文案\n\n> 本通知适用于总部正式员工。',
    execution: { input_sequence: 3, continued_from: 'r1', has_activity: false, started_at: '2026-03-01T10:30:00Z', finished_at: '2026-03-01T10:30:02Z' },
  }
  vi.mocked(api.getMessages).mockResolvedValue({ items: [original, question, confirmation, answer], has_more: false, active_run_id: null })
  vi.mocked(api.getRun).mockResolvedValue({ run: { ...current.run, status: 'completed' }, message: answer })
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  expect(wrapper.findAll('.chat__message--user')).toHaveLength(1)
  expect(wrapper.findAll('.chat__message--assistant')).toHaveLength(1)
  expect(wrapper.find('.clarification').exists()).toBe(false)
  expect(wrapper.get('.answer-message__body').text()).toContain('适用范围需要写清。')
  const details = wrapper.get<HTMLDetailsElement>('details.tool-calls')
  expect(details.element.open).toBe(false)
  expect(details.get('summary').text()).toContain('用时 6 秒')
  details.element.open = true
  await details.trigger('toggle')
  await flushPromises()
  expect(wrapper.find('.clarification').exists()).toBe(false)
  expect(details.text()).toContain(pendingQuestion.question)
  expect(details.text()).toContain('只发正式员工')
  expect(wrapper.get('.answer-message__body').text()).toContain('适用范围需要写清。')
  expect(wrapper.get('.markdown-body__copy-draft').element.closest('details')).toBeNull()
  details.element.open = false
  await details.trigger('toggle')
  await flushPromises()
  expect(wrapper.find('.clarification').exists()).toBe(false)
  expect(wrapper.find('.markdown-body__copy-draft').exists()).toBe(true)
  wrapper.unmount()
})

it('追问将对应回答节选放进草稿，不覆盖草稿也不发送', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  const followUp = wrapper.findAll('button').find(button => button.text() === '基于此回答追问')!
  await wrapper.get('textarea').setValue('尚未发出的草稿')
  expect(followUp.element.disabled).toBe(true)
  await wrapper.get('textarea').setValue('')
  await followUp.trigger('click')
  expect(wrapper.get('textarea').element.value).toContain('旧回答')
  expect(api.createRun).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('提交失败后保留输入并复用幂等键重试', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  vi.mocked(api.createRun).mockRejectedValue(new Error('网络暂时不可用'))
  await wrapper.get('textarea').setValue('保留的问题')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(wrapper.get('textarea').element.value).toBe('保留的问题')
  expect(wrapper.text()).toContain('网络暂时不可用')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(vi.mocked(api.createRun).mock.calls[0]?.[2]).toBe(vi.mocked(api.createRun).mock.calls[1]?.[2])
  wrapper.unmount()
})


it('新对话在首次发送时创建，并导航到可刷新的地址', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat')
  vi.mocked(api.createConversation).mockResolvedValue({ id: 'c1', title: '新对话', status: 'active', updated_at: '' })
  vi.mocked(api.getMessages).mockResolvedValue({ items: [], has_more: false, active_run_id: null })
  vi.mocked(api.createRun).mockImplementation(async () => {
    vi.mocked(api.getMessages).mockResolvedValue({ items: [{ ...first, content: '新问题' }, current.message], has_more: false, active_run_id: 'r2' })
    return current
  })
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  expect(wrapper.text()).toContain('今天，先处理哪件事？')
  await wrapper.get('textarea').setValue('新问题')
  await wrapper.get('form').trigger('submit')
  await vi.waitFor(() => expect(api.createRun).toHaveBeenCalled())
  await flushPromises()
  expect(router.currentRoute.value.path).toBe('/chat/c1')
  expect(api.createConversation).toHaveBeenCalledTimes(1)
  expect(wrapper.text()).toContain('新问题')
  wrapper.unmount()
})

it('从知识库进入时将可撤销的范围随问答提交', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat?knowledge_base_id=kb-1')
  vi.mocked(getKnowledgeBase).mockResolvedValue({
    id: 'kb-1', name: '质量规程', status: 'ready', description: '', visibility: 'workspace',
    error_code: null, parser_id: 'general', parser_settings: {
      chunk_token_size: 512, delimiters: ['\n'], overlapped_percent: 0.1, use_parent_child: false,
      parent_child_delimiter: '\n', pdf_parse_method: null, auto_keywords_top_n: null, auto_questions_top_n: null,
    },
    created_at: '', updated_at: '', embedding_model: '', document_count: 0, chunk_count: 0,
  })
  vi.mocked(api.createConversation).mockResolvedValue({ id: 'c1', title: '新对话', status: 'active', updated_at: '' })
  vi.mocked(api.getMessages).mockResolvedValue({ items: [], has_more: false, active_run_id: null })
  vi.mocked(api.createRun).mockResolvedValue(old)
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  expect(wrapper.get('[aria-label="问答知识库"]').text()).toContain('质量规程')
  await wrapper.get('textarea').setValue('如何检验？')
  await wrapper.get('form').trigger('submit')
  await vi.waitFor(() => expect(api.createRun).toHaveBeenCalled())
  await flushPromises()
  expect(api.createRun).toHaveBeenCalledWith('c1', '如何检验？', expect.any(String), [], { knowledge_base_id: 'kb-1' })
  expect(router.currentRoute.value.fullPath).toBe('/chat/c1?knowledge_base_id=kb-1')
  await wrapper.get('[aria-label="移除知识库 质量规程"]').trigger('click')
  await flushPromises()
  expect(router.currentRoute.value.fullPath).toBe('/chat/c1')
  expect(wrapper.find('[aria-label="问答知识库"]').exists()).toBe(false)
  wrapper.unmount()
})

it('知识库服务未启用时资料范围提示原因，不向停用的接口发送请求', async () => {
  vi.mocked(composerApi.getComposerOptions).mockResolvedValue({
    skills: [], connectors: [], capacity: 1000, knowledge_available: false,
  })
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat', component: ChatView }] })
  await router.push('/chat')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  await wrapper.get('[aria-label="更多功能"]').trigger('click')
  await wrapper.findAll('button').find(button => button.text().includes('资料范围 ·'))!.trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('知识库未启用')
  expect(wrapper.text()).toContain('整理成表格')
  expect(wrapper.text()).not.toContain('检索知识库')
  expect(listAllKnowledgeBases).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('资料读取失败可单独重试，空列表显示提示，切换工作空间后不显示旧选项', async () => {
  vi.mocked(listAllKnowledgeBases).mockRejectedValueOnce(new Error('超时'))
    .mockResolvedValueOnce([]).mockResolvedValueOnce([{ id: 'lib', name: '历史库', status: 'ready' } as KnowledgeBase])
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat', component: ChatView }] })
  await router.push('/chat')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  async function openScope() {
    await wrapper.get('[aria-label="更多功能"]').trigger('click')
    await wrapper.findAll('button').find(button => button.text().includes('资料范围 ·'))!.trigger('click')
    await flushPromises()
  }
  await openScope()
  expect(wrapper.text()).toContain('无法读取可用知识库')
  await wrapper.findAll('button').find(button => button.text() === '重试')!.trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('暂无可选知识库')
  await wrapper.get('.chat__choice').trigger('click')
  await flushPromises()
  await openScope()
  expect(wrapper.text()).toContain('历史库')
  useAuthStore().selectedWorkspaceId = 'w2'
  await flushPromises()
  expect(wrapper.text()).not.toContain('历史库')
  wrapper.unmount()
})

it('统一问答可选择受控库，提交时不携带普通模型与能力选择', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat')
  const controlled: KnowledgeBase = {
    id: 'kb-controlled', name: '质量受控库', status: 'ready', control_kind: 'department',
    description: '', visibility: 'workspace', error_code: null, parser_id: 'general',
    parser_settings: {
      chunk_token_size: 512, delimiters: ['\n'], overlapped_percent: 0.1, use_parent_child: false,
      parent_child_delimiter: '\n', pdf_parse_method: null, auto_keywords_top_n: null, auto_questions_top_n: null,
    },
    created_at: '', updated_at: '', embedding_model: '', document_count: 1, chunk_count: 1,
  }
  vi.mocked(listAllKnowledgeBases).mockResolvedValue([controlled])
  vi.mocked(getKnowledgeBase).mockResolvedValue(controlled)
  vi.mocked(api.createConversation).mockResolvedValue({ id: 'c1', title: '新对话', status: 'active', updated_at: '' })
  vi.mocked(api.getMessages).mockResolvedValue({ items: [], has_more: false, active_run_id: null })
  vi.mocked(api.createRun).mockResolvedValue(old)
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  await wrapper.get('[aria-label="更多功能"]').trigger('click')
  await wrapper.findAll('button').find(button => button.text().includes('资料范围 ·'))!.trigger('click')
  await flushPromises()
  await wrapper.findAll('button').find(button => button.text().includes('质量受控库'))!.trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('受控资料仅使用专用模型或原文摘录回答')
  await wrapper.get('textarea').setValue('来料检验标准是什么？')
  await wrapper.get('form').trigger('submit')
  await vi.waitFor(() => expect(api.createRun).toHaveBeenCalledWith(
    'c1', '来料检验标准是什么？', expect.any(String), [], { knowledge_base_id: 'kb-controlled' },
  ))
  wrapper.unmount()
})

it('切换对话后迟到的历史请求不会覆盖新对话', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  let release: ((value: api.MessagePage) => void) | undefined
  vi.mocked(api.getMessages).mockImplementation(async id => id === 'c1' ? new Promise(resolve => { release = resolve }) : { items: [{ ...first, id: 'other', conversation_id: 'c2', content: '另一段对话' }], has_more: false, active_run_id: null })
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  await router.push('/chat/c2')
  await flushPromises()
  release?.({ items: [first], has_more: false, active_run_id: null })
  await flushPromises()
  expect(wrapper.text()).toContain('另一段对话')
  expect(wrapper.text()).not.toContain('旧问题')
  wrapper.unmount()
})

it('失败后先恢复请求供确认，在同一对话发送时才重新执行', async () => {
  const failed: Snapshot = { run: { ...old.run, status: 'failed', error_message: '网络不可用' }, message: { ...old.message, status: 'interrupted' } }
  vi.mocked(api.getRun).mockResolvedValue(failed)
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, failed.message], has_more: false, active_run_id: null })
  vi.mocked(api.createRun).mockResolvedValue(current)
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  const retry = wrapper.findAll('button').find(button => button.text() === '编辑后重试')
  expect(retry).toBeDefined()
  await wrapper.get('textarea').setValue('先保留这份草稿')
  expect(retry!.element.disabled).toBe(true)
  await wrapper.get('textarea').setValue('')
  await retry!.trigger('click')
  await flushPromises()
  expect(wrapper.get('textarea').element.value).toBe('旧问题')
  expect(api.createRun).not.toHaveBeenCalled()
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(api.createRun).toHaveBeenCalledWith('c1', '旧问题', expect.any(String))
  expect(router.currentRoute.value.path).toBe('/chat/c1')
  wrapper.unmount()
})

it('草稿在会话间隔离，刷新后恢复，且不跨空间或账号显示', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const auth = useAuthStore()
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  await wrapper.get('textarea').setValue('会话一草稿')
  await router.push('/chat/c2')
  await flushPromises()
  expect(wrapper.get('textarea').element.value).toBe('')
  await wrapper.get('textarea').setValue('会话二草稿')
  await router.push('/chat/c1')
  await flushPromises()
  expect(wrapper.get('textarea').element.value).toBe('会话一草稿')
  wrapper.unmount()

  const resumed = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  expect(resumed.get('textarea').element.value).toBe('会话一草稿')
  auth.selectedWorkspaceId = 'w2'
  await flushPromises()
  expect(resumed.get('textarea').element.value).toBe('')
  await resumed.get('textarea').setValue('另一空间草稿')
  auth.session = { ...auth.session!, user: { ...auth.session!.user, id: 'u2' } }
  await flushPromises()
  expect(resumed.get('textarea').element.value).toBe('')
  resumed.unmount()
})

it('首次提交失败时把草稿保留在新建的对话内', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat')
  vi.mocked(api.createConversation).mockResolvedValue({ id: 'c2', title: '新对话', status: 'active', updated_at: '' })
  vi.mocked(api.getMessages).mockResolvedValue({ items: [], has_more: false, active_run_id: null })
  vi.mocked(api.createRun).mockRejectedValue(new Error('请求失败'))
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  await wrapper.get('textarea').setValue('新会话草稿')
  await wrapper.get('form').trigger('submit')
  await vi.waitFor(() => expect(api.createRun).toHaveBeenCalledTimes(1))
  expect(router.currentRoute.value.path).toBe('/chat/c2')
  expect(wrapper.get('textarea').element.value).toBe('新会话草稿')
  await router.push('/chat')
  await flushPromises()
  expect(wrapper.get('textarea').element.value).toBe('')
  wrapper.unmount()
})

it('旧会话提交成功后不清除用户切换到的新会话草稿', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c2')
  let completeRun: ((value: Snapshot) => void) | undefined
  vi.mocked(api.createRun).mockImplementation(() => new Promise(resolve => { completeRun = resolve }))
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  await wrapper.get('textarea').setValue('另一会话的草稿')
  await router.push('/chat/c1')
  await flushPromises()
  await wrapper.get('textarea').setValue('已发送的问题')
  await wrapper.get('form').trigger('submit')
  await router.push('/chat/c2')
  await flushPromises()
  expect(wrapper.get('textarea').element.value).toBe('另一会话的草稿')
  completeRun?.(current)
  await flushPromises()
  expect(wrapper.get('textarea').element.value).toBe('另一会话的草稿')
  await router.push('/chat/c1')
  await flushPromises()
  expect(wrapper.get('textarea').element.value).toBe('')
  await router.push('/chat/c2')
  await flushPromises()
  expect(wrapper.get('textarea').element.value).toBe('另一会话的草稿')
  wrapper.unmount()
})
it('补充要求先停止正在运行的对话，再提交新要求', async () => {
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, current.message], has_more: false, active_run_id: 'r2' })
  vi.mocked(api.cancelRun).mockResolvedValue({ run: { ...current.run, status: 'cancelled' }, message: { ...current.message, status: 'interrupted' } })
  vi.mocked(api.createRun).mockResolvedValue(current)
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  await wrapper.get('textarea').setValue('增加一轮复核')
  const button = wrapper.findAll('button').find(item => item.text() === '停止并补充要求')
  await button!.trigger('click')
  await flushPromises()
  expect(api.cancelRun).toHaveBeenCalledWith('r2')
  expect(api.createRun).toHaveBeenCalledWith('c1', '增加一轮复核', expect.any(String))
  expect(vi.mocked(api.cancelRun).mock.invocationCallOrder[0]).toBeLessThan(vi.mocked(api.createRun).mock.invocationCallOrder[0]!)
  wrapper.unmount()
})

it('停止请求失败时不会自动发送补充要求', async () => {
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, current.message], has_more: false, active_run_id: 'r2' })
  vi.mocked(api.cancelRun).mockRejectedValue(new Error('停止请求失败'))
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  await wrapper.get('textarea').setValue('未发送的补充要求')
  const button = wrapper.findAll('button').find(item => item.text() === '停止并补充要求')
  await button!.trigger('click')
  await flushPromises()
  expect(api.createRun).not.toHaveBeenCalled()
  expect(wrapper.get('textarea').element.value).toBe('未发送的补充要求')
  expect(wrapper.text()).toContain('停止请求失败')
  wrapper.unmount()
})

it('历史报表加载失败后可重试并查看表格、源文件及原始 Python', async () => {
  const message = { ...old.message, content: '', reports: [reportRef] }
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, message], has_more: false, active_run_id: null })
  vi.mocked(api.getRun).mockResolvedValue(old)
  vi.mocked(getChatReport).mockRejectedValueOnce(new Error('请求超时')).mockResolvedValueOnce(report)
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router], stubs: { ReportChart: true } } })
  await flushPromises()
  const card = wrapper.get('.chat-report')
  expect(card.get('[role="status"]').text()).toContain('请求超时')
  await card.get('button').trigger('click')
  await flushPromises()
  expect(getChatReport).toHaveBeenCalledTimes(2)
  expect(getChatReport).toHaveBeenCalledWith('c1', reportRef.id)
  await card.get('.answer-table__plot').trigger('click')
  expect(card.find('report-chart-stub').exists()).toBe(true)
  await card.get('button[aria-pressed="false"]').trigger('click')
  expect(card.get('[role="region"]').attributes('tabindex')).toBe('0')
  expect(card.get('th').attributes('scope')).toBe('col')
  expect(card.get('td').text()).toBe('一月 <img src=x>')
  expect(card.find('img, script').exists()).toBe(false)
  expect(card.text()).toContain('销量.csv')
  expect(card.get('pre > code').element.textContent).toBe(report.code)
  expect(card.get('.markdown-body__copy').text()).toBe('复制代码')
  await card.get('.markdown-body__wrap').trigger('click')
  expect(card.get('pre').classes()).toContain('markdown-body__wrapped')
  wrapper.unmount()
})

it('运行快照更新时保留报表与已展开内容，并支持基于报表继续追问', async () => {
  const message = { ...current.message, content: '' }
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, message], has_more: false, active_run_id: 'r2' })
  vi.mocked(api.getRun).mockResolvedValue({ ...current, message })
  vi.mocked(getChatReport).mockResolvedValue(report)
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router], stubs: { ReportChart: true } } })
  await flushPromises()
  const receive = vi.mocked(api.watchRun).mock.calls[0]![1]
  receive({ ...current, message: { ...message, reports: [reportRef] } })
  await flushPromises()
  const disclosure = wrapper.get('.chat-report details').element
  disclosure.setAttribute('open', '')
  receive({ ...current, message: { ...message, reports: [{ ...reportRef }] } })
  receive({ run: { ...current.run, status: 'completed' }, message: { ...message, status: 'completed' } })
  await flushPromises()
  expect(wrapper.get('.chat-report details').element).toBe(disclosure)
  expect(disclosure.hasAttribute('open')).toBe(true)
  expect(getChatReport).toHaveBeenCalledTimes(1)
  expect(wrapper.text()).not.toContain('本次未生成正文')
  const followUp = wrapper.findAll('button').find(button => button.text() === '基于此回答追问')
  expect(followUp).toBeDefined()
  await followUp!.trigger('click')
  expect(wrapper.get('textarea').element.value).toContain(reportRef.title)
  wrapper.unmount()
})

it('发送后采纳历史中已完成的回答，不再用提交时的快照覆盖正文', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  const finished: Snapshot = {
    run: { ...current.run, status: 'completed' },
    message: { ...current.message, status: 'completed', content: '已经持久化的完整回答' },
  }
  vi.mocked(api.createRun).mockResolvedValue(current)
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, finished.message], has_more: false, active_run_id: null })
  vi.mocked(api.getRun).mockResolvedValueOnce(finished).mockRejectedValue(new Error('连接中断'))
  await wrapper.get('textarea').setValue('很快就能回答的问题')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(wrapper.text()).toContain(finished.message.content)
  expect(wrapper.find('.chat-composer__stop').exists()).toBe(false)
  expect(api.watchRun).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('重新连接期间停止生成，迟到的运行中快照不能重新开启流', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, current.message], has_more: false, active_run_id: 'r2' })
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  vi.mocked(api.watchRun).mock.calls[0]![2]('连接中断')
  await flushPromises()
  let resume!: (value: Snapshot) => void
  vi.mocked(api.getRun).mockImplementationOnce(() => new Promise(resolve => { resume = resolve }))
  await wrapper.get('.chat__connection button').trigger('click')
  vi.mocked(api.cancelRun).mockResolvedValue({
    run: { ...current.run, status: 'cancelled' }, message: { ...current.message, status: 'interrupted' },
  })
  await wrapper.get('.chat-composer__stop').trigger('click')
  await flushPromises()
  resume(current)
  await flushPromises()
  expect(wrapper.text()).toContain('已停止')
  expect(api.watchRun).toHaveBeenCalledTimes(1)
  wrapper.unmount()
})

it('重连失败可再次尝试，恢复后清除故障提示并仅保留最新连接', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/chat/:conversationId?', component: ChatView }] })
  await router.push('/chat/c1')
  vi.mocked(api.getMessages).mockResolvedValue({ items: [first, current.message], has_more: false, active_run_id: 'r2' })
  const wrapper = mount(ChatView, { global: { plugins: [router] } })
  await flushPromises()
  vi.mocked(api.watchRun).mock.calls[0]![2]('连接中断')
  await flushPromises()
  vi.mocked(api.getRun).mockRejectedValueOnce(new Error('网络暂不可用'))
  await wrapper.get('.chat__connection button').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('网络暂不可用')
  let resume!: (value: Snapshot) => void
  vi.mocked(api.getRun).mockImplementationOnce(() => new Promise(resolve => { resume = resolve }))
  await wrapper.get('.chat__connection button').trigger('click')
  await wrapper.get('.chat__connection button').trigger('click')
  await flushPromises()
  resume(current)
  await flushPromises()
  expect(api.watchRun).toHaveBeenCalledTimes(2)
  expect(wrapper.text()).not.toContain('网络暂不可用')
  expect(wrapper.find('.chat__connection').exists()).toBe(false)
  wrapper.unmount()
})
