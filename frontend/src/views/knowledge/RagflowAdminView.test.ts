import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import * as api from '../../api/knowledgeModel'
import RagflowAdminView from './RagflowAdminView.vue'

vi.mock('../../api/knowledgeModel')
afterEach(() => vi.unstubAllGlobals())

it('点击工作台入口后自动导航到后台，不要求复制地址或 SSH', async () => {
  const replace = vi.fn()
  vi.stubGlobal('location', { replace })
  vi.mocked(api.openRagflowAdmin).mockResolvedValue('https://node.example.ts.net:8443/ea-sso')
  const view = mount(RagflowAdminView, { global: { stubs: ['RouterLink'] } })
  await flushPromises()
  expect(replace).toHaveBeenCalledWith('https://node.example.ts.net:8443/ea-sso')
  expect(view.text()).toContain('无需再次输入')
  view.unmount()
})

it('展示自动登录失败原因并允许重试', async () => {
  vi.stubGlobal('location', { replace: vi.fn() })
  vi.mocked(api.openRagflowAdmin).mockRejectedValueOnce(new Error('后台入口尚未配置'))
  const view = mount(RagflowAdminView, { global: { stubs: ['RouterLink'] } })
  await flushPromises()
  expect(view.get('[role="alert"]').text()).toContain('后台入口尚未配置')
  vi.mocked(api.openRagflowAdmin).mockResolvedValue('https://node.example.ts.net:8443/ea-sso')
  await view.get('button').trigger('click')
  await flushPromises()
  expect(window.location.replace).toHaveBeenCalled()
  view.unmount()
})
