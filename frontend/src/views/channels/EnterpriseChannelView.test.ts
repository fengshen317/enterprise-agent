import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { toDataURL } from 'qrcode'
import { beforeEach, expect, it, vi } from 'vitest'
import EnterpriseChannelView from './EnterpriseChannelView.vue'
import * as api from '../../api/channels'
import { useAuthStore } from '../../stores/auth'

vi.mock('qrcode', () => ({ toDataURL: vi.fn() }))

vi.mock('../../api/channels', () => ({
  listEnterpriseApps: vi.fn(),
  loadEnterpriseBinding: vi.fn(),
  saveEnterpriseApp: vi.fn(),
  createBindCode: vi.fn(),
  unbindEnterprise: vi.fn(),
  startQQOnboarding: vi.fn(),
  pollQQOnboarding: vi.fn(),
  confirmQQOnboarding: vi.fn(),
  cancelQQOnboarding: vi.fn(),
}))

const app = {
  channel_type: 'feishu' as const,
  external_app_id: 'cli_test',
  status: 'active',
  secret_configured: true,
  robot_code: '',
  sandbox: false,
  updated_at: null,
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(api.listEnterpriseApps).mockResolvedValue([app])
  vi.mocked(api.loadEnterpriseBinding).mockResolvedValue({
    bound: false, account_id: null, platform_user_id: '', status: '', app_configured: true,
  })
  vi.mocked(api.saveEnterpriseApp).mockResolvedValue(app)
  vi.mocked(api.cancelQQOnboarding).mockResolvedValue(undefined)
  vi.mocked(api.createBindCode).mockResolvedValue({
    code: 'ABCD2345', expires_at: '2099-01-01T00:00:00Z', instructions: '发送 /bind ABCD2345',
  })
})

function mountView(systemAdmin = true, role: 'admin' | 'member' = 'member', channel: 'feishu' | 'qq' = 'feishu') {
  const pinia = createPinia()
  const auth = useAuthStore(pinia)
  auth.session = {
    user: { id: 'u1', username: 'a', display_name: '甲' },
    csrf_token: 'csrf',
    expires_at: '',
    system_admin: systemAdmin,
    workspaces: [{ id: 'w1', slug: 'default', name: '空间', status: 'active', role }],
  }
  auth.selectedWorkspaceId = 'w1'
  return mount(EnterpriseChannelView, { props: { channel }, global: { plugins: [pinia] } })
}

it('管理员可以保存飞书应用，员工可以生成绑定码', async () => {
  const wrapper = mountView()
  await flushPromises()
  expect(wrapper.text()).toContain('没有 24 小时')
  expect(wrapper.text()).toContain('密钥已保存')
  await wrapper.get('[name="externalAppId"]').setValue('cli_new')
  await wrapper.get('[name="appSecret"]').setValue('secret-value')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(api.saveEnterpriseApp).toHaveBeenCalledWith({
    channel_type: 'feishu', external_app_id: 'cli_new', secret: 'secret-value', robot_code: '', sandbox: false,
  })
  await wrapper.get('.enterprise__actions button').trigger('click')
  await flushPromises()
  expect(api.createBindCode).toHaveBeenCalledWith('feishu')
  expect(wrapper.text()).toContain('ABCD2345')
  wrapper.unmount()
})

it('普通成员看不到密钥表单', async () => {
  const wrapper = mountView(false)
  await flushPromises()
  expect(wrapper.find('form').exists()).toBe(false)
  expect(wrapper.text()).toContain('生成绑定码')
  wrapper.unmount()
})

it('空间管理员只能管理自己的绑定', async () => {
  const wrapper = mountView(false, 'admin')
  await flushPromises()
  expect(wrapper.find('form').exists()).toBe(false)
  expect(wrapper.get('.enterprise__actions button').attributes('disabled')).toBeUndefined()
  wrapper.unmount()
})

it('QQ 管理员扫码完成后确认接入，并可切换到手动配置', async () => {
  const qrUrl = 'https://q.qq.com/qqbot/openclaw/connect.html?task_id=test'
  const waiting = { id: 'qr-test', status: 'waiting' as const, qr_url: qrUrl, app_id: '' }
  vi.mocked(api.startQQOnboarding).mockResolvedValue(waiting)
  vi.mocked(toDataURL).mockImplementation(async () => 'data:image/png;base64,test-qr')
  vi.mocked(api.pollQQOnboarding).mockResolvedValue({ ...waiting, status: 'authorized', qr_url: '', app_id: 'qq-test' })
  vi.mocked(api.confirmQQOnboarding).mockResolvedValue({ ...app, channel_type: 'qq', external_app_id: 'qq-test' })
  vi.useFakeTimers()
  const wrapper = mountView(true, 'member', 'qq')
  try {
    await flushPromises()
    expect(wrapper.find('form').exists()).toBe(false)
    await wrapper.get('.qq-onboarding__actions button').trigger('click')
    await flushPromises()
    expect(wrapper.get('img[alt="QQ 机器人授权二维码"]').attributes('src')).toBe('data:image/png;base64,test-qr')
    expect(wrapper.get('a[target="_blank"]').attributes('href')).toBe(qrUrl)
    await vi.advanceTimersByTimeAsync(2000)
    await flushPromises()
    expect(wrapper.text()).toContain('已授权机器人 App ID qq-test')
    expect(api.confirmQQOnboarding).not.toHaveBeenCalled()
    await wrapper.get('[name="qqQrSandbox"]').setValue(true)
    await wrapper.get('.qq-onboarding__actions button').trigger('click')
    await flushPromises()
    expect(api.confirmQQOnboarding).toHaveBeenCalledWith('qr-test', true)
    expect(wrapper.text()).toContain('QQ 机器人已接入')
    await wrapper.get('.enterprise__switch').trigger('click')
    expect(wrapper.get('form').find('[name="appSecret"]').exists()).toBe(true)
  } finally {
    wrapper.unmount()
    vi.useRealTimers()
  }
})

it('QQ 普通成员仍只管理自己的绑定', async () => {
  const wrapper = mountView(false, 'admin', 'qq')
  await flushPromises()
  expect(wrapper.find('.qq-onboarding').exists()).toBe(false)
  expect(wrapper.text()).toContain('生成绑定码')
  wrapper.unmount()
})
