import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ApiError } from '../../api/client'
import * as api from '../../api/channels'
import QQOnboardingPanel from './QQOnboardingPanel.vue'

vi.mock('qrcode', () => ({ toDataURL: vi.fn(async () => 'data:image/png;base64,qr') }))
vi.mock('../../api/channels', () => ({
  startQQOnboarding: vi.fn(),
  pollQQOnboarding: vi.fn(),
  cancelQQOnboarding: vi.fn(),
  confirmQQOnboarding: vi.fn(),
}))

const waiting = { id: 'qr-test', status: 'waiting' as const, qr_url: 'https://q.qq.com/test', app_id: '' }
enableAutoUnmount(afterEach)

beforeEach(() => {
  vi.useFakeTimers()
  vi.resetAllMocks()
  vi.mocked(api.startQQOnboarding).mockResolvedValue(waiting)
  vi.mocked(api.cancelQQOnboarding).mockResolvedValue(undefined)
  vi.mocked(api.pollQQOnboarding).mockRejectedValueOnce(new ApiError('连接超时', 408))
})
afterEach(() => vi.useRealTimers())

async function openAndTimeOut() {
  const wrapper = mount(QQOnboardingPanel, { props: { app: null } })
  await wrapper.get('button').trigger('click')
  await flushPromises()
  const image = wrapper.get('img').attributes('src')
  await vi.advanceTimersToNextTimerAsync()
  expect(wrapper.get('img').attributes('src')).toBe(image)
  expect(wrapper.get('a').attributes('href')).toBe(waiting.qr_url)
  expect(wrapper.get('[role="status"]').text()).toContain('重试')
  expect(api.cancelQQOnboarding).not.toHaveBeenCalled()
  return wrapper
}

it('查询超时后沿用原二维码和授权，恢复连接后可确认接入', async () => {
  vi.mocked(api.pollQQOnboarding)
    .mockRejectedValueOnce(new ApiError('网关超时', 504))
    .mockResolvedValueOnce(waiting)
    .mockResolvedValueOnce({ ...waiting, status: 'authorized', qr_url: '', app_id: 'qq-test' })
  const wrapper = await openAndTimeOut()
  await vi.advanceTimersToNextTimerAsync()
  expect(wrapper.get('a').attributes('href')).toBe(waiting.qr_url)
  expect(wrapper.get('[role="status"]').text()).toContain('重试')
  await vi.advanceTimersToNextTimerAsync()
  expect(wrapper.find('[role="status"]').exists()).toBe(false)
  await vi.advanceTimersToNextTimerAsync()
  expect(wrapper.text()).toContain('确认接入')
  expect(vi.mocked(api.pollQQOnboarding).mock.calls).toEqual([[waiting.id], [waiting.id], [waiting.id], [waiting.id]])
  expect(api.startQQOnboarding).toHaveBeenCalledTimes(1)
  expect(api.cancelQQOnboarding).not.toHaveBeenCalled()
})

it('等待重试时主动取消，停止查询并释放授权', async () => {
  const wrapper = await openAndTimeOut()
  await wrapper.get('.qq-onboarding__cancel').trigger('click')
  await vi.runAllTimersAsync()
  expect(wrapper.find('img').exists()).toBe(false)
  expect(api.cancelQQOnboarding).toHaveBeenCalledExactlyOnceWith(waiting.id)
  expect(api.pollQQOnboarding).toHaveBeenCalledTimes(1)
})

it('在重试请求途中取消后，迟到的超时不会重新安排轮询', async () => {
  let rejectPoll!: (error: Error) => void
  const pending = new Promise<api.QQOnboarding>((_, reject) => { rejectPoll = reject })
  vi.mocked(api.pollQQOnboarding).mockReturnValueOnce(pending)
  const wrapper = await openAndTimeOut()
  await vi.advanceTimersToNextTimerAsync()
  await wrapper.get('.qq-onboarding__cancel').trigger('click')
  rejectPoll(new ApiError('连接超时', 408))
  await flushPromises()
  await vi.runAllTimersAsync()
  expect(wrapper.find('[role="status"]').exists()).toBe(false)
  expect(wrapper.find('img').exists()).toBe(false)
  expect(api.pollQQOnboarding).toHaveBeenCalledTimes(2)
  expect(api.cancelQQOnboarding).toHaveBeenCalledExactlyOnceWith(waiting.id)
})

it('重试查到已过期时收起二维码并结束轮询', async () => {
  vi.mocked(api.pollQQOnboarding).mockResolvedValueOnce({ ...waiting, status: 'expired', qr_url: '' })
  const wrapper = await openAndTimeOut()
  await vi.advanceTimersToNextTimerAsync()
  await vi.runAllTimersAsync()
  expect(wrapper.find('img').exists()).toBe(false)
  expect(wrapper.text()).toContain('已过期')
  expect(api.pollQQOnboarding).toHaveBeenCalledTimes(2)
  expect(api.startQQOnboarding).toHaveBeenCalledTimes(1)
})
