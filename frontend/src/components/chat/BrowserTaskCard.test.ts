import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import {
  executeBrowserSkill, executeBrowserTask, getBrowserTask, getCloudBrowserFrame, getCloudBrowserSession, retryLocalBrowserTask,
  sendCloudBrowserInput, type BrowserTask, type CloudBrowserSession,
} from '../../api/browser'
import BrowserTaskCard from './BrowserTaskCard.vue'
import CloudBrowserControl from './CloudBrowserControl.vue'

vi.mock('../../api/browser', () => ({
  executeBrowserSkill: vi.fn(),
  executeBrowserTask: vi.fn(), getBrowserTask: vi.fn(), getCloudBrowserSession: vi.fn(),
  getCloudBrowserFrame: vi.fn(), retryLocalBrowserTask: vi.fn(), sendCloudBrowserInput: vi.fn(),
}))

const taskId = 'f05c2c8b-321c-4b1c-97ab-b8a1ff83b648'
const waiting: BrowserTask = {
  id: taskId, url: 'https://example.test/table', operation: 'read', mode: 'local',
  status: 'waiting_device', cloud_session_id: null, result: null, local_enabled: true, cloud_enabled: true,
}

interface BridgeMessage {
  channel: string
  type: 'status' | 'run'
  requestId: string
  taskId?: string
}

function reply(
  requestId: string,
  status: string,
  autoEnabled = true,
  options: Pick<MessageEventInit, 'origin' | 'source'> & { overviewSupported?: boolean } = {},
): void {
  window.dispatchEvent(new MessageEvent('message', {
    origin: window.location.origin,
    source: window,
    ...options,
    data: {
      channel: 'sequence-browser-bridge-response', requestId, status, autoEnabled,
      overviewSupported: options.overviewSupported,
    },
  }))
}

function mountCard() {
  return mount(BrowserTaskCard, {
    props: { taskId, questionId: 'question', pending: true },
    global: { stubs: ['RouterLink'] },
  })
}

beforeEach(() => {
  vi.stubGlobal('URL', Object.assign(class extends URL {}, {
    createObjectURL: vi.fn(() => 'blob:test-frame'),
    revokeObjectURL: vi.fn(),
  }))
  vi.mocked(getBrowserTask).mockReset().mockResolvedValue(waiting)
  vi.mocked(retryLocalBrowserTask).mockReset().mockResolvedValue(waiting)
  vi.mocked(executeBrowserTask).mockReset()
  vi.mocked(executeBrowserSkill).mockReset()
  vi.mocked(getCloudBrowserSession).mockReset()
  vi.mocked(getCloudBrowserFrame).mockReset()
  vi.mocked(sendCloudBrowserInput).mockReset()
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

it('BrowserSkill 读取只派发一次，完成后接续原问题', async () => {
  vi.mocked(getBrowserTask).mockResolvedValue({ ...waiting, browserskill: true })
  vi.mocked(executeBrowserSkill).mockResolvedValue({ ...waiting, browserskill: true, status: 'completed' })
  const wrapper = mountCard()
  await flushPromises()
  expect(executeBrowserSkill).toHaveBeenCalledExactlyOnceWith(taskId, false)
  expect(wrapper.emitted('answer')).toHaveLength(1)
  wrapper.unmount()
})

it('BrowserSkill 多个同址标签先选择，借用完成后显示归还回执', async () => {
  const target: BrowserTask = {
    ...waiting, browserskill: true, message: '请选择', tab_choices: { one: '页面一', two: '页面二' },
  }
  vi.mocked(getBrowserTask).mockResolvedValue(target)
  vi.mocked(executeBrowserSkill).mockResolvedValue({
    ...waiting, browserskill: true, status: 'completed', tab_status: 'returned',
  })
  const wrapper = mountCard()
  await flushPromises()
  expect(executeBrowserSkill).not.toHaveBeenCalled()
  expect(wrapper.text()).toContain('请选择标签页')
  await wrapper.findAll('button').find(b => b.text() === '借用 页面二')!.trigger('click')
  await flushPromises()
  expect(executeBrowserSkill).toHaveBeenCalledExactlyOnceWith(taskId, true, 'two')
  expect(wrapper.text()).toContain('已归还借用的标签页')
  expect(wrapper.emitted('answer')).toHaveLength(1)
  wrapper.unmount()
})

it('BrowserSkill 复查登录时禁用按钮，仍需登录时给出原因，成功只续答一次', async () => {
  const target: BrowserTask = { ...waiting, browserskill: true, blocker: 'login_required', message: '请登录' }
  vi.mocked(getBrowserTask).mockResolvedValue(target)
  let finish!: (value: BrowserTask) => void
  vi.mocked(executeBrowserSkill).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    .mockResolvedValueOnce({ ...waiting, browserskill: true, status: 'completed' })
  const wrapper = mountCard()
  await flushPromises()
  const button = wrapper.findAll('button').find(b => b.text() === '已登录，继续')!
  await button.trigger('click')
  expect(button.text()).toContain('正在检测登录状态')
  expect(button.attributes('disabled')).toBeDefined()
  expect(wrapper.text()).not.toContain('等待你登录')
  finish({ ...target, message: '检测到密码输入框，请在原任务窗口完成登录。' })
  await flushPromises()
  expect(wrapper.text()).toContain('复查后仍需登录')
  expect(wrapper.text()).toContain('密码输入框')
  expect(wrapper.emitted('answer')).toBeUndefined()
  await button.trigger('click')
  await flushPromises()
  expect(executeBrowserSkill).toHaveBeenCalledTimes(2)
  expect(wrapper.emitted('answer')).toHaveLength(1)
  wrapper.unmount()
})

it('BrowserSkill 涉及页面写入时等用户确认且不通过旧扩展重放', async () => {
  const target = { ...waiting, browserskill: true, confirm_action: '填写物料编码 M123' }
  vi.mocked(getBrowserTask).mockResolvedValue(target)
  vi.mocked(executeBrowserSkill).mockResolvedValue({ ...target, dispatched: true })
  const wrapper = mountCard()
  await flushPromises()
  expect(executeBrowserSkill).not.toHaveBeenCalled()
  expect(wrapper.text()).toContain('填写物料编码 M123')
  await wrapper.findAll('button').find(b => b.text() === '确认执行此步')!.trigger('click')
  await flushPromises()
  expect(executeBrowserSkill).toHaveBeenCalledExactlyOnceWith(taskId, true)
  expect(wrapper.text()).not.toContain('确认执行此步')
  wrapper.unmount()
})

it('已一次授权时自动交接当前任务，并按服务端回执续答', async () => {
  const completed: BrowserTask = { ...waiting, status: 'completed' }
  vi.mocked(getBrowserTask).mockResolvedValueOnce(waiting).mockResolvedValue(completed)
  const post = vi.spyOn(window, 'postMessage').mockImplementation((message: BridgeMessage) => {
    reply(message.requestId, message.type === 'status' ? 'ready' : 'done')
  })
  const wrapper = mountCard()
  await flushPromises()

  const uuidV4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i
  expect(post.mock.calls).toEqual([
    [{ channel: 'sequence-browser-bridge', type: 'status', requestId: expect.stringMatching(uuidV4) }, window.location.origin],
    [{ channel: 'sequence-browser-bridge', type: 'run', requestId: expect.stringMatching(uuidV4), taskId }, window.location.origin],
  ])
  expect(post.mock.calls[0]?.[0].requestId).not.toBe(post.mock.calls[1]?.[0].requestId)
  expect(getBrowserTask).toHaveBeenCalledTimes(2)
  expect(wrapper.emitted('answer')).toEqual([[
    { question_id: 'question', selected_options: [], text: '已完成浏览器任务' },
  ]])
  wrapper.unmount()
})

it('扩展未授权时保留手动入口，且不发送任务编号', async () => {
  const post = vi.spyOn(window, 'postMessage').mockImplementation((message: BridgeMessage) => {
    reply(message.requestId, 'unavailable', false)
  })
  const wrapper = mountCard()
  await flushPromises()

  expect(post).toHaveBeenCalledOnce()
  expect(post.mock.calls[0]?.[0]).not.toHaveProperty('taskId')
  expect(wrapper.text()).toContain('再点击扩展图标执行本任务')
  expect(wrapper.get('a[href="https://example.test/table"]').text()).toContain('打开目标网页')
  wrapper.unmount()
})

it('旧浏览器缺少桥接回复时仍可打开目标页并手动执行', async () => {
  vi.useFakeTimers()
  const post = vi.spyOn(window, 'postMessage').mockImplementation(() => {})
  const wrapper = mountCard()
  await Promise.resolve()
  await vi.advanceTimersByTimeAsync(1_000)

  expect(post).toHaveBeenCalledOnce()
  expect(wrapper.text()).toContain('再点击扩展图标执行本任务')
  expect(wrapper.findAll('button').some(button => button.text() === '刷新状态')).toBe(true)
  wrapper.unmount()
})

it('忽略其他页面或请求的答复，停用卡片后也不交接', async () => {
  const post = vi.spyOn(window, 'postMessage').mockImplementation(() => {})
  const wrapper = mountCard()
  await flushPromises()
  const requestId = post.mock.calls[0]![0].requestId
  reply(requestId, 'ready', true, { origin: 'https://other.example.test' })
  reply(requestId, 'ready', true, { source: null })
  reply(window.crypto.randomUUID(), 'ready')
  await flushPromises()
  expect(wrapper.text()).toContain('正在检查本机扩展')
  expect(post).toHaveBeenCalledOnce()

  await wrapper.setProps({ disabled: true })
  reply(requestId, 'ready')
  await flushPromises()
  expect(post).toHaveBeenCalledOnce()
  wrapper.unmount()
})

it('扩展等待目标页时展示服务端登录提示，用户可重试', async () => {
  vi.mocked(getBrowserTask).mockResolvedValueOnce(waiting).mockResolvedValueOnce({
    ...waiting, message: '请登录目标网页，登录后重试。',
  })
  const post = vi.spyOn(window, 'postMessage').mockImplementation((message: BridgeMessage) => {
    reply(message.requestId, message.type === 'status' ? 'ready' : 'waiting')
  })
  const wrapper = mountCard()
  await flushPromises()

  expect(wrapper.text()).toContain('请登录目标网页，登录后重试。')
  expect(wrapper.emitted('answer')).toBeUndefined()
  expect(retryLocalBrowserTask).not.toHaveBeenCalled()
  await wrapper.findAll('button').find(button => button.text() === '重试自动执行')!.trigger('click')
  await flushPromises()
  expect(retryLocalBrowserTask).toHaveBeenCalledExactlyOnceWith(taskId)
  expect(vi.mocked(retryLocalBrowserTask).mock.invocationCallOrder[0]).toBeLessThan(post.mock.invocationCallOrder[2]!)
  expect(post.mock.calls.filter(([message]) => message.type === 'run')).toHaveLength(2)
  wrapper.unmount()
})

it('恢复有待处理提示的任务时等待用户重试，服务端拒绝后保留手动入口', async () => {
  vi.mocked(getBrowserTask).mockResolvedValue({
    ...waiting, message: '请登录目标网页，登录后重试。',
  })
  vi.mocked(retryLocalBrowserTask).mockRejectedValue(new Error('请从目标网页手动执行。'))
  const post = vi.spyOn(window, 'postMessage').mockImplementation(() => {})
  const wrapper = mountCard()
  await flushPromises()
  await wrapper.findAll('button').find(button => button.text() === '重试自动执行')!.trigger('click')
  await flushPromises()

  expect(wrapper.get('[role="alert"]').text()).toBe('请从目标网页手动执行。')
  expect(wrapper.get('a[href="https://example.test/table"]').text()).toContain('打开目标网页')
  expect(post).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('页面概览显示标题正文和分组表头，使用新扩展自动续答', async () => {
  const overview: BrowserTask = { ...waiting, operation: 'overview' }
  vi.mocked(getBrowserTask).mockResolvedValueOnce(overview).mockResolvedValue({
    ...overview, status: 'completed',
    result: { url: overview.url, title: '设备名录', text: '可见的正文', table_headers: [['名称', '状态']], truncated: false },
  })
  const post = vi.spyOn(window, 'postMessage').mockImplementation((message: BridgeMessage) => {
    reply(message.requestId, message.type === 'status' ? 'ready' : 'done', true, { overviewSupported: true })
  })
  const wrapper = mountCard()
  await flushPromises()
  expect(post).toHaveBeenCalledTimes(2)
  expect(wrapper.get('[aria-label="网页概览"]').text()).toContain('设备名录')
  expect(wrapper.get('[aria-label="检测到的表头"]').text()).toBe('名称 · 状态')
  expect(wrapper.get('details p').text()).toBe('可见的正文')
  expect(wrapper.emitted('answer')).toHaveLength(1)
  wrapper.unmount()
})

it('旧扩展不会领取页面概览，卡片给出更新提示', async () => {
  vi.mocked(getBrowserTask).mockResolvedValue({ ...waiting, operation: 'overview' })
  const post = vi.spyOn(window, 'postMessage').mockImplementation((message: BridgeMessage) => {
    reply(message.requestId, 'ready')
  })
  const wrapper = mountCard()
  await flushPromises()
  expect(post).toHaveBeenCalledOnce()
  expect(wrapper.text()).toContain('页面概览需要序列浏览器扩展 0.4.0')
  expect(wrapper.emitted('answer')).toBeUndefined()
  wrapper.unmount()
})

it('云端登录卡等待同一会话就绪，检测通过后只继续一次原问答', async () => {
  vi.useFakeTimers()
  const locked = {
    ...waiting, mode: 'cloud', status: 'waiting_cloud', cloud_session_id: 'same-session',
    blocker: 'login_required', message: '请在云端浏览器完成站点登录',
  } satisfies BrowserTask
  vi.mocked(getBrowserTask).mockResolvedValue(locked)
  vi.mocked(getCloudBrowserSession).mockRejectedValue(new Error('测试画面暂不可用'))
  vi.mocked(executeBrowserTask).mockResolvedValueOnce(locked)
    .mockResolvedValue({ ...locked, status: 'completed', blocker: null, message: '' })
  const wrapper = mountCard()
  await flushPromises()
  expect(wrapper.text()).toContain('等待你登录')
  expect(wrapper.text()).toContain('请在云端浏览器完成站点登录')
  await vi.advanceTimersByTimeAsync(3_000)
  expect(executeBrowserTask).toHaveBeenLastCalledWith(taskId, true)
  expect(wrapper.emitted('answer')).toBeUndefined()
  await vi.advanceTimersByTimeAsync(6_000)
  expect(executeBrowserTask).toHaveBeenCalledTimes(2)
  expect(wrapper.emitted('answer')).toHaveLength(1)
  wrapper.unmount()
})

it('自动检查登录期间点击画面，检查结束后向原会话发送一次点击', async () => {
  vi.useFakeTimers()
  const active = { id: 'cloud-session', status: 'active' } as CloudBrowserSession
  const locked: BrowserTask = {
    ...waiting, mode: 'cloud', status: 'waiting_cloud', cloud_session_id: active.id, blocker: 'login_required',
  }
  vi.mocked(getBrowserTask).mockResolvedValue(locked)
  vi.mocked(getCloudBrowserSession).mockResolvedValue(active)
  vi.mocked(getCloudBrowserFrame).mockResolvedValue({ blob: new Blob(), loginState: null })
  vi.mocked(sendCloudBrowserInput).mockResolvedValue(active)
  let finishCheck: (value: BrowserTask) => void = () => { throw new Error('登录检查尚未启动') }
  vi.mocked(executeBrowserTask).mockImplementation(() => new Promise(resolve => { finishCheck = resolve }))
  const wrapper = mountCard()
  await flushPromises()
  await vi.advanceTimersByTimeAsync(3_000)

  const control = wrapper.getComponent(CloudBrowserControl)
  expect(control.props('disabled')).toBe(false)
  const click = { kind: 'click', x: 0.5, y: 0.5 } as const
  const forwarded = control.props('sendInput')(click)
  expect(sendCloudBrowserInput).not.toHaveBeenCalled()

  finishCheck(locked)
  await forwarded
  await flushPromises()
  expect(sendCloudBrowserInput).toHaveBeenCalledExactlyOnceWith(active.id, click)
  wrapper.unmount()
})

it('画面仍是登录页时不执行后台登录检查，返回业务页后立即继续原任务', async () => {
  vi.useFakeTimers()
  const active = { id: 'cloud-session', status: 'active' } as CloudBrowserSession
  const locked: BrowserTask = {
    ...waiting, mode: 'cloud', status: 'waiting_cloud', cloud_session_id: active.id, blocker: 'login_required',
  }
  vi.mocked(getBrowserTask).mockResolvedValue(locked)
  vi.mocked(getCloudBrowserSession).mockResolvedValue(active)
  vi.mocked(getCloudBrowserFrame).mockResolvedValue({ blob: new Blob(), loginState: 'waiting' })
  vi.mocked(sendCloudBrowserInput).mockResolvedValue(active)
  vi.mocked(executeBrowserTask).mockResolvedValue({ ...locked, status: 'completed', blocker: undefined })
  const wrapper = mountCard()
  await flushPromises()
  await vi.advanceTimersByTimeAsync(6_000)
  expect(executeBrowserTask).not.toHaveBeenCalled()

  const frameCount = vi.mocked(getCloudBrowserFrame).mock.calls.length
  vi.mocked(getCloudBrowserFrame).mockResolvedValue({ blob: new Blob(), loginState: 'changed' })
  const click = { kind: 'click', x: 0.5, y: 0.5 } as const
  await wrapper.getComponent(CloudBrowserControl).props('sendInput')(click)
  await flushPromises()
  expect(sendCloudBrowserInput).toHaveBeenCalledExactlyOnceWith(active.id, click)
  expect(vi.mocked(getCloudBrowserFrame).mock.calls.length).toBeGreaterThan(frameCount)
  expect(executeBrowserTask).toHaveBeenCalledExactlyOnceWith(taskId, true)
  expect(wrapper.emitted('answer')).toHaveLength(1)
  wrapper.unmount()
})
