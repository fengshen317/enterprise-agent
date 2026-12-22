import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { expect, it, vi } from 'vitest'
import { listWeChatAccounts, loadEnterpriseBinding } from '../../api/channels'
import { useAuthStore } from '../../stores/auth'
import ChannelDirectoryView from './ChannelDirectoryView.vue'

vi.mock('../../api/channels')
it('四张卡片分别显示个人绑定、缺失配置和读取失败，按系统权限提供机器人配置', async () => {
  vi.mocked(listWeChatAccounts).mockRejectedValue(new Error('微信入口不可用'))
  vi.mocked(loadEnterpriseBinding).mockImplementation(async key => ({
    bound: key === 'feishu', account_id: null, platform_user_id: '', status: '', app_configured: key !== 'qq',
  }))
  const pinia = createPinia()
  const auth = useAuthStore(pinia)
  auth.session = { user: { id: 'u', username: 'a', display_name: '甲' }, csrf_token: '', expires_at: '', system_admin: false, workspaces: [] }
  const view = mount(ChannelDirectoryView, { global: { plugins: [pinia], stubs: {
    RouterLink: { props: ['to'], template: '<a :href="to"><slot /></a>' },
  } } })
  await flushPromises()
  const cards = view.findAll('article')
  expect(cards).toHaveLength(4)
  expect(cards[0]!.text()).toContain('状态读取失败')
  expect(cards[1]!.text()).toContain('待管理员配置')
  expect(cards[1]!.text()).not.toContain('配置机器人')
  expect(cards[2]!.text()).toContain('已绑定')
  expect(cards[3]!.text()).toContain('待绑定')
  auth.session!.system_admin = true
  await flushPromises()
  expect(cards[1]!.get('a').attributes('href')).toBe('/channels/qq#configuration')
  expect(cards[2]!.get('a').attributes('href')).toBe('/channels/feishu#binding')
  vi.mocked(listWeChatAccounts).mockResolvedValue([])
  await cards[0]!.get('button').trigger('click')
  await flushPromises()
  expect(cards[0]!.text()).toContain('待绑定')
  await view.get('[aria-label="搜索通道"]').setValue('飞书')
  expect(view.findAll('article')).toHaveLength(1)
  expect(view.text()).toContain('企业协作')
  await view.get('[aria-label="搜索通道"]').setValue('')
  await view.get('input[type="checkbox"]').setValue(true)
  expect(view.findAll('article')).toHaveLength(1)
  expect(view.text()).toContain('飞书机器人')
  view.unmount()
})
