import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, expect, it, vi } from 'vitest'
import { listMembers } from '../api/admin'
import { listConnectors } from '../api/connectors'
import { getEmbeddingStatus } from '../api/knowledgeModel'
import { listSystemLogs } from '../api/systemLogs'
import { useAuthStore } from '../stores/auth'
import AdminDashboardView from './AdminDashboardView.vue'

vi.mock('../api/admin')
vi.mock('../api/connectors')
vi.mock('../api/knowledgeModel')
vi.mock('../api/systemLogs')

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(listMembers).mockResolvedValue({ items: [], total: 23, limit: 1, offset: 0 })
  vi.mocked(listConnectors).mockResolvedValue([])
  vi.mocked(listSystemLogs).mockResolvedValue({ items: [], total: 0, counts: { all: 0, error: 0, success: 0, warning: 0 }, next_cursor: null })
  vi.mocked(getEmbeddingStatus).mockResolvedValue({ state: 'ready', model: null, environment_override: '部署模型' })
})
function open(role: 'admin' | 'member', systemAdmin: boolean) {
  const pinia = createPinia()
  const auth = useAuthStore(pinia)
  auth.session = { system_admin: systemAdmin, user: { id: 'u', username: 'a', display_name: '甲' }, csrf_token: '', expires_at: '',
    workspaces: [{ id: 'w', name: '测试空间', slug: 'test', role, status: 'active' }] }
  auth.selectedWorkspaceId = 'w'
  return mount(AdminDashboardView, { global: { plugins: [pinia], stubs: { SystemHealthPanel: true, RouterLink: { template: '<a><slot /></a>' } } } })
}
it('仅当前空间管理员读取成员、连接器和事件，单项失败保留其他数据', async () => {
  vi.mocked(listConnectors).mockRejectedValue(new Error('连接超时'))
  const view = open('admin', false)
  await flushPromises()
  expect(listMembers).toHaveBeenCalledWith(0, '', true, 1)
  expect(view.text()).toContain('23 人')
  expect(view.text()).toContain('暂时无法读取')
  expect(view.text()).toContain('最近 7 天暂无运行事件')
  expect(getEmbeddingStatus).not.toHaveBeenCalled()
  view.unmount()
})
it('只有系统权限时展示密码和向量模型入口，跳过当前空间的管理接口', async () => {
  const view = open('member', true)
  await flushPromises()
  expect(view.text()).toContain('统一默认密码')
  expect(view.text()).toContain('部署模型')
  expect(listMembers).not.toHaveBeenCalled()
  expect(listSystemLogs).not.toHaveBeenCalled()
  expect(listConnectors).not.toHaveBeenCalled()
  view.unmount()
})
