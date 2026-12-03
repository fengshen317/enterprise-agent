import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import BrowserReadPanel from './BrowserReadPanel.vue'
import * as browserApi from '../../api/browser'
import { ApiError } from '../../api/client'

vi.mock('../../api/browser', () => ({
  clearCloudBrowserLogin: vi.fn(),
  closeCloudBrowser: vi.fn(),
  createBrowserPairing: vi.fn(),
  getBrowserCapabilities: vi.fn(),
  getCloudBrowserFrame: vi.fn(),
  getCloudBrowserSession: vi.fn(),
  listCloudBrowserSessions: vi.fn(),
  listLocalBrowserResults: vi.fn(),
  readCloudBrowser: vi.fn(),
  sendCloudBrowserInput: vi.fn(),
  startCloudBrowser: vi.fn(),
}))

const session: browserApi.CloudBrowserSession = {
  id: 'cloud-id', url: 'https://example.test/schedules', title: '定时任务', status: 'active',
}
const result: browserApi.BrowserResult = {
  id: 'result-id', url: session.url, title: session.title, mode: 'cloud',
  columns: ['名称', '状态'], rows: [['日报', '已启用']], created_at: '2026-12-02T11:20:00Z',
}
const createObjectURL = vi.fn(() => 'blob:test-frame')
const revokeObjectURL = vi.fn()

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(browserApi.getBrowserCapabilities).mockResolvedValue({ local_enabled: false, cloud_enabled: true })
  vi.mocked(browserApi.listCloudBrowserSessions).mockResolvedValue([])
  vi.mocked(browserApi.startCloudBrowser).mockResolvedValue(session)
  vi.mocked(browserApi.getCloudBrowserFrame).mockResolvedValue(new Blob(['jpeg'], { type: 'image/jpeg' }))
  vi.mocked(browserApi.sendCloudBrowserInput).mockResolvedValue(session)
  vi.mocked(browserApi.closeCloudBrowser).mockResolvedValue()
  vi.stubGlobal('URL', Object.assign(class extends URL {}, { createObjectURL, revokeObjectURL }))
})

afterEach(() => { vi.unstubAllGlobals() })

async function setup() {
  const useResult = vi.fn(() => true)
  const wrapper = mount(BrowserReadPanel, { props: { useResult } })
  await flushPromises()
  await wrapper.get('input[type="url"]').setValue(session.url)
  await wrapper.get('textarea').setValue('名称\n状态')
  return { wrapper, useResult }
}

it('实际读取前可接管画面并重试登录，成功后把结果交给聊天并关闭会话', async () => {
  const { wrapper, useResult } = await setup()
  await wrapper.get('input[type="text"]').setValue('operator')
  await wrapper.get('input[type="checkbox"]').setValue(true)
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(browserApi.startCloudBrowser).toHaveBeenCalledWith({
    url: session.url, columns: ['名称', '状态'], account: 'operator', reuse: true,
  })
  const frameRequest = vi.mocked(browserApi.getCloudBrowserFrame).mock.calls[0]
  expect(frameRequest?.[0]).toBe(session.id)
  const image = wrapper.get('img')
  expect(image.attributes('src')).toBe('blob:test-frame')
  vi.spyOn(image.element, 'getBoundingClientRect').mockReturnValue(new DOMRect(20, 40, 200, 100))
  wrapper.get('.cloud-browser__frame').element.dispatchEvent(new MouseEvent('click', { clientX: 70, clientY: 95, detail: 1 }))
  await flushPromises()
  expect(browserApi.sendCloudBrowserInput).toHaveBeenLastCalledWith(session.id, { kind: 'click', x: .25, y: .55 })

  const remoteText = wrapper.get('input[type="password"]')
  await remoteText.setValue('测试口令')
  await wrapper.get('.cloud-browser__type').trigger('submit')
  await flushPromises()
  expect(browserApi.sendCloudBrowserInput).toHaveBeenLastCalledWith(session.id, { kind: 'text', text: '测试口令' })
  expect((remoteText.element as HTMLInputElement).value).toBe('')
  await wrapper.get('.cloud-browser__capture').trigger('keydown', { key: 'Enter' })
  await flushPromises()
  expect(browserApi.sendCloudBrowserInput).toHaveBeenLastCalledWith(session.id, { kind: 'key', key: 'Enter' })

  vi.mocked(browserApi.readCloudBrowser).mockRejectedValueOnce(new ApiError('仍在登录页面，请完成登录', 409)).mockResolvedValueOnce(result)
  await wrapper.get('.browser-read__primary').trigger('click')
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain('仍在登录页面')
  expect(wrapper.find('.cloud-browser__frame').exists()).toBe(true)
  await wrapper.get('.browser-read__primary').trigger('click')
  await flushPromises()
  expect(wrapper.get('th').text()).toBe('名称')
  expect(wrapper.get('td').text()).toBe('日报')
  expect(frameRequest?.[1].aborted).toBe(true)
  expect(revokeObjectURL).toHaveBeenCalledWith('blob:test-frame')
  expect(useResult).not.toHaveBeenCalled()

  await wrapper.get('.browser-read__primary').trigger('click')
  await flushPromises()
  expect(useResult).toHaveBeenCalledWith(result)
  expect(browserApi.closeCloudBrowser).toHaveBeenCalledWith(session.id)
  expect(wrapper.emitted('close')).toHaveLength(1)
  wrapper.unmount()
})

it('启动尚未返回时关闭面板，拿到会话编号后自动结束', async () => {
  let resolve: (value: browserApi.CloudBrowserSession) => void = () => {}
  const promise = new Promise<browserApi.CloudBrowserSession>(done => { resolve = done })
  vi.mocked(browserApi.startCloudBrowser).mockReturnValueOnce(promise)
  const { wrapper } = await setup()
  await wrapper.get('form').trigger('submit')
  await wrapper.get('[aria-label="关闭弹窗"]').trigger('click')
  expect(wrapper.emitted('close')).toBeUndefined()
  resolve(session)
  await flushPromises()
  expect(browserApi.closeCloudBrowser).toHaveBeenCalledWith(session.id)
  expect(wrapper.emitted('close')).toHaveLength(1)
  wrapper.unmount()
})

it('从仍有效的云会话恢复已保存结果时，由用户点开结果', async () => {
  const completed: browserApi.CloudBrowserSession = { ...session, status: 'read' }
  vi.mocked(browserApi.listCloudBrowserSessions).mockResolvedValueOnce([completed])
  vi.mocked(browserApi.getCloudBrowserSession).mockResolvedValueOnce(completed)
  vi.mocked(browserApi.readCloudBrowser).mockResolvedValueOnce(result)
  const { wrapper } = await setup()
  expect(wrapper.get('[aria-label="选择已有云端会话"]').text()).toContain('已读取')
  await wrapper.findAll('button').find(button => button.text() === '恢复会话')!.trigger('click')
  await flushPromises()
  expect(browserApi.getCloudBrowserSession).toHaveBeenCalledWith(completed.id)
  expect(browserApi.readCloudBrowser).not.toHaveBeenCalled()
  expect(browserApi.getCloudBrowserFrame).not.toHaveBeenCalled()
  await wrapper.get('.browser-read__primary').trigger('click')
  await flushPromises()
  expect(browserApi.readCloudBrowser).toHaveBeenCalledWith(completed.id)
  expect(wrapper.get('td').text()).toBe('日报')
  wrapper.unmount()
})
